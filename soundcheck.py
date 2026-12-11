"""
wow-fishing-auto: a tiny splash listener for the Forever Fishing addon.

Forever Fishing turns fishing into one key, handles lures, isolates the splash
sound and loots. This script only:

    1. presses F                          (addon casts)
    2. listens to the game audio for the splash
    3. waits a random 0.1-0.8 s, presses F (addon reels in and loots)
    4. no splash before the cast runs out? -> recast
    5. takes a random break now and then, stops after a set time (optional)

Run `python soundcheck.py` for the settings window.
    --cli        run without the window, using the saved settings
    --calibrate  just print live audio levels

Hotkeys (work while the game has focus): F8 start/pause, F9 retry, F10 stop.
"""

import json
import os
import random
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np
from audio_capture import AudioCapture, CaptureStopped, rms
from splash_matcher import SplashMatcher
from splash_references import gear_templates, original_splash_clips

SAMPLE_RATE = 48000
CHUNK_SEC = 0.05  # 50 ms audio blocks
BOBBER_TIMEOUT = 4.0
ADDON_RECOVERY_SECONDS = 8.0
MAX_UNCONFIRMED_CASTS = 3
SETTINGS_FILE = Path(__file__).with_name("settings.json")
SPLASH_CACHE = Path(__file__).with_name(".splash-clips")
DEFAULT_GAME_WINDOW = "World of Warcraft"

DEFAULTS = {
    "key": "f",
    "device": "",
    "splash_wav": "",
    "bobber_marker": "",
    "match_threshold": 0.66,
    "check_bobber": True,
    "game_window": DEFAULT_GAME_WINDOW,  # only press keys while this is the active window
    # timing (seconds)
    "reaction_min": 0.1, "reaction_max": 0.8,   # splash -> press F
    "recast_min": 0.2, "recast_max": 0.6,       # pause before the next cast
    "loot_min": 0.4, "loot_max": 1.2,           # wait after reeling in
    "timeout": 30.0,                            # no splash by then = no fish
    "settle": 2.0,                              # ignore audio after casting
    # detection
    "ratio": 4.0,                               # splash vs background loudness
    "min_level": 0.02,                          # ignore anything quieter
    # session (minutes)
    "max_minutes": 0,                           # 0 = no limit
    "breaks": True,
    "break_every_min": 20, "break_every_max": 40,
    "break_len_min": 1, "break_len_max": 5,
}


def load_settings():
    cfg = dict(DEFAULTS)
    # Import the previous launch option until a marker preference is saved.
    cfg["bobber_marker"] = os.environ.get("WOWFISH_BOBBER_MARKER", "")
    if SETTINGS_FILE.exists():
        try:
            cfg.update({k: v for k, v in json.loads(SETTINGS_FILE.read_text()).items()
                        if k in DEFAULTS})
        except (ValueError, OSError):
            pass
    # Older settings allowed an empty title to turn off the Windows guard.
    title = cfg["game_window"]
    cfg["game_window"] = title.strip() if isinstance(title, str) and title.strip() else DEFAULT_GAME_WINDOW
    for path_setting in ("splash_wav", "bobber_marker"):
        if not isinstance(cfg[path_setting], str):
            cfg[path_setting] = ""
    return cfg


def save_settings(cfg):
    try:
        SETTINGS_FILE.write_text(json.dumps(cfg, indent=2))
    except OSError:
        return False
    return True


def between(lo, hi):
    """Random value between two slider values, whichever order they're in."""
    return random.uniform(min(lo, hi), max(lo, hi))


def fmt_time(seconds):
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# --------------------------------------------------------------------------- #
# Keyboard
# --------------------------------------------------------------------------- #
def parse_key(name):
    """'f' -> 'f', 'space' -> Key.space, 'f5' -> Key.f5."""
    name = name.strip().lower()
    if len(name) == 1:
        return name
    if name in {"f8", "f9", "f10"}:
        raise ValueError(f"{name.upper()} is reserved for session controls")
    from pynput import keyboard

    try:
        return getattr(keyboard.Key, name)
    except AttributeError:
        raise ValueError(f"Unknown key: {name!r}")


def focused_game_window(cfg):
    """Return (window handle, PID) if the foreground title matches."""
    import ctypes
    from ctypes import wintypes

    target = cfg.get("game_window")
    if not isinstance(target, str) or not target.strip():
        return None
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    if not length:
        return None
    title = ctypes.create_unicode_buffer(length + 1)
    if not user32.GetWindowTextW(hwnd, title, len(title)):
        return None
    if title.value.strip().casefold() != target.strip().casefold():
        return None
    pid = wintypes.DWORD()
    if user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value:
        return hwnd, pid.value
    return None


def focused_game_pid(cfg):
    window = focused_game_window(cfg)
    return window[1] if window else None


def verify_wow_process(pid):
    """Open the process for metadata only and reject non-WoW executables."""
    import ctypes
    import re
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    )
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    process = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        raise RuntimeError("Could not verify the WoW process. Open the game and retry.")
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        if not kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
            raise RuntimeError("Could not read the WoW executable name.")
    finally:
        kernel32.CloseHandle(process)
    if not re.fullmatch(r"wow(?:classic)?[tb]?(?:-64)?\.exe", Path(path.value).name, re.I):
        raise RuntimeError("The focused window does not belong to a WoW executable.")


def game_focused(cfg, expected_pid=None):
    if sys.platform != "win32":
        return True
    pid = focused_game_pid(cfg)
    if pid and expected_pid is not None and pid != expected_pid:
        raise RuntimeError("The WoW process changed. Stop and start a new session.")
    return pid is not None


def session_rate():
    if sys.platform == "win32":
        from windows_process_audio import CAPTURE_RATE

        return CAPTURE_RATE
    return SAMPLE_RATE

def windows_matcher(cfg, rate, check_cancel=lambda: None):
    if cfg["splash_wav"]:
        return SplashMatcher(cfg["splash_wav"], rate)
    paths = original_splash_clips(SPLASH_CACHE, check_cancel)
    return SplashMatcher(paths, rate, trim_reference=False)

# --------------------------------------------------------------------------- #
# Audio
# --------------------------------------------------------------------------- #
class SplashDetector:
    """
    Fires when loudness jumps well above the recent background level.

    A bite is a sharp splash on top of fairly steady ambient sound, so each
    block is compared against the median of the last ~1.5 s.
    """

    def __init__(self, ratio, min_level, history_sec=1.5, min_blocks=2):
        self.ratio = ratio
        self.min_level = min_level
        self.min_blocks = min_blocks  # loud for >= 100 ms, so short clicks/pings don't count
        self.streak = 0
        self.history = deque(maxlen=max(5, int(history_sec / CHUNK_SEC)))

    def feed(self, level):
        loud = False
        if len(self.history) >= self.history.maxlen // 2:
            baseline = float(np.median(self.history))
            loud = level > self.min_level and level > baseline * self.ratio
        if loud:
            self.streak += 1
        else:
            self.streak = 0
            self.history.append(level)
        return self.streak >= self.min_blocks


# --------------------------------------------------------------------------- #
# The bot
# --------------------------------------------------------------------------- #
class Fisher:
    """Runs the fishing loop in a background thread. Reads `cfg` live."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.thread = None
        self.paused = False
        self.stopping = False
        self.status = "Stopped"
        self.casts = self.bites = self.misses = 0
        self.level = 0.0
        self.best_match = None
        self.last_timeout_score = None
        self.last_bobber = None
        self.old_bobber = None
        self.elapsed = 0.0          # fishing time, not counting pauses
        self.next_break = None      # in `elapsed` seconds
        self.break_ends = None      # wall clock, while on a break
        self.input_lock = threading.Lock()
        self.started = threading.Event()
        self.game_pid = None
        self.listening = False
        self.retry_requested = False

    # -- control ------------------------------------------------------------
    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, delay=0.0):
        if self.running:
            return
        self.paused = self.stopping = False
        self.casts = self.bites = self.misses = 0
        self.last_timeout_score = None
        self.elapsed = 0.0
        self.next_break = None
        self.thread = threading.Thread(target=self._run, args=(delay,), daemon=True)
        self.thread.start()
        self.started.set()

    def toggle_pause(self):
        with self.input_lock:
            if self.running and not self.stopping:
                self.paused = not self.paused

    def stop(self):
        with self.input_lock:
            self.stopping = True

    def request_retry(self):
        with self.input_lock:
            if self.listening and not self.paused and not self.stopping:
                self.retry_requested = True

    def _press_if_active(self, controller, key):
        # Stop and Pause share this lock with key-down. Always release a key
        # already pressed, even if the session stops during the hold.
        with self.input_lock:
            if self.stopping or self.paused or not game_focused(self.cfg, self.game_pid):
                return False
            controller.press(key)
        try:
            time.sleep(random.uniform(0.04, 0.09))
        finally:
            controller.release(key)
        return True

    # -- timing helpers -----------------------------------------------------
    def _tick(self, seconds):
        """Sleep, counting time toward `elapsed` and honouring pause/stop.
        Returns False if we should abandon what we're doing."""
        end = time.time() + seconds
        while time.time() < end:
            if self.stopping or self.paused:
                return False
            time.sleep(0.05)
        self.elapsed += seconds
        return True

    def _wait_while_paused(self):
        while self.paused and not self.stopping:
            self.status = "Paused (F8 to resume)"
            time.sleep(0.1)

    def _wait_for_game(self):
        """Hold until the game is the active window. Returns False if stopped/paused."""
        while not game_focused(self.cfg, self.game_pid):
            if self.stopping or self.paused:
                return False
            self.status = f"Waiting: click into {self.cfg['game_window']} to continue"
            time.sleep(0.2)
        return not (self.stopping or self.paused)

    def _schedule_break(self):
        c = self.cfg
        self.next_break = self.elapsed + between(c["break_every_min"], c["break_every_max"]) * 60

    def _take_break(self):
        c = self.cfg
        length = between(c["break_len_min"], c["break_len_max"]) * 60
        self.break_ends = time.time() + length
        while time.time() < self.break_ends and not self.stopping:
            self.status = f"On a break, back in {fmt_time(self.break_ends - time.time())}"
            time.sleep(0.2)
        self.break_ends = None
        self._schedule_break()

    # -- main loop ----------------------------------------------------------
    def _run(self, delay):
        try:
            from pynput import keyboard

            key = parse_key(self.cfg["key"])
            rate = session_rate()
            frames = int(rate * CHUNK_SEC)
            matcher = threshold = bobber = None
            self.game_pid = None
            if sys.platform == "win32":
                from windows_process_audio import MINIMUM_BUILD

                if sys.getwindowsversion().build < MINIMUM_BUILD:
                    raise RuntimeError("WoW-only audio requires Windows build 20348 or newer.")
                threshold = float(self.cfg["match_threshold"])
                if not 0.5 <= threshold <= 0.99:
                    raise ValueError("Match threshold must be between 0.5 and 0.99.")
                self.status = "Loading splash references..."

                def check_cancel():
                    if self.stopping:
                        raise CaptureStopped

                matcher = windows_matcher(self.cfg, rate, check_cancel)
                if self.cfg["check_bobber"]:
                    marker_path = self.cfg["bobber_marker"]
                    if marker_path:
                        from marker_vision import MarkerMatcher

                        self.status = "Loading red bobber marker..."
                        bobber = MarkerMatcher(Path(marker_path).expanduser())
                    else:
                        from bobber_vision import BobberMatcher

                        self.status = "Loading bobber references..."
                        bobber = BobberMatcher(gear_templates(SPLASH_CACHE / "gear", check_cancel))

            end = time.monotonic() + delay
            while time.monotonic() < end and not self.stopping:
                self.status = f"Starting in {end - time.monotonic():.0f}s, click into WoW..."
                time.sleep(0.1)

            if matcher is not None:
                while not self.stopping:
                    self._wait_while_paused()
                    if not self._wait_for_game():
                        continue
                    self.game_pid = focused_game_pid(self.cfg)
                    if self.game_pid:
                        verify_wow_process(self.game_pid)
                        break
            if self.stopping:
                raise CaptureStopped

            controller = keyboard.Controller()
            self.status = "Starting WoW audio..." if self.game_pid else "Starting audio..."
            with AudioCapture(self.cfg["device"], rate, frames, lambda: self.stopping,
                              game_pid=self.game_pid) as audio:
                audio.wait_ready()
                self._loop(audio, controller, key, matcher, threshold, bobber)
            if self.status != "Time limit reached":
                self.status = "Stopped"
        except CaptureStopped:
            self.status = "Stopped"
        except Exception as e:
            self.status = f"Stopped, error: {e}"
        finally:
            self.level = 0.0

    def _loop(self, audio, controller, key, matcher, threshold, bobber=None):
        keep_capture_open = self.game_pid is not None
        recorder_open = False
        unconfirmed = 0
        self.last_bobber = self.old_bobber = None
        while not self.stopping:
            self._wait_while_paused()
            if self.stopping:
                break
            c = self.cfg

            if c["max_minutes"] and self.elapsed >= c["max_minutes"] * 60:
                self.status = "Time limit reached"
                self.stopping = True
                break
            if c["breaks"]:
                if self.next_break is None:
                    self._schedule_break()
                elif self.elapsed >= self.next_break:
                    self._take_break()
                    continue
            else:
                self.next_break = None

            if not self._wait_for_game():
                continue
            # Verify that capture works before the first cast. Keep the
            # process stream open so subsequent casts avoid WASAPI activation.
            if not recorder_open:
                self.status = "Opening audio recorder..."
                audio.open()
                recorder_open = True
            else:
                audio.discard_pending()
            if bobber is not None and self.old_bobber is not None:
                cleared = self._wait_for_old_bobber(bobber)
                if cleared is None:
                    continue
                if not cleared:
                    raise RuntimeError("The previous bobber is still visible. Check that looting finished.")
            before = self._bobber_frame() if bobber is not None else None
            if bobber is not None and before is None:
                continue  # Focus changed while taking the before-cast frame.
            if not self._press_if_active(controller, key):
                if not keep_capture_open:
                    audio.close()
                    recorder_open = False
                continue
            self.casts += 1
            t_cast = time.time()
            cast_started = time.monotonic()
            self.best_match = None
            if matcher is not None:
                matcher.reset()
                detector = matcher
            else:
                detector = SplashDetector(c["ratio"], c["min_level"])
            early_bite_at = None
            if bobber is not None:
                def read_during_check():
                    nonlocal early_bite_at
                    if self._read_cast_audio(audio, detector, threshold, t_cast):
                        early_bite_at = time.monotonic()

                confirmed = self._confirm_bobber(bobber, before, read_during_check)
                if not confirmed:
                    self.elapsed += time.time() - t_cast
                    self.level = 0.0
                    if confirmed is None:
                        continue  # Stop, pause or focus loss: no automatic retry decision.
                    unconfirmed += 1
                    if unconfirmed >= MAX_UNCONFIRMED_CASTS:
                        raise RuntimeError("No bobber marker after 3 attempts. Check the addon, lure, and marker visibility.")
                    # The addon may have used this key press to apply a lure
                    # instead of casting. Give that action time to finish.
                    # Keep a known icon size through the first recovery retry;
                    # an empty scene is not evidence that the UI scale changed.
                    if unconfirmed >= 2:
                        bobber.request_calibration()
                    self.status = "No bobber yet. Waiting for addon/lure before retry..."
                    recovery = max(0.0, ADDON_RECOVERY_SECONDS - (time.monotonic() - cast_started))
                    if not self._tick(recovery):
                        continue
                    self.status = "Retrying cast..."
                    self._tick(between(c["recast_min"], c["recast_max"]))
                    continue
                unconfirmed = 0
            # A first size scan can take several seconds. Keep a genuine
            # splash heard during it until confirmation, within this cast's
            # normal timeout, rather than silently dropping it after 0.8 s.
            recent_bite = early_bite_at is not None and time.time() - t_cast < c["timeout"]
            if recent_bite:
                caught, retry = True, False
            else:
                caught, retry = self._listen_for_bite(audio, detector, threshold, t_cast)
            if not keep_capture_open:
                audio.close()
                recorder_open = False
            self.elapsed += time.time() - t_cast
            self.level = 0.0
            if self.stopping or self.paused:
                continue
            if retry:
                self.status = "Retrying cast..."
                continue

            # 3. reel in, or 4. recast if nothing bit
            if caught:
                self.bites += 1
                self.status = "Splash! Reeling in"
                reaction = between(c["reaction_min"], c["reaction_max"])
                if recent_bite:
                    reaction = max(0.0, reaction - (time.monotonic() - early_bite_at))
                if not self._tick(reaction):
                    continue
                if not self._press_if_active(controller, key):
                    continue
                self.old_bobber = self.last_bobber
                self.status = "Waiting for loot..."
                if not self._tick(between(c["loot_min"], c["loot_max"])):
                    continue
                self.status = "Preparing next cast..."
            else:
                self.last_timeout_score = self.best_match
                self.misses += 1
                self.status = "No splash detected. Recasting..."

            self._tick(between(c["recast_min"], c["recast_max"]))


    def _bobber_frame(self):
        from windows_bobber_capture import capture_client

        window = focused_game_window(self.cfg)
        if window is None:
            return None
        hwnd, pid = window
        if pid != self.game_pid:
            raise RuntimeError("The WoW process changed. Stop and start a new session.")
        frame = capture_client(hwnd)
        if frame is not None and np.ptp(frame[::8, ::8]) < 8:
            raise RuntimeError("The WoW window appears blank. Try windowed or borderless mode.")
        return frame

    def _wait_for_old_bobber(self, matcher):
        """Wait for two absent frames at the last confirmed bobber position."""
        deadline = time.monotonic() + BOBBER_TIMEOUT
        missing = 0
        while not (self.paused or self.stopping):
            if time.monotonic() >= deadline:
                return False
            self.status = "Waiting for previous bobber to disappear..."
            frame = self._bobber_frame()
            if frame is None:
                return None
            if matcher.track(frame, self.old_bobber) is None:
                missing += 1
                if missing >= 2:
                    self.old_bobber = None
                    return True
            else:
                missing = 0
            time.sleep(0.15)
        return None

    def _confirm_bobber(self, matcher, before, read_audio=None):
        from bobber_vision import CalibrationExpired, SearchInterrupted

        matcher.begin_cast(before)
        deadline = time.monotonic() + BOBBER_TIMEOUT
        # The first upstream scale sweep is separate from the normal retry
        # window. Reuse its size and threshold on later casts.
        measure_after = time.monotonic() + (1.5 if matcher.needs_calibration else 0.0)
        scan_allowance = 20.0
        recent = []
        audio_errors = []

        def scan_progress(done, best):
            now = time.monotonic()
            if self.paused or self.stopping or not game_focused(self.cfg, self.game_pid):
                raise SearchInterrupted
            if audio_errors:
                raise audio_errors[0]
            if now - scan_start >= scan_allowance:
                raise CalibrationExpired
            self.status = f"Measuring bobber size ({done:.0%})..."

        while not (self.paused or self.stopping):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self.status = f"Checking for bobber ({remaining:.0f}s)..."
            if time.monotonic() < measure_after:
                if read_audio is None:
                    time.sleep(0.05)
                else:
                    read_audio()
                continue
            frame = self._bobber_frame()
            if frame is None:
                lost_focus = time.monotonic()
                if not self._wait_for_game():
                    return None
                deadline += time.monotonic() - lost_focus
                recent.clear()
                continue
            if frame.shape != before.shape:
                raise RuntimeError("The WoW window changed size during the bobber check. Start again.")
            measuring = matcher.needs_calibration
            scan_start = time.monotonic()
            audio_stop = threading.Event()
            audio_thread = None

            def pump_audio():
                try:
                    while not (audio_stop.is_set() or self.paused or self.stopping):
                        read_audio()
                        # Real audio blocks; also avoid spinning if a backend
                        # returns immediately while its buffers are empty.
                        audio_stop.wait(0.001)
                except Exception as error:
                    audio_errors.append(error)

            try:
                if measuring and read_audio is not None:
                    # A size sweep can hold this thread for seconds. Consume
                    # audio continuously, with exactly one reader at a time.
                    audio_thread = threading.Thread(target=pump_audio, daemon=True)
                    audio_thread.start()
                try:
                    found = matcher.find(frame, progress=scan_progress)
                finally:
                    audio_stop.set()
                    if audio_thread is not None:
                        audio_thread.join(timeout=1.0)
                        if audio_thread.is_alive():
                            raise RuntimeError("Audio did not finish during the bobber check. Stop and start again.")
                if audio_errors:
                    raise audio_errors[0]
            except SearchInterrupted:
                return None
            except CalibrationExpired:
                # An addon action can leave no icon to measure. Recover like
                # any other unconfirmed cast; keep the outer retry limit.
                return False
            if measuring:
                # A valid sweep must still get a second, fresh confirmation.
                spent = time.monotonic() - scan_start
                deadline += spent
                scan_allowance -= spent
                if scan_allowance <= 0:
                    return False
            if self.paused or self.stopping:
                return None
            if found is not None:
                if any(hit is not None and abs(found.x - hit.x) + abs(found.y - hit.y) <= found.size
                       for hit in recent):
                    self.last_bobber = found
                    return True
            recent.append(found)
            recent = recent[-2:]
            if read_audio is None:
                time.sleep(0.15)
            else:
                next_frame = time.monotonic() + 0.15
                while time.monotonic() < next_frame and not (self.paused or self.stopping):
                    read_audio()
        return None

    def _read_cast_audio(self, audio, detector, threshold, t_cast):
        samples = audio.read_samples()
        if self.stopping or self.paused or self.retry_requested:
            return False
        self.level = rms(samples)
        if time.time() - t_cast < self.cfg["settle"]:
            return False  # Ignore the cast and the initial plop.
        if threshold is None:
            return detector.feed(self.level)
        score = detector.feed(samples)
        if score is not None and (self.best_match is None or score > self.best_match):
            self.best_match = score
        return score is not None and score >= threshold

    def _listen_for_bite(self, audio, detector, threshold, t_cast):
        c = self.cfg
        caught = False
        self.status = "Cast sent..."
        with self.input_lock:
            self.listening = True
            self.retry_requested = False
        try:
            while time.time() - t_cast < c["timeout"]:
                if self.stopping or self.paused or self.retry_requested:
                    break
                caught = self._read_cast_audio(audio, detector, threshold, t_cast)
                remaining = max(0, c["timeout"] - (time.time() - t_cast))
                self.status = f"Waiting for a bite ({remaining:.0f}s) · F9 retry"
                if caught:
                    break
        finally:
            with self.input_lock:
                retry = self.retry_requested
                self.retry_requested = False
                self.listening = False
        return caught, retry


# --------------------------------------------------------------------------- #
# Window
# --------------------------------------------------------------------------- #
def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from pynput import keyboard

    cfg = load_settings()
    bot = Fisher(cfg)

    from ui_theme import (ACCENT, BG, BORDER, CARD, ERROR, MUTED, WARN,
                          FantasyPanel, apply_theme)

    root = tk.Tk()
    root.title("Settings")
    root.resizable(False, False)
    body_font = apply_theme(root)
    char = body_font.measure("0")
    panel = FantasyPanel(root, body_font)
    panel.pack(fill="both", expand=True)

    settings = ttk.Frame(panel.content, padding=(10, 0, 10, 8))
    settings.columnconfigure(0, weight=1)
    ttk.Label(settings, text="Audio settings", style="Title.TLabel").grid(row=0, sticky="w", pady=(0, 9))

    settings_grid = ttk.Frame(settings)
    settings_grid.grid(row=1, sticky="ew")
    settings_grid.columnconfigure((0, 1), weight=1)
    left = ttk.Frame(settings_grid)
    right = ttk.Frame(settings_grid)
    left.grid(row=0, column=0, sticky="new", padx=(0, 4))
    right.grid(row=0, column=1, sticky="new", padx=(4, 0))

    def card(parent, title):
        outline = tk.Frame(parent, bg=BORDER, padx=1, pady=1)
        outline.pack(fill="x")
        frame = ttk.Frame(outline, style="Card.TFrame", padding=(10, 7))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=title, style="Section.TLabel").grid(
            row=0, column=0, columnspan=5, sticky="w", pady=(0, 4))
        frame.columnconfigure(0, weight=1)
        return frame

    fields = {}

    def text_entry(parent, value, width):
        var = tk.StringVar(value=value)
        return var, ttk.Entry(parent, textvariable=var, width=width)

    def number_entry(parent, key, label):
        value = cfg[key]
        var, entry = text_entry(parent, f"{value:g}" if isinstance(value, (int, float)) else value, 5)
        entry.configure(justify="center")
        fields[key] = (var, entry, label)
        return entry

    def row(parent, index, label, key, unit="", key2=None):
        ttk.Label(parent, text=label, style="Card.TLabel").grid(row=index, column=0, sticky="w", pady=1)
        number_entry(parent, key, label).grid(row=index, column=1, sticky="w", padx=(7, 0), pady=1)
        end = 2
        if key2:
            ttk.Label(parent, text="to", style="CardHint.TLabel").grid(row=index, column=2, padx=4)
            number_entry(parent, key2, label).grid(row=index, column=3, pady=1)
            end = 4
        if unit:
            ttk.Label(parent, text=unit, style="CardHint.TLabel").grid(row=index, column=end, sticky="w", padx=(5, 0))

    session = card(left, "Session")
    ttk.Label(session, text="Fishing key", style="Card.TLabel").grid(row=1, column=0, sticky="w")
    key_var, key_entry = text_entry(session, cfg["key"], 5)
    key_entry.grid(row=1, column=1, sticky="w", padx=(7, 0), pady=1)

    ttk.Label(session, text="Stop after", style="Card.TLabel").grid(row=2, column=0, sticky="w")
    stop_after = ttk.Frame(session, style="Card.TFrame")
    stop_after.grid(row=2, column=1, sticky="w", padx=(7, 0), pady=1)
    number_entry(stop_after, "max_minutes", "Stop after").pack(side="left")
    ttk.Label(stop_after, text="min · 0 = no limit", style="CardHint.TLabel").pack(side="left", padx=(5, 0))

    ttk.Label(session, text="WoW window title", style="Card.TLabel").grid(row=3, column=0, sticky="w")
    win_var, win_entry = text_entry(session, cfg["game_window"], 17)
    win_entry.grid(row=3, column=1, sticky="ew", padx=(7, 0), pady=1)

    breaks = card(left, "Breaks")
    breaks.master.pack_configure(pady=(7, 0))
    brk_var = tk.BooleanVar(value=cfg["breaks"])
    ttk.Checkbutton(breaks, text="Take breaks", variable=brk_var, style="Card.TCheckbutton").grid(
        row=1, column=0, columnspan=5, sticky="w", pady=(0, 2))
    row(breaks, 2, "Break every", "break_every_min", "min", "break_every_max")
    row(breaks, 3, "Break length", "break_len_min", "min", "break_len_max")

    timing = card(right, "Timing")
    row(timing, 1, "Reaction delay", "reaction_min", "s", "reaction_max")
    row(timing, 2, "After a bite", "loot_min", "s", "loot_max")
    row(timing, 3, "Before recasting", "recast_min", "s", "recast_max")
    row(timing, 4, "No-bite timeout", "timeout", "s")

    detection = card(right, "Detection")
    detection.master.pack_configure(pady=(7, 0))
    splash_path = cfg["splash_wav"]
    check_bobber = tk.BooleanVar(value=cfg["check_bobber"])
    marker_name = tk.StringVar()
    if sys.platform == "win32":
        clip_name = tk.StringVar()

        def show_clip():
            clip_name.set(Path(splash_path).name if splash_path else "Original clips · downloaded on first use")
            original_button.state(["!disabled"] if splash_path else ["disabled"])

        def choose_wav():
            nonlocal splash_path
            path = filedialog.askopenfilename(parent=root, title="Choose a splash recording",
                                              filetypes=[("WAV audio", "*.wav")])
            if path:
                splash_path = path
                show_clip()

        def use_original():
            nonlocal splash_path
            splash_path = ""
            show_clip()

        row(detection, 1, "Match threshold", "match_threshold")
        ttk.Label(detection, textvariable=clip_name, style="CardHint.TLabel", wraplength=31 * char).grid(
            row=2, column=0, columnspan=5, sticky="w", pady=(4, 0))
        clip_actions = ttk.Frame(detection, style="Card.TFrame")
        clip_actions.grid(row=3, column=0, columnspan=5, sticky="w", pady=(4, 0))
        original_button = ttk.Button(clip_actions, text="Use originals", style="Secondary.TButton",
                                     command=use_original)
        original_button.pack(side="left")
        ttk.Button(clip_actions, text="Choose WAV…", style="Secondary.TButton",
                   command=choose_wav).pack(side="left", padx=(5, 0))
        show_clip()
        ttk.Checkbutton(detection, text="Confirm bobber before waiting", variable=check_bobber,
                        style="Card.TCheckbutton").grid(row=4, column=0, columnspan=5, sticky="w", pady=(5, 0))

        def show_marker():
            path = cfg["bobber_marker"]
            marker_name.set(f"Marker: {Path(path).name}" if path else "Marker: Gold gear")
            gear_button.state(["!disabled"] if path else ["disabled"])

        def set_marker(path):
            updated = dict(cfg, bobber_marker=path)
            if not save_settings(updated):
                messagebox.showerror("Bobber marker", "Could not save settings.json.", parent=root)
                return
            cfg["bobber_marker"] = path
            show_marker()

        def choose_marker():
            path = filedialog.askopenfilename(parent=root, title="Choose a red bobber marker close-up",
                                              filetypes=[("PNG image", "*.png")])
            if not path:
                return
            from marker_vision import MarkerMatcher

            try:
                MarkerMatcher(path)
            except (ImportError, ValueError) as error:
                messagebox.showerror("Bobber marker", str(error), parent=root)
                return
            set_marker(path)

        ttk.Label(detection, textvariable=marker_name, style="CardHint.TLabel", wraplength=31 * char).grid(
            row=5, column=0, columnspan=5, sticky="w", pady=(4, 0))
        marker_actions = ttk.Frame(detection, style="Card.TFrame")
        marker_actions.grid(row=6, column=0, columnspan=5, sticky="w", pady=(4, 0))
        gear_button = ttk.Button(marker_actions, text="Use gold gear", style="Secondary.TButton",
                                 command=lambda: set_marker(""))
        gear_button.pack(side="left")
        ttk.Button(marker_actions, text="Choose marker…", style="Secondary.TButton",
                   command=choose_marker).pack(side="left", padx=(5, 0))
        show_marker()
    else:
        row(detection, 1, "Sensitivity", "ratio", "×")
        row(detection, 2, "Ignore sounds below", "min_level")
        ttk.Label(detection, text="Lower = more sensitive", style="CardHint.TLabel").grid(
            row=3, column=0, columnspan=5, sticky="w", pady=(2, 0))

    error_var = tk.StringVar()
    error_label = ttk.Label(settings, textvariable=error_var, style="Error.TLabel", wraplength=56 * char)
    start_btn = ttk.Button(settings, text="Start fishing", style="Primary.TButton")
    start_btn.grid(row=3, sticky="e", pady=(8, 0))

    limits = {
        "max_minutes": (0, 1440), "break_every_min": (1, 600), "break_every_max": (1, 600),
        "break_len_min": (0, 120), "break_len_max": (0, 120),
        "reaction_min": (0, 5), "reaction_max": (0, 5), "loot_min": (0, 10), "loot_max": (0, 10),
        "recast_min": (0, 30), "recast_max": (0, 30), "timeout": (5, 60),
        "ratio": (1.2, 20), "min_level": (0, 1), "match_threshold": (0.5, 0.99),
    }
    pairs = (("break_every_min", "break_every_max"), ("break_len_min", "break_len_max"),
             ("reaction_min", "reaction_max"), ("loot_min", "loot_max"),
             ("recast_min", "recast_max"))

    def read_settings():
        problems, values = [], {}

        def invalid(entry, message):
            entry.configure(style="Bad.TEntry")
            problems.append((entry, message))

        key, title = key_var.get().strip(), win_var.get().strip()
        key_entry.configure(style="TEntry")
        win_entry.configure(style="TEntry")
        try:
            parse_key(key)
        except ValueError as error:
            invalid(key_entry, str(error))
        if sys.platform == "win32" and not title:
            invalid(win_entry, "Enter the WoW window title.")

        for name, (var, entry, label) in fields.items():
            entry.configure(style="TEntry")
            try:
                value = float(var.get().replace(",", "."))
            except ValueError:
                invalid(entry, f"{label} needs a number.")
                continue
            lo, hi = limits[name]
            if lo <= value <= hi:
                values[name] = value
            else:
                invalid(entry, f"{label} must be between {lo:g} and {hi:g}.")

        for first, last in pairs:
            if first in values and last in values and values[first] > values[last]:
                _, entry, label = fields[first]
                invalid(entry, f"{label}: the first value must be smaller or equal.")
                fields[last][1].configure(style="Bad.TEntry")

        if problems:
            entry, message = problems[0]
            error_var.set(message)
            error_label.grid(row=2, sticky="w", pady=(7, 0))
            entry.focus_set()
            return False
        error_label.grid_remove()
        cfg.update(values, key=key, breaks=brk_var.get(), game_window=title or DEFAULT_GAME_WINDOW,
                   splash_wav=splash_path, check_bobber=check_bobber.get())
        if not save_settings(cfg):
            error_var.set("Could not save settings.json.")
            error_label.grid(row=2, sticky="w", pady=(7, 0))
            return False
        return True

    run = ttk.Frame(panel.content, padding=(4, 0, 4, 5))
    run.columnconfigure(0, weight=1)
    banner = ttk.Frame(run)
    banner.grid(row=0, sticky="ew")
    dot = tk.Label(banner, text="●", bg=BG, fg=MUTED, font=("Segoe UI", 9))
    dot.pack(side="left", anchor="n", padx=(0, 5), pady=(2, 0))
    status_var = tk.StringVar(value="Starting audio…")
    ttk.Label(banner, textvariable=status_var, style="Status.TLabel", wraplength=34 * char).pack(
        side="left", fill="x", expand=True)

    stats_outline = tk.Frame(run, bg=BORDER, padx=1, pady=1)
    stats_outline.grid(row=1, sticky="ew", pady=(8, 0))
    stats = ttk.Frame(stats_outline, style="Card.TFrame", padding=(7, 6))
    stats.pack(fill="both", expand=True)
    stat_vars = {}
    for i, name in enumerate(("Attempts", "Bites", "Timeouts", "Time")):
        stats.columnconfigure(i, weight=1, uniform="stat")
        stat_vars[name] = tk.StringVar(value="0")
        ttk.Label(stats, textvariable=stat_vars[name], style="Stat.TLabel").grid(row=0, column=i, padx=5)
        ttk.Label(stats, text=name, style="CardHint.TLabel").grid(row=1, column=i, padx=5)

    audio_bar = ttk.Frame(run)
    audio_bar.grid(row=2, sticky="ew", pady=(5, 0))
    ttk.Label(audio_bar, text="Audio", style="Hint.TLabel").pack(side="left", padx=(0, 6))
    meter = ttk.Progressbar(audio_bar, length=8 * char, maximum=0.2, style="Audio.Horizontal.TProgressbar")
    meter.pack(side="left", fill="x", expand=True)

    info_var = tk.StringVar()
    info_label = ttk.Label(run, textvariable=info_var, style="Hint.TLabel", wraplength=34 * char)

    actions = ttk.Frame(run)
    actions.grid(row=4, sticky="ew", pady=(7, 0))
    actions.columnconfigure((0, 1, 2), weight=1, uniform="action")
    pause_btn = ttk.Button(actions, text="Pause (F8)", width=11, style="Primary.TButton")
    stop_btn = ttk.Button(actions, text="Stop (F10)", style="Secondary.TButton", command=bot.stop)
    back_btn = ttk.Button(actions, text="Settings", style="Secondary.TButton")
    pause_btn.grid(row=0, column=0, sticky="ew")
    stop_btn.grid(row=0, column=1, sticky="ew", padx=4)
    back_btn.grid(row=0, column=2, sticky="ew")

    closing = False

    def show(frame):
        settings.pack_forget()
        run.pack_forget()
        frame.pack(fill="both", expand=True)

    def start():
        if not bot.running and read_settings():
            show(run)
            root.attributes("-topmost", True)
            bot.start(delay=3.0)
            sync_controls()

    def back_to_settings():
        bot.stop()
        root.attributes("-topmost", False)
        show(settings)
        key_entry.focus_set()
        sync_controls()

    def pause_or_restart(delay):
        if bot.running:
            bot.toggle_pause()
        else:
            bot.start(delay=delay)
        sync_controls()

    def f8():
        if closing:
            return
        if run.winfo_ismapped():
            pause_or_restart(delay=0.0)
        else:
            start()

    start_btn.configure(command=start)
    pause_btn.configure(command=lambda: pause_or_restart(delay=3.0))
    back_btn.configure(command=back_to_settings)

    def sync_controls():
        running = bot.running
        stopping = running and bot.stopping
        start_btn.state(["disabled"] if running else ["!disabled"])
        if not run.winfo_ismapped():
            return

        status = "Stopping…" if stopping else bot.status
        status_var.set(status)
        if not running:
            pause_btn.configure(text="Start (F8)")
            dot.configure(fg=ERROR if status.startswith("Stopped, error:") else MUTED)
        elif stopping or bot.paused or bot.break_ends:
            pause_btn.configure(text="Resume (F8)" if bot.paused and not stopping else "Pause (F8)")
            dot.configure(fg=WARN)
        else:
            pause_btn.configure(text="Pause (F8)")
            dot.configure(fg=ACCENT)
        pause_btn.state(["disabled"] if stopping else ["!disabled"])
        stop_btn.state(["!disabled"] if running and not stopping else ["disabled"])

        stat_vars["Attempts"].set(bot.casts)
        stat_vars["Bites"].set(bot.bites)
        stat_vars["Timeouts"].set(bot.misses)
        stat_vars["Time"].set(fmt_time(bot.elapsed))
        info = []
        if bot.best_match is not None:
            info.append(f"Best splash match {bot.best_match:.2f} / {float(cfg['match_threshold']):.2f}")
        if sys.platform == "win32" and bot.misses:
            score = bot.last_timeout_score
            result = f"{score:.2f} / {float(cfg['match_threshold']):.2f}" if score is not None else "no usable match"
            info.append(f"Last timeout: {result}")
        if cfg["max_minutes"]:
            info.append(f"Stops at {fmt_time(cfg['max_minutes'] * 60)}")
        if cfg["breaks"] and bot.next_break is not None and bot.break_ends is None:
            info.append(f"Next break in {fmt_time(bot.next_break - bot.elapsed)}")
        if info:
            info_var.set("  ·  ".join(info))
            info_label.grid(row=3, sticky="w", pady=(3, 0))
        else:
            info_label.grid_remove()
        meter["value"] = min(bot.level, 0.2)

    def refresh():
        nonlocal refresh_timer
        sync_controls()
        refresh_timer = root.after(200, refresh)

    refresh_timer = None

    def on_hotkey(k):
        if k == keyboard.Key.f8:
            root.after(0, f8)
        elif k == keyboard.Key.f10:
            bot.stop()

    def on_key_release(k):
        if k == keyboard.Key.f9:
            bot.request_retry()

    listener = keyboard.Listener(on_press=on_hotkey, on_release=on_key_release, daemon=True)
    listener.start()

    def finish_close():
        if bot.running:
            root.after(50, finish_close)
        else:
            root.destroy()

    def on_close():
        nonlocal closing
        closing = True
        if refresh_timer is not None:
            root.after_cancel(refresh_timer)
        listener.stop()
        bot.stop()
        root.withdraw()
        finish_close()

    root.protocol("WM_DELETE_WINDOW", on_close)
    show(settings)
    refresh()
    root.mainloop()

# --------------------------------------------------------------------------- #
# No-window modes
# --------------------------------------------------------------------------- #
def run_cli():
    from pynput import keyboard

    cfg = load_settings()
    bot = Fisher(cfg)

    def on_hotkey(k):
        if k == keyboard.Key.f8:
            bot.toggle_pause() if bot.running else bot.start()
        elif k == keyboard.Key.f10:
            bot.stop()

    def on_key_release(k):
        if k == keyboard.Key.f9:
            bot.request_retry()

    keyboard.Listener(on_press=on_hotkey, on_release=on_key_release, daemon=True).start()
    print(f"Using {SETTINGS_FILE.name if SETTINGS_FILE.exists() else 'default settings'}.")
    print("Click into WoW, then press F8 to start. F8 pauses, F9 retries, F10 stops.")
    try:
        while not bot.started.wait(0.1):
            pass
        while bot.running:
            print(f"\r{bot.status:<45} attempts {bot.casts}  bites {bot.bites}  "
                  f"timeouts {bot.misses}  {fmt_time(bot.elapsed)}   ", end="", flush=True)
            time.sleep(0.25)
    except KeyboardInterrupt:
        bot.stop()
        if bot.thread is not None:
            bot.thread.join(2)
    print(f"\n{bot.status}. {bot.casts} casts, {bot.bites} bites.")


def calibrate():
    """Show live audio levels and, on Windows, similarity to the saved WAV."""
    cfg = load_settings()
    try:
        rate = session_rate()
        pid = None
        matcher = None
        if sys.platform == "win32":
            from windows_process_audio import MINIMUM_BUILD

            if sys.getwindowsversion().build < MINIMUM_BUILD:
                raise RuntimeError("WoW-only audio requires Windows build 20348 or newer.")
            print("Loading splash references...", flush=True)
            matcher = windows_matcher(cfg, rate)
            print(f"Click into {cfg['game_window']} to select its audio. Ctrl+C to stop.", flush=True)
            while not pid:
                pid = focused_game_pid(cfg)
                if not pid:
                    time.sleep(0.1)
            verify_wow_process(pid)
        else:
            detector = SplashDetector(cfg["ratio"], cfg["min_level"])

        frames = int(rate * CHUNK_SEC)
        with AudioCapture(cfg["device"], rate, frames, lambda: False, game_pid=pid) as audio:
            audio.wait_ready()
            audio.open()
            source = "WoW only" if pid else "speaker output"
            print(f"Listening to {source}. Cast manually. Ctrl+C to stop.", flush=True)
            while True:
                samples = audio.read_samples()
                level = rms(samples)
                if matcher is not None:
                    score = matcher.feed(samples)
                    if score is not None:
                        tag = " <match>" if score >= float(cfg["match_threshold"]) else ""
                        print(f"{level:.4f}  Match {score:.2f}{tag}", flush=True)
                else:
                    tag = " <splash>" if not pid and detector.feed(level) else ""
                    print(f"{level:.4f}{tag}", flush=True)
    except KeyboardInterrupt:
        pass
    except (RuntimeError, ValueError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    if "--calibrate" in sys.argv:
        calibrate()
    elif "--cli" in sys.argv:
        run_cli()
    else:
        run_gui()
