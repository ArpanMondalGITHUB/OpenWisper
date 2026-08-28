"""Runnable checks for the parts with real logic. No mic, model, or network needed.

    python test_openwisper.py
"""

import io
import wave

import numpy as np

from openwisper import config, inject
from openwisper import polish as polish_mod
from openwisper.audio import SAMPLE_RATE, duration_s, to_16k
from openwisper.hotkey import HotkeyFSM, group_of
from openwisper.polish import Polisher, strip_wrapper
from openwisper.stt import vocab_prompt, wav_bytes

CHECKS = 0


def check(cond, label):
    global CHECKS
    assert cond, f"FAILED: {label}"
    CHECKS += 1


# --- key group normalization -------------------------------------------------
class FakeEnumKey:
    """Shaped like a pynput Key enum member: .name plus .value.vk."""

    def __init__(self, name, vk=None):
        self.name = name
        self.value = type("V", (), {"vk": vk})()


class FakeKeyCode:
    def __init__(self, char=None, vk=None):
        self.char = char
        self.vk = vk


def test_groups():
    check(group_of(FakeEnumKey("ctrl_l", 0xA2)) == "ctrl", "left ctrl -> ctrl")
    check(group_of(FakeEnumKey("ctrl_r", 0xA3)) == "ctrl", "right ctrl -> ctrl")
    check(group_of(FakeEnumKey("cmd", 0x5B)) == "win", "left win -> win")
    check(group_of(FakeEnumKey("cmd_r", 0x5C)) == "win", "right win -> win")
    check(group_of(FakeEnumKey("esc", 0x1B)) == "esc", "esc keeps its name")
    check(group_of(FakeKeyCode(char="V", vk=0x56)) == "v", "printable keys fold to lowercase")
    # name-only fallback, when the vk is not one we know
    check(group_of(FakeEnumKey("cmd_l")) == "win", "cmd_l -> win by name")
    check(group_of(FakeEnumKey("alt_gr")) == "alt", "alt_gr -> alt, not alt_g")


# --- push-to-talk state machine ---------------------------------------------
class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make_fsm(clock, tap_ms=350):
    events = []
    fsm = HotkeyFSM(
        ["ctrl", "win"], tap_ms,
        on_start=lambda: events.append("start"),
        on_stop=lambda: events.append("stop"),
        on_cancel=lambda reason: events.append(f"cancel:{reason}"),
        clock=clock,
    )
    return fsm, events


def test_hold():
    clock = Clock()
    fsm, events = make_fsm(clock)
    fsm.press("ctrl")
    check(events == [], "one modifier alone does nothing")
    fsm.press("win")
    check(events == ["start"], "completing the combo starts recording")
    clock.t = 1.2
    fsm.release("win")
    check(events == ["start", "stop"], "a real hold stops on release")
    check(fsm.state == HotkeyFSM.BUSY, "hold ends in BUSY")
    fsm.release("ctrl")
    check(fsm.combo_released(), "combo reads as released once both keys are up")
    fsm.done()
    check(fsm.state == HotkeyFSM.IDLE, "done() returns to idle")


def test_tap_latches():
    clock = Clock()
    fsm, events = make_fsm(clock)
    fsm.press("ctrl")
    fsm.press("win")
    clock.t = 0.1
    fsm.release("win")
    fsm.release("ctrl")
    check(events == ["start"], "a quick tap keeps recording")
    check(fsm.state == HotkeyFSM.LATCHED, "quick tap latches")
    fsm.press("ctrl")
    check(events == ["start"], "a partial combo does not stop a latched recording")
    fsm.press("win")
    check(events == ["start", "stop"], "the next full combo stops it")


def test_other_key_cancels():
    clock = Clock()
    fsm, events = make_fsm(clock)
    fsm.press("ctrl")
    fsm.press("win")
    fsm.press("left")  # Ctrl+Win+Left = switch virtual desktop
    check(events == ["start", "cancel:shortcut"], "OS shortcuts cancel instead of dictating")
    check(fsm.state == HotkeyFSM.IDLE, "cancelled combo returns to idle")


def test_esc_cancels_latched():
    clock = Clock()
    fsm, events = make_fsm(clock)
    fsm.press("ctrl")
    fsm.press("win")
    clock.t = 0.1
    fsm.release("win")
    fsm.release("ctrl")
    fsm.press("esc")
    check(events == ["start", "cancel:esc"], "esc discards a latched recording")
    check(fsm.state == HotkeyFSM.IDLE, "esc returns to idle")


def test_force_stop():
    clock = Clock()
    fsm, events = make_fsm(clock)
    fsm.press("ctrl")
    fsm.press("win")
    fsm.force_stop()
    check(events == ["start", "stop"], "the max-duration watchdog can stop a recording")
    fsm.force_stop()
    check(events == ["start", "stop"], "force_stop is a no-op once busy")


# --- config -----------------------------------------------------------------
def test_config_merge():
    merged = config.merge(config.DEFAULTS, {"stt": {"backend": "cloud"}, "tap_ms": 200})
    check(merged["stt"]["backend"] == "cloud", "user value wins")
    check(merged["tap_ms"] == 200, "top-level user value wins")
    check(merged["stt"]["local"]["model"] == "small.en", "untouched nested defaults survive")
    check(merged["polish"]["model"] == "claude-haiku-4-5", "untouched sections survive")
    check(config.DEFAULTS["stt"]["backend"] == "local", "defaults are not mutated")


# --- audio / wav ------------------------------------------------------------
def test_duration_and_wav():
    check(duration_s(np.zeros(2400, dtype=np.float32)) == 0.15, "2400 samples is 150ms")
    check(duration_s(np.zeros(2400)) * 1000 < config.DEFAULTS["min_ms"],
          "a 150ms tap is below the discard threshold")
    check(duration_s(np.zeros(SAMPLE_RATE)) == 1.0, "16000 samples is one second")

    tone = (0.5 * np.sin(2 * np.pi * 440 * np.arange(SAMPLE_RATE) / SAMPLE_RATE)).astype(np.float32)
    with wave.open(io.BytesIO(wav_bytes(tone)), "rb") as wav:
        check(wav.getframerate() == SAMPLE_RATE, "wav upload is 16 kHz")
        check(wav.getnchannels() == 1, "wav upload is mono")
        check(wav.getsampwidth() == 2, "wav upload is 16-bit")
        check(wav.getnframes() == SAMPLE_RATE, "no samples lost encoding the wav")

    check(vocab_prompt(["Arpan", " "]) == "Vocabulary: Arpan.", "blank dictionary entries dropped")
    check(vocab_prompt([]) == "", "empty dictionary yields no prompt")


def test_resample():
    check(to_16k(np.zeros(0, dtype=np.float32), 48000).size == 0, "empty audio survives")
    same = np.ones(100, dtype=np.float32)
    check(to_16k(same, SAMPLE_RATE) is same, "already 16 kHz is not touched")

    # a 440 Hz tone at 48 kHz must come out one second long, still 440 Hz, still float32
    src = 48000
    tone = (0.5 * np.sin(2 * np.pi * 440 * np.arange(src) / src)).astype(np.float32)
    out = to_16k(tone, src)
    check(out.dtype == np.float32, "resampled audio stays float32")
    check(abs(duration_s(out) - 1.0) < 0.01, "48 kHz second becomes a 16 kHz second")
    peak = np.argmax(np.abs(np.fft.rfft(out))) * SAMPLE_RATE / len(out)
    check(abs(peak - 440) < 10, f"pitch preserved through resampling (got {peak:.0f} Hz)")
    check(abs(np.abs(out).max() - 0.5) < 0.1, "amplitude roughly preserved")

    check(abs(duration_s(to_16k(np.zeros(44100, dtype=np.float32), 44100)) - 1.0) < 0.01,
          "non-integer ratios resample too")


def test_clipboard_roundtrip():
    """Real Win32 clipboard. Saves and restores whatever you had copied."""
    if not inject._WINDOWS:
        return
    saved = inject.get_text()
    try:
        # the emoji is the point: sizing the buffer by len() truncates surrogate pairs
        probe = "openwisper — café \U0001f3a4"
        check(inject.set_text(probe), "clipboard accepts our text")
        check(inject.get_text() == probe, "non-BMP characters survive the round-trip")
    finally:
        if saved is not None:
            inject.set_text(saved)


# --- polish -----------------------------------------------------------------
def test_strip_wrapper():
    check(strip_wrapper("Here is the cleaned text:\nSend this Friday.") == "Send this Friday.",
          "chatty preamble removed")
    check(strip_wrapper("Sure:\nhello there") == "hello there", "short preamble removed")
    check(strip_wrapper('"Send this Friday."') == "Send this Friday.", "wrapping quotes removed")
    check(strip_wrapper("Agenda:\n- one\n- two") == "Agenda:\n- one\n- two",
          "dictated text that happens to start with a colon line is left alone")
    check(strip_wrapper('He said "no" and left.') == 'He said "no" and left.',
          "inner quotes are left alone")
    check(strip_wrapper("  plain text  ") == "plain text", "plain text just gets trimmed")


class FakeResponse:
    def __init__(self, text, stop_reason="end_turn"):
        self.content = [type("B", (), {"type": "text", "text": text})()]
        self.stop_reason = stop_reason


class FakeClient:
    """Stands in for anthropic.Anthropic: with_options(...).messages.create(...)."""

    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = 0
        self.messages = type("M", (), {"create": self._create})()

    def _create(self, **kwargs):
        self.calls += 1
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response

    def with_options(self, **kwargs):
        return self


def make_polisher(client):
    polisher = Polisher(
        config.merge(config.DEFAULTS, {"polish": {"api_key": "test-key"}}),
        ["OpenWisper"],
    )
    polisher._client = client
    return polisher


def test_polish_never_loses_text():
    raw = "um so send this to arpan on friday"

    boom = FakeClient(error=RuntimeError("connection reset"))
    check(make_polisher(boom).polish(raw) == raw, "network failure returns the raw transcript")

    refused = FakeClient(FakeResponse("", stop_reason="refusal"))
    check(make_polisher(refused).polish(raw) == raw, "a refusal returns the raw transcript")

    empty = FakeClient(FakeResponse("   "))
    check(make_polisher(empty).polish(raw) == raw, "an empty reply returns the raw transcript")

    good = FakeClient(FakeResponse("Send this to Arpan on Friday."))
    polisher = make_polisher(good)
    check(polisher.polish(raw) == "Send this to Arpan on Friday.", "a good reply is used")
    check(good.kwargs["model"] == "claude-haiku-4-5", "uses the configured model")
    check(good.kwargs["temperature"] == 0, "deterministic cleanup")
    check("OpenWisper" in good.kwargs["system"], "dictionary reaches the system prompt")
    check(raw in good.kwargs["messages"][0]["content"], "the transcript is sent verbatim")

    skipped = FakeClient(FakeResponse("nope"))
    polisher = make_polisher(skipped)
    check(polisher.polish("hello there") == "hello there", "very short text is passed through")
    check(skipped.calls == 0, "no API call for very short text")


def test_polish_disabled_without_key():
    polisher = Polisher(config.merge(config.DEFAULTS, {}), [])
    if not polisher.api_key:  # skip if the machine actually has a key in the env
        check(not polisher.enabled, "polish disables itself without a key")
        check(polisher.polish("um so this is a longer sentence") ==
              "um so this is a longer sentence", "disabled polish passes text through")


def test_polish_openai_backend():
    """The free path: any OpenAI-compatible /chat/completions server, key optional."""
    ollama = Polisher(config.merge(config.DEFAULTS, {"polish": {
        "backend": "openai", "base_url": "http://localhost:11434/v1", "model": "llama3.2"}}), [])
    check(ollama.enabled, "a local server needs no api key")
    check(ollama.reason == "", "no complaint when base_url is set")

    misconfigured = Polisher(config.merge(config.DEFAULTS, {"polish": {"backend": "openai"}}), [])
    check(not misconfigured.enabled, "openai backend without base_url stays off")
    check("base_url" in misconfigured.reason, "and says why")

    sent = {}

    class FakeHttp:
        @staticmethod
        def post(url, headers=None, json=None, timeout=None):
            sent.update(url=url, headers=headers, body=json)
            return type("R", (), {
                "raise_for_status": lambda self: None,
                "json": lambda self: {"choices": [{"message": {
                    "content": "Send this to Arpan on Friday."}}]},
            })()

    groq = Polisher(config.merge(config.DEFAULTS, {"polish": {
        "backend": "openai", "base_url": "https://api.groq.com/openai/v1/",
        "model": "llama-3.3-70b-versatile", "api_key": "gsk-test"}}), ["OpenWisper"])

    real_http = polish_mod._http
    polish_mod._http = lambda: FakeHttp
    try:
        out = groq.polish("um so send this to arpan on friday")
    finally:
        polish_mod._http = real_http

    check(out == "Send this to Arpan on Friday.", "openai backend returns cleaned text")
    check(sent["url"] == "https://api.groq.com/openai/v1/chat/completions",
          f"trailing slash in base_url does not double up (got {sent.get('url')})")
    check(sent["headers"]["Authorization"] == "Bearer gsk-test", "bearer key sent")
    check(sent["body"]["model"] == "llama-3.3-70b-versatile", "uses the configured model")
    check(sent["body"]["messages"][0]["role"] == "system", "system prompt as a system message")
    check("OpenWisper" in sent["body"]["messages"][0]["content"], "dictionary reaches the prompt")
    check("arpan" in sent["body"]["messages"][1]["content"], "transcript sent verbatim")
    check(sent["body"]["temperature"] == 0, "deterministic cleanup")


def test_polish_openai_never_loses_text():
    raw = "um so send this to arpan on friday"
    groq = Polisher(config.merge(config.DEFAULTS, {"polish": {
        "backend": "openai", "base_url": "http://localhost:11434/v1", "model": "x"}}), [])

    class Boom:
        @staticmethod
        def post(*a, **kw):
            raise RuntimeError("connection refused")

    real_http = polish_mod._http
    polish_mod._http = lambda: Boom
    try:
        check(groq.polish(raw) == raw, "a dead local server returns the raw transcript")
    finally:
        polish_mod._http = real_http


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print(f"ok - {CHECKS} checks passed")
