"""Microphone capture straight into the array shape Whisper wants: 16 kHz mono float32."""

import threading

import numpy as np

SAMPLE_RATE = 16000
BLOCK = 1024


def duration_s(samples: np.ndarray) -> float:
    return len(samples) / SAMPLE_RATE


def list_devices() -> str:
    import sounddevice as sd

    return str(sd.query_devices())


def to_16k(samples: np.ndarray, src_rate: int) -> np.ndarray:
    """Down-sample to Whisper's rate. Box-filtered first: bare decimation folds
    everything above 8 kHz back into the speech band as aliasing."""
    if src_rate == SAMPLE_RATE or not len(samples):
        return samples
    width = round(src_rate / SAMPLE_RATE)
    if width > 1:
        samples = np.convolve(samples, np.full(width, 1 / width, dtype=np.float32),
                              mode="same")
    step = src_rate / SAMPLE_RATE
    n = int(len(samples) / step)
    out = np.interp(np.arange(n) * step, np.arange(len(samples)), samples)
    return out.astype(np.float32)


class Recorder:
    """Records to memory while held.

    We ask the device for 16 kHz because MME and DirectSound resample in the Windows
    audio engine for free. WASAPI and WDM-KS refuse any rate but the device's own, so
    for those we open native and down-sample on the way out.
    """

    def __init__(self, device=None):
        self.device = device
        self.rate = SAMPLE_RATE
        self._stream = None
        self._blocks = []
        self._frames = 0
        self._level = 0.0
        self._lock = threading.Lock()

    def _callback(self, indata, frames, time_info, status):
        with self._lock:
            self._blocks.append(indata.copy())
            self._frames += frames
        self._level = float(np.abs(indata).max()) if frames else 0.0

    def _open(self, sd, rate):
        return sd.InputStream(
            samplerate=rate,
            channels=1,
            dtype="float32",
            blocksize=BLOCK,
            device=self.device,
            callback=self._callback,
        )

    def start(self) -> None:
        import sounddevice as sd

        with self._lock:
            self._blocks = []
            self._frames = 0
        self._level = 0.0
        self.rate = SAMPLE_RATE
        try:
            self._stream = self._open(sd, SAMPLE_RATE)
        except sd.PortAudioError:
            native = int(sd.query_devices(self.device, "input")["default_samplerate"])
            if native == SAMPLE_RATE:
                raise  # the rate was never the problem
            self.rate = native
            self._stream = self._open(sd, native)
        self._stream.start()

    def stop(self) -> np.ndarray:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        self._level = 0.0
        with self._lock:
            blocks, self._blocks = self._blocks, []
        if not blocks:
            return np.zeros(0, dtype=np.float32)
        return to_16k(np.concatenate(blocks, axis=0).reshape(-1), self.rate)

    @property
    def level(self) -> float:
        """Peak of the most recent block, 0..1, for the HUD meter."""
        return self._level

    @property
    def elapsed(self) -> float:
        return self._frames / self.rate

    @property
    def recording(self) -> bool:
        return self._stream is not None
