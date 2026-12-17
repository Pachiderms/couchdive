"""Capture d'écran rapide (dxcam, Desktop Duplication API) et redimensionnement."""

from __future__ import annotations

import base64
import io
import time
from dataclasses import dataclass

import numpy as np
from PIL import Image


@dataclass
class Frame:
    image: Image.Image       # image envoyée au modèle (redimensionnée)
    screen_w: int            # taille réelle de l'écran en pixels physiques
    screen_h: int
    timestamp: float

    @property
    def img_w(self) -> int:
        return self.image.width

    @property
    def img_h(self) -> int:
        return self.image.height

    def to_data_url(self, quality: int = 85) -> str:
        buf = io.BytesIO()
        self.image.save(buf, format="JPEG", quality=quality)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

    def thumb(self, size: int = 64) -> np.ndarray:
        """Miniature en niveaux de gris pour détecter les changements d'écran."""
        return np.asarray(self.image.convert("L").resize((size, size)), dtype=np.float32)


def resize_to_width(img: Image.Image, max_width: int) -> Image.Image:
    if img.width <= max_width:
        return img
    h = round(img.height * max_width / img.width)
    return img.resize((max_width, h), Image.Resampling.LANCZOS)


class ScreenCapture:
    def __init__(self, monitor: int = 0, max_width: int = 1280):
        import dxcam  # Windows uniquement

        self.cam = dxcam.create(output_idx=monitor, output_color="RGB")
        self.max_width = max_width
        self._last: np.ndarray | None = None

    def grab(self) -> Frame:
        arr = self.cam.grab()
        if arr is None:                      # dxcam renvoie None si l'écran n'a pas changé
            if self._last is None:
                time.sleep(0.05)
                return self.grab()
            arr = self._last
        self._last = arr
        full = Image.fromarray(arr)
        return Frame(
            image=resize_to_width(full, self.max_width),
            screen_w=full.width,
            screen_h=full.height,
            timestamp=time.perf_counter(),
        )

    def wait_until_settled(self, before: Frame, timeout_s: float, threshold: float = 1.5,
                           stop_event=None) -> Frame:
        """Attend que l'écran change puis se stabilise (fin d'animation / de chargement)."""
        deadline = time.perf_counter() + timeout_s
        prev = before.thumb()
        frame = before
        stable = 0
        while time.perf_counter() < deadline:
            if stop_event is not None and stop_event.wait(0.08):
                break
            if stop_event is None:
                time.sleep(0.08)
            frame = self.grab()
            cur = frame.thumb()
            diff = float(np.abs(cur - prev).mean())
            stable = stable + 1 if diff < threshold else 0
            if stable >= 2:
                break
            prev = cur
        return frame
