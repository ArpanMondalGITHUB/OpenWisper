"""Speech-to-text: local faster-whisper (default) or any OpenAI-compatible endpoint."""

import io
import os
import threading
import wave

import numpy as np

from .audio import SAMPLE_RATE


def vocab_prompt(dictionary) -> str:
    """Names and jargon, fed to Whisper as leading context so it spells them right."""
    words = [w.strip() for w in (dictionary or []) if w and w.strip()]
    return "Vocabulary: " + ", ".join(words) + "." if words else ""


def wav_bytes(samples: np.ndarray, rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
        out.writeframes(pcm.tobytes())
    return buf.getvalue()


class LocalWhisper:
    def __init__(self, model="small.en", device="cpu", compute_type="int8",
                 language="en", dictionary=None):
        self.model_name = model
        self.device = device
        self.compute_type = compute_type
        self.language = language
        self.prompt = vocab_prompt(dictionary) or None
        self._model = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return f"local:{self.model_name}"

    def load(self) -> None:
        """Idempotent. Call from a background thread at startup: 1-5s of model load."""
        with self._lock:
            if self._model is not None:
                return
            from faster_whisper import WhisperModel

            try:
                self._model = WhisperModel(
                    self.model_name, device=self.device, compute_type=self.compute_type
                )
            except Exception as exc:
                if self.device == "cpu":
                    raise
                print(f"[openwisper] {self.device} unavailable ({exc}); falling back to cpu")
                self.device, self.compute_type = "cpu", "int8"
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")

    def transcribe(self, samples: np.ndarray) -> str:
        self.load()
        segments, _info = self._model.transcribe(
            samples,
            language=self.language or None,
            beam_size=1,                      # greedy: this is a latency-critical path
            vad_filter=True,                  # trims silence, kills trailing hallucinations
            condition_on_previous_text=False,
            initial_prompt=self.prompt,
        )
        # segments is a lazy generator - nothing runs until it is consumed.
        return " ".join(s.text.strip() for s in segments).strip()


class CloudWhisper:
    """Any OpenAI-compatible /audio/transcriptions endpoint: Groq, OpenAI, local servers."""

    def __init__(self, base_url, model, api_key, language="en", dictionary=None):
        self.base_url = base_url.rstrip("/")
        self.model_name = model
        self.api_key = api_key
        self.language = language
        self.prompt = vocab_prompt(dictionary)

    @property
    def name(self) -> str:
        return f"cloud:{self.model_name}"

    def load(self) -> None:
        pass

    def transcribe(self, samples: np.ndarray) -> str:
        try:
            import httpx2 as httpx
        except ImportError:
            import httpx

        data = {"model": self.model_name, "response_format": "json"}
        if self.language:
            data["language"] = self.language
        if self.prompt:
            data["prompt"] = self.prompt

        resp = httpx.post(
            f"{self.base_url}/audio/transcriptions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            files={"file": ("audio.wav", wav_bytes(samples), "audio/wav")},
            data=data,
            timeout=30.0,
        )
        resp.raise_for_status()
        return (resp.json().get("text") or "").strip()


def build(cfg: dict):
    """Pick a backend from config, falling back to local if the cloud key is missing."""
    stt = cfg["stt"]
    dictionary = cfg.get("dictionary")
    if stt.get("backend") == "cloud":
        cloud = stt["cloud"]
        key = cloud.get("api_key") or os.environ.get(cloud["api_key_env"], "")
        if key:
            return CloudWhisper(cloud["base_url"], cloud["model"], key,
                                stt.get("language"), dictionary)
        print(f"[openwisper] ${cloud['api_key_env']} not set; using the local model")
    local = stt["local"]
    return LocalWhisper(local["model"], local["device"], local["compute_type"],
                        stt.get("language"), dictionary)