"""Match a local splash WAV with the fingerprint scorer from wow-fishing-forever.

Adapted from the features.py and fingerprint.py modules at
https://github.com/rsamf/wow-fishing-forever/tree/b1b88a35c9d2446806e1c8e2bbce3db85844f1c2/src/wowfish/audio
"""

# MIT License
#
# Copyright (c) 2019-2026 Richard Franklin
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from __future__ import annotations

import wave
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


@dataclass(frozen=True)
class MelParams:
    sample_rate: int = 22050
    n_fft: int = 512
    # 2.9 ms. The onset correlation peak is one hop wide, so at hop 256 (11.6 ms) a real bite's
    # score swung 0.77-0.94 with where the splash fell between frames; at 64 the swing is 0.02.
    hop: int = 64
    n_mels: int = 40
    fmin: float = 300.0
    fmax: float = 8000.0

    @property
    def frame_s(self) -> float:
        return self.hop / self.sample_rate

    def frames_for(self, n_samples: int) -> int:
        if n_samples < self.n_fft:
            return 0
        return 1 + (n_samples - self.n_fft) // self.hop


DEFAULT_MEL = MelParams()

# Mean log-mel of a window below which there is nothing to match. Normalising near-silence
# turns its residual spectrum shape into scores of 0.5-0.6 against every clip, so such windows
# score NO_SCORE instead. In a loopback capture -20 is about -47 dBFS RMS; true silence sits at
# -30 to -40 and the quietest real bite seen so far at about -7.
SILENCE_LEVEL_DB = -20.0


def _hz_to_mel(f: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(f) / 700.0)


def _mel_to_hz(m: np.ndarray) -> np.ndarray:
    return 700.0 * (10.0 ** (m / 2595.0) - 1.0)


@lru_cache(maxsize=8)
def mel_filterbank(p: MelParams) -> np.ndarray:
    """(n_mels, n_fft // 2 + 1) triangular filters; every band covers at least one FFT bin."""
    n_bins = p.n_fft // 2 + 1
    mel_points = np.linspace(_hz_to_mel(p.fmin), _hz_to_mel(p.fmax), p.n_mels + 2)
    bins = np.floor((p.n_fft + 1) * _mel_to_hz(mel_points) / p.sample_rate).astype(int)
    bins = np.clip(bins, 0, n_bins - 1)
    fb = np.zeros((p.n_mels, n_bins), dtype=np.float32)
    for i in range(p.n_mels):
        left, centre, right = bins[i], bins[i + 1], bins[i + 2]
        centre = max(centre, left + 1)
        right = max(right, centre + 1)
        fb[i, left:centre] = (np.arange(left, centre) - left) / (centre - left)
        fb[i, centre:right] = (right - np.arange(centre, right)) / (right - centre)
    return fb


@lru_cache(maxsize=4)
def _window(n_fft: int) -> np.ndarray:
    return np.hanning(n_fft).astype(np.float32)


def log_mel(samples: np.ndarray, p: MelParams) -> np.ndarray:
    """(T, n_mels) in dB. T = p.frames_for(len(samples)); zero rows when the input is too short."""
    n = p.frames_for(len(samples))
    if n == 0:
        return np.zeros((0, p.n_mels), dtype=np.float32)
    idx = np.arange(p.n_fft)[None, :] + p.hop * np.arange(n)[:, None]
    frames = np.asarray(samples, dtype=np.float32)[idx] * _window(p.n_fft)
    power = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    return (10.0 * np.log10(power @ mel_filterbank(p).T + 1e-10)).astype(np.float32)


NO_SCORE = -1.0
_BLOCK = 2048  # windows scored per batch; keeps the normalised-window buffer under ~100 MB


@dataclass(frozen=True)
class Fingerprint:
    name: str
    feats: np.ndarray  # (L, n_mels), normalized by normalize_block

    @property
    def length(self) -> int:
        return len(self.feats)


def normalize_block(feats: np.ndarray) -> np.ndarray:
    """Remove each frame's mean across bands (gain, flat background), then zero-mean unit-norm."""
    f = feats - feats.mean(axis=-1, keepdims=True)
    f = f - f.mean(axis=(-2, -1), keepdims=True)
    norm = np.sqrt((f * f).sum(axis=(-2, -1), keepdims=True)) + 1e-9
    return f / norm


def build_fingerprint(
    name: str, samples: np.ndarray, p: MelParams, onset_s: float = 0.8
) -> Fingerprint:
    feats = log_mel(samples[: int(onset_s * p.sample_rate)], p)
    if len(feats) < 2:
        raise ValueError(f"clip {name!r} is too short for a {onset_s}s onset fingerprint")
    return Fingerprint(name, normalize_block(feats).astype(np.float32))


def score_sequence(feats: np.ndarray, fp: Fingerprint) -> np.ndarray:
    """NCC of every trailing L-frame window of `feats` with `fp`.

    NO_SCORE before L frames exist and for windows quieter than SILENCE_LEVEL_DB.
    """
    t, length = len(feats), fp.length
    out = np.full(t, NO_SCORE, dtype=np.float32)
    if t < length:
        return out
    windows = sliding_window_view(feats, (length, feats.shape[1]))[:, 0]  # (t-L+1, L, n_mels)
    level = np.convolve(feats.mean(axis=1), np.ones(length) / length, mode="valid")
    for start in range(0, len(windows), _BLOCK):
        block = windows[start : start + _BLOCK]
        scores = np.einsum("tij,ij->t", normalize_block(block), fp.feats)
        quiet = level[start : start + len(block)] < SILENCE_LEVEL_DB
        lo = length - 1 + start
        out[lo : lo + len(block)] = np.where(quiet, NO_SCORE, scores)
    return out


class SplashMatcher:
    """Stream mono audio into the upstream log-mel fingerprint scorer."""

    def __init__(self, references, sample_rate, *, trim_reference=True):
        self.params = DEFAULT_MEL
        if sample_rate not in (self.params.sample_rate, self.params.sample_rate * 2):
            raise ValueError("Splash matching requires 22.05 or 44.1 kHz audio.")
        self.downsample = sample_rate != self.params.sample_rate
        paths = (references,) if isinstance(references, (str, Path)) else tuple(references)
        if not paths:
            raise ValueError("At least one splash reference is required.")
        self.fingerprints = tuple(
            build_fingerprint(Path(path).name, self._load_reference(path, trim_reference), self.params)
            for path in paths
        )
        self.history_size = max(fp.length for fp in self.fingerprints) - 1
        self.reset()

    def _load_reference(self, path, trim_reference):
        try:
            with wave.open(str(path), "rb") as wav:
                rate, channels, count = wav.getframerate(), wav.getnchannels(), wav.getnframes()
                if wav.getsampwidth() != 2 or channels not in (1, 2):
                    raise ValueError("Choose a 16-bit PCM WAV with one or two channels.")
                if not 8000 <= rate <= 192000 or not 0 < count <= rate * 5:
                    raise ValueError("Choose a WAV of one splash, up to 5 seconds long.")
                raw = wav.readframes(count)
        except (wave.Error, EOFError, OSError) as exc:
            raise ValueError(f"Could not read the splash WAV: {exc}") from exc
        if len(raw) != count * channels * 2:
            raise ValueError("The splash WAV is incomplete.")
        mono = np.frombuffer(raw, dtype="<i2").reshape(-1, channels).mean(axis=1) / 32768
        if rate != self.params.sample_rate:
            count = round(len(mono) * self.params.sample_rate / rate)
            mono = np.interp(np.linspace(0, len(mono) - 1, count), np.arange(len(mono)), mono)
        peak = np.max(np.abs(mono))
        if peak < 0.001:
            raise ValueError("The splash WAV is silent or too quiet.")
        if not trim_reference:
            # The bundled upstream clips are already aligned to their onset.
            return np.asarray(mono, dtype=np.float32)
        active = np.flatnonzero(np.abs(mono) >= peak * 0.06)
        first = max(0, active[0] - self.params.hop)
        end = min(len(mono), active[-1] + self.params.hop)
        if end - first < round(0.075 * self.params.sample_rate):
            raise ValueError("Choose a WAV with at least 75 ms of splash sound.")
        return np.asarray(mono[first:end], dtype=np.float32)

    def reset(self):
        self._native_tail = np.empty(0, dtype=np.float32)
        self._samples = np.empty(0, dtype=np.float32)
        self._features = np.empty((0, self.params.n_mels), dtype=np.float32)

    def feed(self, samples):
        """Return the best similarity score among the new windows, or None."""
        if self.downsample:
            # Convert 44.1 kHz capture to the upstream detector's 22.05 kHz,
            # preserving an odd sample at the boundary between read blocks.
            samples = np.concatenate((self._native_tail, samples))
            end = len(samples) & ~1
            self._native_tail = samples[end:]
            samples = samples[:end].reshape(-1, 2).mean(axis=1)
        self._samples = np.concatenate((self._samples, samples))
        new = log_mel(self._samples, self.params)
        if not len(new):
            return None
        self._samples = self._samples[len(new) * self.params.hop:]
        features = np.concatenate((self._features, new))
        self._features = features[-self.history_size:]
        best = NO_SCORE
        for fp in self.fingerprints:
            count = min(len(new), len(features) - fp.length + 1)
            if count > 0:
                scores = score_sequence(features[-(count + fp.length - 1):], fp)
                best = max(best, float(scores[-count:].max()))
        return best if best > NO_SCORE else None
