"""Capture d'écran rapide (dxcam, Desktop Duplication API), un ou plusieurs écrans."""

from __future__ import annotations

import base64
import io
import time
from dataclasses import dataclass, field

import numpy as np
from PIL import Image


from couchdive.control.coords import model_to_desktop
from couchdive.perception.monitors import Monitor
from couchdive.perception.settle import SettleParams, SettleResult, gray_thumb, wait_for_settle


@dataclass
class Frame:
    image: Image.Image       # image envoyée au modèle (redimensionnée)
    screen_w: int            # taille réelle de l'écran en pixels physiques
    screen_h: int
    timestamp: float
    monitor: Monitor | None = None   # écran capturé (None : écran unique, origine 0,0)
    full: Image.Image | None = None  # capture en pleine résolution (passage « zoom »)

    @property
    def img_w(self) -> int:
        return self.image.width

    @property
    def img_h(self) -> int:
        return self.image.height

    @property
    def left(self) -> int:
        return self.monitor.left if self.monitor else 0

    @property
    def top(self) -> int:
        return self.monitor.top if self.monitor else 0

    def to_desktop(self, x: float, y: float, coord_mode: str) -> tuple[int, int]:
        """Coordonnées du modèle sur cette capture -> pixels du bureau virtuel."""
        return model_to_desktop(x, y, coord_mode, self.img_w, self.img_h,
                                self.screen_w, self.screen_h, self.left, self.top)

    def to_data_url(self, quality: int = 85) -> str:
        buf = io.BytesIO()
        self.image.save(buf, format="JPEG", quality=quality)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

    def thumb(self, size: int = 96) -> np.ndarray:
        """Miniature en niveaux de gris (uint8) pour détecter les changements d'écran.

        Calculée sur la pleine résolution quand elle existe : même calcul que les
        miniatures prises pendant l'attente de stabilité (`ScreenCapture.reference`).
        """
        return gray_thumb(self.full if self.full is not None else self.image, size)


@dataclass
class Snapshot:
    """Captures d'une étape : une par écran envoyé, l'écran actif en premier."""
    frames: list[Frame]
    active: int | None = None            # numéro de l'écran actif
    monitors: list[Monitor] = field(default_factory=list)   # tous les écrans présents

    @property
    def multi(self) -> bool:
        return len(self.frames) > 1

    def frame_for(self, screen: int | None) -> Frame:
        """Capture visée par une action. Sans `screen` : la première (écran actif)."""
        if screen is None or len(self.frames) == 1 and self.frames[0].monitor is None:
            return self.frames[0]
        for f in self.frames:
            if f.monitor is not None and f.monitor.index == screen:
                return f
        shown = [f.monitor.index for f in self.frames if f.monitor is not None]
        raise ValueError(f"écran {screen} absent des captures (envoyés : {shown})")

    def thumbs(self, size: int = 96) -> list[np.ndarray]:
        return [f.thumb(size) for f in self.frames]

    def thumb_stack(self, size: int = 96) -> np.ndarray:
        """Miniatures de toutes les captures, empilées : (n, size, size)."""
        return np.stack(self.thumbs(size))


def screen_change(before: list[np.ndarray], after: list[np.ndarray]) -> float:
    """Écart moyen le plus fort entre deux séries de miniatures (un écran qui bouge suffit)."""
    if len(before) != len(after):
        return float("inf")
    return max((float(np.abs(a - b).mean()) for a, b in zip(before, after)), default=0.0)


def model_size(width: int, height: int, max_width: int, align: int = 1) -> tuple[int, int]:
    """Taille de l'image envoyée au modèle : largeur ≤ max_width, rapport d'aspect
    gardé, puis chaque côté arrondi au multiple de `align` le plus proche.

    Les modèles Qwen-VL découpent l'image en carrés (32 px pour Qwen3-VL / GUI-Owl /
    Holo2, 28 px pour Qwen2.5-VL / UI-TARS-1.5). Si l'image ne tombe pas juste,
    llama-server la redimensionne lui-même : en mode `pixel`, le modèle répond alors
    dans un repère que le client ne connaît pas. En envoyant déjà une taille alignée,
    le repère du modèle est exactement celui de l'image envoyée.
    """
    if width > max_width:
        height = round(height * max_width / width)
        width = max_width
    if align > 1:
        width = max(align, round(width / align) * align)
        if width > max_width:                   # ne dépasse jamais max_width
            width = max(align, (max_width // align) * align)
        height = max(align, round(height / align) * align)
    return width, height


def resize_for_model(img: Image.Image, max_width: int, align: int = 1) -> Image.Image:
    size = model_size(img.width, img.height, max_width, align)
    if size == img.size:
        return img
    return img.resize(size, Image.Resampling.LANCZOS)


def find_dxcam_output(outputs: list[list], device: str) -> tuple[int, int] | None:
    """(carte, sortie) dxcam dont le nom GDI est `device` (ex. DISPLAY2)."""
    want = device.rstrip("\x00").upper()
    for didx, outs in enumerate(outputs):
        for oidx, out in enumerate(outs):
            name = str(getattr(out, "devicename", "") or "").rstrip("\x00").upper()
            if name == want:
                return didx, oidx
    return None


class ScreenCapture:
    """Capture dxcam d'un ou plusieurs écrans (voir `perception.monitors`)."""

    def __init__(self, monitors="active", max_width: int = 1280,
                 multi_max_width: int = 1024, max_screens: int = 3, align: int = 32):
        import dxcam  # Windows uniquement

        from couchdive.perception.monitors import list_monitors, parse_monitor_spec

        self._dxcam = dxcam
        self.spec = monitors
        parse_monitor_spec(monitors)        # erreur claire au démarrage si invalide
        self.max_width = max_width
        self.multi_max_width = multi_max_width
        self.max_screens = max_screens
        self.align = align
        self.monitors = list_monitors()
        self._cams: dict[int, object] = {}
        self._last: dict[int, np.ndarray] = {}

    # --- écrans -----------------------------------------------------------------
    def _camera(self, m: Monitor):
        cam = self._cams.get(m.index)
        if cam is not None:
            return cam
        factory = getattr(self._dxcam, "__factory", None)
        where = find_dxcam_output(getattr(factory, "outputs", []), m.device) if factory else None
        if where is None:
            # Repli : ordre des sorties de la première carte (peut se tromper d'écran).
            print(f"[écrans] sortie dxcam de {m.device} introuvable, repli sur l'ordre.",
                  flush=True)
            where = (0, m.index - 1)
        cam = self._dxcam.create(device_idx=where[0], output_idx=where[1], output_color="RGB")
        self._cams[m.index] = cam
        return cam

    def _grab_one(self, m: Monitor, max_width: int) -> Frame:
        cam = self._camera(m)
        arr = cam.grab()
        tries = 0
        while arr is None:               # dxcam renvoie None si l'écran n'a pas changé
            if m.index in self._last:
                arr = self._last[m.index]
                break
            tries += 1
            if tries > 40:
                raise RuntimeError(f"capture impossible de l'{m.label().lower()}")
            time.sleep(0.05)
            arr = cam.grab()
        self._last[m.index] = arr
        full = Image.fromarray(arr)
        return Frame(image=resize_for_model(full, max_width, self.align), screen_w=full.width,
                     screen_h=full.height, timestamp=time.perf_counter(), monitor=m, full=full)

    def _grab(self, chosen: list[Monitor], active: int | None) -> Snapshot:
        width = self.max_width if len(chosen) == 1 else self.multi_max_width
        return Snapshot([self._grab_one(m, width) for m in chosen], active, self.monitors)

    def grab(self) -> Snapshot:
        from couchdive.perception.monitors import active_monitor, select_monitors

        act = active_monitor(self.monitors).index
        chosen = select_monitors(self.spec, self.monitors, act, self.max_screens)
        return self._grab(chosen, act)

    def _thumb_one(self, m: Monitor, size: int) -> np.ndarray:
        arr = self._camera(m).grab()
        if arr is None:                  # écran inchangé depuis la dernière capture
            arr = self._last.get(m.index)
            if arr is None:
                raise RuntimeError(f"capture impossible de l'{m.label().lower()}")
        self._last[m.index] = arr
        return gray_thumb(Image.fromarray(arr), size)

    def reference(self, before: Snapshot, size: int = 96, gap_s: float = 0.1) -> np.ndarray:
        """Deux miniatures des écrans de `before`, à `gap_s` d'écart, juste avant d'agir :
        (2, n, size, size). Ce qui bouge entre les deux sans action de l'agent (vidéo,
        horloge) forme le masque animé de `wait_for_settle`.

        Avant, le masque comparait la capture vue par le modèle (plusieurs secondes
        plus tôt) à la référence : tout ce qui avait changé entre-temps (statut de
        l'overlay, page qui finissait de charger) passait pour une animation, puis
        pour « une animation arrêtée » après l'action."""
        first = self._thumbs(before, size)
        time.sleep(gap_s)                # court : l'arrêt d'urgence n'attend pas
        return np.stack([first, self._thumbs(before, size)])

    def _thumbs(self, before: Snapshot, size: int) -> np.ndarray:
        chosen = [f.monitor for f in before.frames if f.monitor is not None]
        return np.stack([self._thumb_one(m, size) for m in chosen])

    def settle(self, before: Snapshot, ref: np.ndarray, params: SettleParams,
               stop_event=None) -> SettleResult:
        """Attend que l'écran réagisse à l'action puis se stabilise (voir settle.py)."""
        import threading

        stop = stop_event or threading.Event()
        if ref.ndim == 4:                # deux miniatures prises juste avant l'action
            perceived, ref = ref[0], ref[1]
        else:
            perceived = before.thumb_stack(params.size)
        return wait_for_settle(lambda: self._thumbs(before, params.size),
                               perceived, ref, params, stop.wait, time.perf_counter)
