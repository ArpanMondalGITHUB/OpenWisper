"""Floating status pill (tkinter) + system tray icon (pystray).

The pill is deliberately never activated: on Windows it gets WS_EX_NOACTIVATE and
WS_EX_TRANSPARENT, so it can't steal focus (which would send the paste to the wrong
window) and clicks pass straight through it. Visibility is alpha, not map/unmap, for the
same reason.
"""

import ctypes
import os
import queue
import sys
import threading
import tkinter as tk

W, H = 260, 46
BG = "#17181c"
COLORS = {
    "idle": "#5a5f6a",
    "loading": "#5a5f6a",
    "listening": "#ff4d4f",
    "thinking": "#f0a020",
    "done": "#52c41a",
    "error": "#ff4d4f",
}
LABELS = {
    "loading": "Loading model…",
    "listening": "Listening",
    "thinking": "Transcribing…",
}
LINGER_MS = {"done": 1400, "error": 3000}

_GWL_EXSTYLE = -20
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TRANSPARENT = 0x00000020


class Hud:
    def __init__(self, level_fn=None, on_quit=None, on_toggle=None):
        self.level_fn = level_fn or (lambda: 0.0)
        self.on_quit = on_quit or (lambda: None)
        self.on_toggle = on_toggle or (lambda enabled: None)
        self.enabled = True
        self._q = queue.Queue()
        self._state = "idle"
        self._root = None
        self._icon = None
        self._hide_job = None

    # --- called from any thread -------------------------------------------------
    def post(self, state: str, text: str = "") -> None:
        self._q.put((state, text))

    def stop(self) -> None:
        if self._icon is not None:
            self._icon.stop()
        if self._root is not None:
            self._root.after(0, self._root.destroy)

    # --- main thread only ------------------------------------------------------
    def run(self) -> None:
        self._build()
        self._start_tray()
        self._tick()
        self._root.mainloop()

    def _build(self) -> None:
        self._root = root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.0)
        root.configure(bg=BG)

        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        root.geometry(f"{W}x{H}+{(screen_w - W) // 2}+{screen_h - H - 90}")

        self._canvas = tk.Canvas(root, width=W, height=H, bg=BG,
                                 highlightthickness=0, bd=0)
        self._canvas.pack()
        r = H // 2
        self._canvas.create_oval(0, 0, H, H, fill=BG, outline=BG)
        self._canvas.create_oval(W - H, 0, W, H, fill=BG, outline=BG)
        self._canvas.create_rectangle(r, 0, W - r, H, fill=BG, outline=BG)
        self._dot = self._canvas.create_oval(18, r - 6, 30, r + 6, fill=COLORS["idle"],
                                             outline="")
        self._label = self._canvas.create_text(42, r - 5, text="", anchor="w",
                                              fill="#f2f3f5",
                                              font=("Segoe UI", 10))
        self._bar = self._canvas.create_rectangle(42, r + 8, 42, r + 12,
                                                  fill=COLORS["listening"], outline="")
        root.update_idletasks()
        self._make_unfocusable()

    def _make_unfocusable(self) -> None:
        if sys.platform != "win32":
            return
        try:
            hwnd = self._root.winfo_id()
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, _GWL_EXSTYLE,
                                  style | _WS_EX_NOACTIVATE | _WS_EX_TRANSPARENT)
        except Exception as exc:  # a cosmetic feature must never take the app down
            print(f"[openwisper] could not make the HUD click-through: {exc}")

    def _show(self, visible: bool) -> None:
        self._root.attributes("-alpha", 0.92 if visible else 0.0)
        if visible:
            self._root.attributes("-topmost", True)

    def _tick(self) -> None:
        try:
            while True:
                state, text = self._q.get_nowait()
                self._apply(state, text)
        except queue.Empty:
            pass

        if self._state == "listening":
            level = min(1.0, max(0.0, self.level_fn() * 3.0))  # speech rarely nears 1.0
            self._canvas.coords(self._bar, 42, H // 2 + 8,
                                42 + int((W - 60) * level), H // 2 + 12)
        self._root.after(50, self._tick)

    def _apply(self, state: str, text: str) -> None:
        self._state = state
        if self._hide_job is not None:
            self._root.after_cancel(self._hide_job)
            self._hide_job = None

        color = COLORS.get(state, COLORS["idle"])
        self._canvas.itemconfig(self._dot, fill=color)
        self._canvas.itemconfig(self._label, text=text or LABELS.get(state, ""))
        self._canvas.coords(self._bar, 42, H // 2 + 8, 42, H // 2 + 12)
        self._set_tray_color(color)

        if state == "idle":
            self._show(False)
            return
        self._show(True)
        if state in LINGER_MS:
            self._hide_job = self._root.after(LINGER_MS[state],
                                              lambda: self._apply("idle", ""))

    # --- tray ------------------------------------------------------------------
    def _tray_image(self, color: str):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(img).ellipse((8, 8, 56, 56), fill=color)
        return img

    def _set_tray_color(self, color: str) -> None:
        if self._icon is not None:
            try:
                self._icon.icon = self._tray_image(color)
            except Exception:
                pass

    def _start_tray(self) -> None:
        try:
            import pystray
        except ImportError:
            print("[openwisper] pystray missing; running without a tray icon")
            return

        from .config import config_dir, history_path

        def toggle(icon, item):
            self.enabled = not self.enabled
            self.on_toggle(self.enabled)

        def open_path(path):
            def handler(icon, item):
                try:
                    os.startfile(str(path))
                except OSError as exc:
                    print(f"[openwisper] cannot open {path}: {exc}")
            return handler

        def quit_app(icon, item):
            self.on_quit()
            self.stop()

        menu = pystray.Menu(
            pystray.MenuItem("Enabled", toggle, checked=lambda item: self.enabled),
            pystray.MenuItem("Open history", open_path(history_path())),
            pystray.MenuItem("Open config folder", open_path(config_dir())),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", quit_app),
        )
        self._icon = pystray.Icon("openwisper", self._tray_image(COLORS["idle"]),
                                  "OpenWisper", menu)
        threading.Thread(target=self._icon.run, daemon=True).start()


class ConsoleHud:
    """Stand-in for --once and headless runs: same post()/run() surface, prints instead."""

    def __init__(self, level_fn=None, on_quit=None, on_toggle=None):
        self.enabled = True
        self.on_quit = on_quit or (lambda: None)
        self._done = threading.Event()

    def post(self, state: str, text: str = "") -> None:
        if state != "idle":
            print(f"[{state}] {text or LABELS.get(state, '')}".rstrip())

    def run(self) -> None:
        try:
            self._done.wait()
        except KeyboardInterrupt:
            self.on_quit()

    def stop(self) -> None:
        self._done.set()
