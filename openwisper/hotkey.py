"""Global push-to-talk hotkey: pynput events -> normalized key groups -> state machine.

Left/right modifiers are folded into one group ("ctrl", "win", "alt", "shift") because
pynput reports ctrl_l/ctrl_r/cmd_l/cmd_r inconsistently across layouts. A combo is held
when every group in it has at least one physical key down.
"""

import time

# vk codes are the reliable signal on Windows; names are the fallback.
_VK_GROUPS = {
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
    0x5B: "win", 0x5C: "win",
}


def group_of(key) -> str:
    """Map a pynput key (Key enum member or KeyCode) to a group name."""
    vk = getattr(key, "vk", None)
    if vk is None:
        vk = getattr(getattr(key, "value", None), "vk", None)
    if vk in _VK_GROUPS:
        return _VK_GROUPS[vk]

    name = getattr(key, "name", None)
    if name:
        for suffix in ("_gr", "_l", "_r"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        return "win" if name == "cmd" else name

    char = getattr(key, "char", None)
    if char:
        return char.lower()
    return f"vk{vk}" if vk is not None else "unknown"


class HotkeyFSM:
    """Push-to-talk state machine. Pure: feed it group names and a clock.

    IDLE     --combo complete-->   ARMED    (start recording)
    ARMED    --other key down-->   IDLE     (cancel: keeps Ctrl+Win+Left/D/V working)
    ARMED    --release, quick-->   LATCHED  (hands-free, next combo stops it)
    ARMED    --release, held-->    BUSY     (stop, process)
    LATCHED  --combo / esc-->      BUSY / IDLE
    BUSY     --done()-->           IDLE
    """

    IDLE, ARMED, LATCHED, BUSY = "idle", "armed", "latched", "busy"

    def __init__(self, combo, tap_ms=350, on_start=None, on_stop=None,
                 on_cancel=None, clock=time.monotonic):
        self.combo = [g.lower() for g in combo]
        self.tap_s = tap_ms / 1000.0
        self.on_start = on_start or (lambda: None)
        self.on_stop = on_stop or (lambda: None)
        self.on_cancel = on_cancel or (lambda reason: None)
        self.clock = clock
        self.held = set()
        self.state = self.IDLE
        self.t0 = 0.0

    def complete(self) -> bool:
        return all(g in self.held for g in self.combo)

    def press(self, group: str) -> None:
        self.held.add(group)

        if self.state == self.ARMED:
            if group not in self.combo:
                self.state = self.IDLE
                self.on_cancel("shortcut")
            return

        if self.state == self.LATCHED:
            if group == "esc":
                self.state = self.IDLE
                self.on_cancel("esc")
            elif self.complete():
                self.state = self.BUSY
                self.on_stop()
            return

        if self.state == self.IDLE and self.complete():
            self.state = self.ARMED
            self.t0 = self.clock()
            self.on_start()

    def release(self, group: str) -> None:
        self.held.discard(group)
        if self.state != self.ARMED or self.complete():
            return
        if group not in self.combo:
            return
        if self.clock() - self.t0 < self.tap_s:
            self.state = self.LATCHED
        else:
            self.state = self.BUSY
            self.on_stop()

    def done(self) -> None:
        """Called by the pipeline when a dictation finishes (or fails)."""
        self.state = self.IDLE

    def force_stop(self) -> None:
        """Stop from outside the keyboard, e.g. the max-duration watchdog."""
        if self.state in (self.ARMED, self.LATCHED):
            self.state = self.BUSY
            self.on_stop()

    def combo_released(self) -> bool:
        """True when no key of the combo is physically held (paste safety gate)."""
        return not any(g in self.held for g in self.combo)


class HotkeyListener:
    """Translates pynput keyboard events into HotkeyFSM group events."""

    def __init__(self, fsm: HotkeyFSM):
        self.fsm = fsm
        self._listener = None

    def start(self) -> None:
        from pynput import keyboard

        self._listener = keyboard.Listener(
            on_press=lambda k: self.fsm.press(group_of(k)),
            on_release=lambda k: self.fsm.release(group_of(k)),
        )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()

    def wait_for_release(self, timeout=1.0) -> None:
        """Block until the hotkey is physically up.

        Ctrl+Win+V is Windows Clipboard History, so pasting while Win is still held
        opens that panel instead of inserting text.
        """
        deadline = time.monotonic() + timeout
        while not self.fsm.combo_released() and time.monotonic() < deadline:
            time.sleep(0.02)
