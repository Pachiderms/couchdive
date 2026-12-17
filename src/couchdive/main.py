"""Point d'entrée.

Threads :
- principal      : Qt (overlay) — Qt exige le thread principal
- Orchestrator   : attend une consigne, lance agent.run_task()
- VoiceListener  : micro -> texte -> user_inputs
- ConsoleInput   : clavier (terminal) -> user_inputs
- Speaker        : synthèse vocale
- KillSwitch     : double Échap -> stop_event
"""

from __future__ import annotations

import argparse
import ctypes
import queue
import sys
import threading


def set_dpi_awareness() -> None:
    """Sans ça, Windows met à l'échelle et les clics tombent à côté (écrans 125 %, 150 %…)."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor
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


def orchestrator(agent, user_inputs: queue.Queue, speaker) -> None:
    speaker.say("Prêt.")
    while True:
        goal = user_inputs.get()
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
    from couchdive.control.safety import KillSwitch, SafetyGate
    from couchdive.model.client import ModelClient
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
                        cfg.model.temperature, cfg.model.max_tokens)
    if not model.healthcheck():
        sys.exit(f"Serveur de modèle injoignable sur {cfg.model.base_url}. "
                 "Lance d'abord scripts/start_llama_server.ps1")

    user_inputs: queue.Queue[str] = queue.Queue()
    stop_event = threading.Event()
    mute_event = threading.Event()

    speaker = Speaker(mute_event, cfg.voice.tts_engine)
    speaker.start()

    listener = None
    if cfg.voice.enabled:
        from couchdive.voice.stt import VoiceListener
        v = cfg.voice
        listener = VoiceListener(user_inputs, mute_event, v.whisper_model, v.whisper_device,
                                 v.whisper_compute_type, v.language,
                                 v.vad_aggressiveness, v.silence_ms)
        listener.start()

    KillSwitch(stop_event).start()

    # Overlay (thread principal)
    app = None
    if cfg.overlay.enabled:
        from PyQt6.QtWidgets import QApplication
        from couchdive.ui.overlay import Overlay, OverlayBridge
        app = QApplication(sys.argv)
        bridge = OverlayBridge()
        overlay_widget = Overlay(bridge)
        overlay_widget.show()
    else:
        from couchdive.ui.null_bridge import NullBridge
        bridge = NullBridge()

    agent = Agent(
        cfg=cfg,
        model=model,
        capture=ScreenCapture(cfg.perception.monitor, cfg.perception.max_width),
        uia=UIAReader(cfg.perception.uia_max_elements) if cfg.perception.use_uia else None,
        executor=Executor(cfg.model.coord_mode, cfg.agent.mouse_move_duration_s),
        safety=SafetyGate(cfg.safety.confirm_keywords, cfg.safety.app_whitelist,
                          cfg.safety.app_blacklist),
        overlay=bridge,
        speaker=speaker,
        metrics=Metrics(cfg.metrics.csv_path),
        user_inputs=user_inputs,
        stop_event=stop_event,
        speech_started=listener.speech_started if listener else None,
    )

    threading.Thread(target=console_input, args=(user_inputs,), daemon=True,
                     name="ConsoleInput").start()
    threading.Thread(target=orchestrator, args=(agent, user_inputs, speaker), daemon=True,
                     name="Orchestrator").start()

    if app is not None:
        sys.exit(app.exec())
    threading.Event().wait()      # sans overlay : on attend indéfiniment (Ctrl+C pour quitter)


if __name__ == "__main__":
    main()
