"""Wiring: hotkey -> record -> transcribe -> polish -> paste."""

import threading
import time
import traceback

from . import config, inject, stt
from .audio import Recorder, duration_s
from .hotkey import HotkeyFSM, HotkeyListener
from .hud import ConsoleHud, Hud
from .polish import Polisher


class App:
    def __init__(self, cfg: dict, once: bool = False, headless: bool = False):
        self.cfg = cfg
        self.once = once
        self._closing = False

        self.recorder = Recorder(cfg["input_device"])
        self.stt = stt.build(cfg)
        self.polisher = Polisher(cfg, cfg.get("dictionary"))
        self.fsm = HotkeyFSM(
            cfg["hotkey"], cfg["tap_ms"],
            on_start=self._start_recording,
            on_stop=self._stop_recording,
            on_cancel=self._cancel,
        )
        self.listener = HotkeyListener(self.fsm)

        hud_cls = ConsoleHud if (once or headless) else Hud
        self.hud = hud_cls(
            level_fn=lambda: self.recorder.level,
            on_quit=self._quit,
            on_toggle=lambda on: print(f"[openwisper] {'enabled' if on else 'paused'}"),
        )

    # --- lifecycle -------------------------------------------------------------
    def start(self) -> None:
        combo = "+".join(self.cfg["hotkey"])
        print(f"[openwisper] hold {combo} to dictate, tap it for hands-free, Esc cancels")
        print(f"[openwisper] stt={self.stt.name} polish="
              f"{self.polisher.model if self.polisher.enabled else f'off ({self.polisher.reason})'}")
        threading.Thread(target=self._preload, daemon=True).start()
        threading.Thread(target=self._watchdog, daemon=True).start()
        self.listener.start()
        try:
            self.hud.run()
        except KeyboardInterrupt:
            pass
        finally:
            self._quit()

    def _quit(self) -> None:
        self._closing = True
        self.listener.stop()

    def _preload(self) -> None:
        """Pay the model-load cost at startup, not on the first dictation."""
        self.hud.post("loading")
        try:
            self.stt.load()
            self.polisher.load()
        except Exception as exc:
            self.hud.post("error", f"{type(exc).__name__}: {exc}"[:44])
            traceback.print_exc()
            return
        if self.fsm.state == HotkeyFSM.IDLE:
            self.hud.post("idle")

    def _watchdog(self) -> None:
        limit = self.cfg["max_seconds"]
        while not self._closing:
            if self.recorder.recording and self.recorder.elapsed >= limit:
                self.fsm.force_stop()
            time.sleep(0.2)

    # --- hotkey callbacks ------------------------------------------------------
    def _start_recording(self) -> None:
        if not self.hud.enabled:
            self.fsm.done()
            return
        try:
            self.recorder.start()
        except Exception as exc:
            self.fsm.done()
            print(f"[openwisper] microphone unavailable: {exc}\n"
                  "  Settings > Privacy & security > Microphone must allow desktop apps;\n"
                  "  then pick a working device with --list-devices -> config input_device")
            self.hud.post("error", "mic unavailable (see console)")
            return
        self.hud.post("listening")

    def _stop_recording(self) -> None:
        audio = self.recorder.stop()
        threading.Thread(target=self._process, args=(audio,), daemon=True).start()

    def _cancel(self, reason: str) -> None:
        if self.recorder.recording:
            self.recorder.stop()
        self.hud.post("idle")

    # --- pipeline (worker thread) ---------------------------------------------
    def _process(self, audio) -> None:
        try:
            seconds = duration_s(audio)
            if seconds * 1000 < self.cfg["min_ms"]:
                self.hud.post("idle")
                return

            self.hud.post("thinking")
            raw = self.stt.transcribe(audio)
            if not raw:
                self.hud.post("error", "no speech")
                return
            final = self.polisher.polish(raw)

            # Ctrl+Win+V opens Clipboard History: never paste while the combo is held.
            self.listener.wait_for_release()
            inject.insert(final, self.cfg["insert_method"], self.cfg["restore_clipboard"])

            if self.cfg["history"]:
                config.log_history(seconds, raw, final)
            self.hud.post("done", final if len(final) <= 34 else final[:31] + "…")

            if self.once:
                print(f"\n  raw   : {raw}\n  final : {final}\n  {seconds:.1f}s")
                self.hud.stop()
        except Exception as exc:
            traceback.print_exc()
            self.hud.post("error", f"{type(exc).__name__}: {exc}"[:44])
        finally:
            self.fsm.done()
