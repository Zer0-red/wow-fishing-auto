"""Read speaker levels in a process that can be stopped if an audio driver hangs."""

import multiprocessing
import time
from contextlib import ExitStack

import numpy as np


def open_loopback(device_name=""):
    """Return a 'microphone' that records what the speakers are playing."""
    import soundcard as sc

    speaker = sc.default_speaker()
    if device_name:
        matches = [s for s in sc.all_speakers() if device_name.lower() in s.name.lower()]
        if not matches:
            names = ", ".join(s.name for s in sc.all_speakers())
            raise RuntimeError(f"No output device matching {device_name!r}. Available: {names}")
        speaker = matches[0]
    return speaker.name, sc.get_microphone(id=str(speaker.name), include_loopback=True)


def rms(block):
    """Loudness of an audio block (0.0 - ~1.0)."""
    if block.ndim > 1:
        block = block.mean(axis=1)
    return float(np.sqrt(np.mean(np.square(block))) + 1e-9)


class CaptureStopped(Exception):
    """The session was stopped while waiting for audio."""


def _capture_audio(connection, device_name, sample_rate, frames, game_pid):
    with connection:
        try:
            if game_pid is None:
                _, microphone = open_loopback(device_name)
            else:
                from windows_process_audio import ProcessLoopbackSource
            connection.send((True, None))
            with ExitStack() as stream:
                recorder = None
                while True:
                    command = connection.recv()
                    result = None
                    if command == "open":
                        source = (
                            microphone.recorder(samplerate=sample_rate, blocksize=frames)
                            if game_pid is None else ProcessLoopbackSource(game_pid)
                        )
                        recorder = stream.enter_context(source)
                    elif command == "read":
                        samples = recorder.record(numframes=frames)
                        result = samples if samples.ndim == 1 else samples.mean(axis=1, dtype=np.float32)
                    elif command == "discard":
                        recorder.discard_pending()
                    elif command == "close":
                        stream.close()
                        recorder = None
                    connection.send((True, result))
        except (BrokenPipeError, EOFError):
            pass
        except Exception as error:
            try:
                connection.send((False, str(error)[:512]))
            except (BrokenPipeError, EOFError, OSError):
                pass


class AudioCapture:
    def __init__(self, device_name, sample_rate, frames, stopping, game_pid=None):
        self.device_name = device_name
        self.sample_rate = sample_rate
        self.frames = frames
        self.stopping = stopping
        self.game_pid = game_pid

    def __enter__(self):
        # Spawn also avoids forking the GUI or the keyboard listener on Linux.
        context = multiprocessing.get_context("spawn")
        self.connection, child = context.Pipe()
        self.process = context.Process(
            target=_capture_audio,
            args=(child, self.device_name, self.sample_rate, self.frames, self.game_pid),
            daemon=True,
        )
        try:
            self.process.start()
        except BaseException:
            self.connection.close()
            self.process.close()
            raise
        finally:
            child.close()
        return self

    def __exit__(self, *_):
        self.connection.close()
        self.process.join(0.1)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(0.5)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(0.5)
        if self.process.is_alive():
            raise RuntimeError("Could not stop the audio capture process")
        self.process.close()

    def _receive(self, timeout, action):
        deadline = time.monotonic() + timeout
        while not self.stopping():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"Audio did not respond while {action}")
            try:
                if not self.connection.poll(min(0.05, remaining)):
                    continue
                ok, value = self.connection.recv()
            except (EOFError, OSError) as error:
                raise RuntimeError(f"Audio process exited while {action}") from error
            if self.stopping():
                break
            if not ok:
                raise RuntimeError(f"Audio error while {action}: {value}")
            return value
        raise CaptureStopped

    def _request(self, command, timeout, action):
        if self.stopping():
            raise CaptureStopped
        try:
            self.connection.send(command)
        except (EOFError, OSError) as error:
            raise RuntimeError(f"Audio process exited while {action}") from error
        return self._receive(timeout, action)

    def wait_ready(self):
        self._receive(10, "selecting the output device")

    def open(self):
        self._request("open", 7, "opening the recorder")

    def read_samples(self):
        return self._request("read", 2, "reading the recorder")

    def discard_pending(self):
        self._request("discard", 2, "clearing previous cast audio")

    def close(self):
        self._request("close", 5, "closing the recorder")
