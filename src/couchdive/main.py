"""Point d'entrée.

Threads :
- principal      : Qt (overlay) — Qt exige le thread principal
- Orchestrator   : attend une consigne, lance agent.run_task()
- VoiceListener  : micro -> texte -> user_inputs
- ConsoleInput   : clavier (terminal) -> user_inputs
- Speaker        : synthèse vocale
- KillSwitch     : double Échap -> arrêt d'urgence (voir control/stop.py)

Arrêt : double Échap, Ctrl+C ou Ctrl+Pause arrêtent tout le processus. Si l'arrêt
propre traîne plus de `safety.hard_exit_after_s` secondes, le processus est tué.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import queue
import signal
import sys
import threading


def set_dpi_awareness() -> None:
    """Sans ça, Windows met à l'échelle et les clics tombent à côté (écrans 125 %, 150 %…)."""
    # Per-Monitor V2 : le même mode que Qt 6. Le fixer nous-mêmes, avant Qt et
    # pywinauto, évite l'avertissement « SetProcessDpiAwarenessContext() failed ».
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor (Windows 8.1+)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def console_input(user_inputs: queue.Queue) -> None:
    while True:
        try:
            line = input("> ").strip()
        except EOFError:
            return
        if line:
            user_inputs.put(line)


def orchestrator(agent, user_inputs: queue.Queue, speaker, stop_event: threading.Event) -> None:
    speaker.say("Prêt. Double Échap ou Ctrl+C pour arrêter.")
    while not stop_event.is_set():
        try:
            goal = user_inputs.get(timeout=0.2)
        except queue.Empty:
            continue
        try:
            agent.run_task(goal)
        except Exception as e:      # une tâche qui plante ne doit pas tuer l'agent
            speaker.say(f"Erreur : {e}")


def main() -> None:
    parser = argparse.ArgumentParser(description="couchdive — agent local de pilotage")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--no-voice", action="store_true")
    parser.add_argument("--no-overlay", action="store_true")
    args = parser.parse_args()

    set_dpi_awareness()

    from couchdive.agent.loop import Agent
    from couchdive.config import load_config
    from couchdive.control.executor import Executor
    from couchdive.control.safety import SafetyGate
    from couchdive.control.stop import KillSwitch, Shutdown
    from couchdive.control.windows import WindowManager
    from couchdive.model.client import ModelClient
    from couchdive.perception.media import MediaReader
    from couchdive.perception.screen import ScreenCapture
    from couchdive.perception.uia import UIAReader
    from couchdive.utils.metrics import Metrics
    from couchdive.voice.tts import Speaker

    cfg = load_config(args.config)
    if args.no_voice:
        cfg.voice.enabled = False
    if args.no_overlay:
        cfg.overlay.enabled = False

    model = ModelClient(cfg.model.base_url, cfg.model.name,
                        cfg.model.temperature, cfg.model.max_tokens, cfg.model.timeout_s,
                        cfg.model.structured_output)
    if not model.healthcheck():
        sys.exit(f"Serveur de modèle injoignable sur {cfg.model.base_url}. "
                 "Lance d'abord scripts/start_llama_server.ps1")

    user_inputs: queue.Queue[str] = queue.Queue()
    stop_event = threading.Event()
    mute_event = threading.Event()

    # Arrêt d'urgence en premier : actif avant tout le reste.
    shutdown = Shutdown(stop_event, grace_s=cfg.safety.hard_exit_after_s)
    signal.signal(signal.SIGINT, lambda *_: shutdown.trigger("Ctrl+C"))
    if hasattr(signal, "SIGBREAK"):                       # Ctrl+Pause sous Windows
        signal.signal(signal.SIGBREAK, lambda *_: shutdown.trigger("Ctrl+Pause"))
    executor = Executor(cfg.model.coord_mode, cfg.agent.mouse_move_duration_s, stop_event)
    shutdown.on_stop(executor.release_all)
    KillSwitch(lambda: shutdown.trigger("double Échap"), ignore=executor.is_injecting).start()

    speaker = Speaker(mute_event, cfg.voice.tts_engine)
    speaker.start()

    listener = None
    if cfg.voice.enabled:
        from couchdive.voice.stt import VoiceListener
        v = cfg.voice
        listener = VoiceListener(user_inputs, mute_event, v.whisper_model, v.whisper_device,
                                 v.whisper_compute_type, v.language,
                                 v.vad_aggressiveness, v.silence_ms,
                                 input_device=v.input_device,
                                 input_samplerate=v.input_samplerate,
                                 speech_start_ms=v.speech_start_ms,
                                 min_speech_ms=v.min_speech_ms,
                                 level_log_s=v.level_log_s,
                                 stop_event=stop_event)
        listener.start()

    # Overlay (thread principal)
    app = None
    if cfg.overlay.enabled:
        from PyQt6.QtWidgets import QApplication
        from couchdive.ui.overlay import Overlay, OverlayBridge
        app = QApplication(sys.argv)
        bridge = OverlayBridge()
        overlay_widget = Overlay(bridge, cfg.overlay)
        overlay_widget.show()
        # Qt bloque le thread principal : sans ce minuteur, Python ne traiterait jamais
        # Ctrl+C. Il sert aussi à fermer Qt quand l'arrêt est demandé d'un autre thread.
        from PyQt6.QtCore import QTimer
        watchdog = QTimer()
        watchdog.timeout.connect(lambda: app.quit() if stop_event.is_set() else None)
        watchdog.start(100)
    else:
        from couchdive.ui.null_bridge import NullBridge
        bridge = NullBridge()

    agent = Agent(
        cfg=cfg,
        model=model,
        capture=ScreenCapture(cfg.perception.monitors, cfg.perception.max_width,
                              cfg.perception.multi_max_width, cfg.perception.max_screens,
                              cfg.perception.align),
        uia=UIAReader(cfg.perception.uia_max_elements, cfg.perception.uia_time_budget_s) if cfg.perception.use_uia else None,
        windows=(WindowManager(cfg.perception.max_windows)
                 if cfg.perception.list_windows else None),
        media=(MediaReader(cfg.perception.media_timeout_s)
               if cfg.perception.read_media else None),
        executor=executor,
        safety=SafetyGate(cfg.safety.confirm_keywords, cfg.safety.app_whitelist,
                          cfg.safety.app_blacklist, cfg.safety.confirm_window_close),
        overlay=bridge,
        speaker=speaker,
        metrics=Metrics(cfg.metrics.csv_path, cfg.metrics.tasks_csv_path),
        user_inputs=user_inputs,
        stop_event=stop_event,
        speech_started=listener.speech_started if listener else None,
    )

    threading.Thread(target=console_input, args=(user_inputs,), daemon=True,
                     name="ConsoleInput").start()
    threading.Thread(target=orchestrator, args=(agent, user_inputs, speaker, stop_event),
                     daemon=True, name="Orchestrator").start()

    if app is not None:
        app.exec()
    else:
        # Attente par tranches : une attente sans délai ne laisse pas passer Ctrl+C
        # sous Windows.
        while not stop_event.wait(0.2):
            pass
    stop_event.set()
    print("[arrêt] agent arrêté.", flush=True)
    # Sortie immédiate : les threads (micro, modèle, synthèse vocale) ne doivent pas
    # pouvoir retenir le processus.
    os._exit(0)


if __name__ == "__main__":
    main()
