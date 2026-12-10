"""
wow-fishing-auto: a tiny splash listener for the Forever Fishing addon.

Forever Fishing turns fishing into one key, handles lures, isolates the splash
sound and loots. This script only:

    1. presses F                          (addon casts)
    2. listens to the game audio for the splash
    3. waits a random 0.1-0.8 s, presses F (addon reels in and loots)
    4. no splash before the cast runs out? -> recast
    5. takes a random break now and then, stops after a set time (optional)

Run `python fish.py` for the settings window.
    --cli        run without the window, using the saved settings
    --calibrate  just print live audio levels

Hotkeys (work while the game has focus): F8 start/pause, F10 stop.
"""

import json
import random
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np
import soundcard as sc
from pynput import keyboard

SAMPLE_RATE = 48000
CHUNK_SEC = 0.05  # 50 ms audio blocks
SETTINGS_FILE = Path(__file__).with_name("settings.json")

DEFAULTS = {
    "key": "f",
    "device": "",
    # timing (seconds)
    "reaction_min": 0.1, "reaction_max": 0.8,   # splash -> press F
    "recast_min": 0.2, "recast_max": 0.6,       # pause before the next cast
    "loot_min": 1.2, "loot_max": 2.0,           # wait after reeling in
    "timeout": 22.0,                            # no splash by then = no fish
    "settle": 2.0,                              # ignore audio after casting
    # detection
    "ratio": 4.0,                               # splash vs background loudness
    "min_level": 0.02,                          # ignore anything quieter
    # session (minutes)
    "max_minutes": 0,                           # 0 = no limit
    "breaks": False,
    "break_every_min": 20, "break_every_max": 40,
    "break_len_min": 1, "break_len_max": 5,
}


def load_settings():
    cfg = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            cfg.update({k: v for k, v in json.loads(SETTINGS_FILE.read_text()).items()
                        if k in DEFAULTS})
        except (ValueError, OSError):
            pass
    return cfg


def save_settings(cfg):
    try:
        SETTINGS_FILE.write_text(json.dumps(cfg, indent=2))
    except OSError:
        pass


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
kb = keyboard.Controller()


def parse_key(name):
    """'f' -> 'f', 'space' -> Key.space, 'f5' -> Key.f5."""
    name = name.strip().lower()
    if len(name) == 1:
        return name
    try:
        return getattr(keyboard.Key, name)
    except AttributeError:
        raise ValueError(f"Unknown key: {name!r}")


def press(key):
    """Press and release with a small, slightly random hold time."""
    kb.press(key)
    time.sleep(random.uniform(0.04, 0.09))
    kb.release(key)


# --------------------------------------------------------------------------- #
# Audio
# --------------------------------------------------------------------------- #
def open_loopback(device_name=""):
    """Return a 'microphone' that records what the speakers are playing."""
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


class SplashDetector:
    """
    Fires when loudness jumps well above the recent background level.

    A bite is a sharp splash on top of fairly steady ambient sound, so each
    block is compared against the median of the last ~1.5 s.
    """

    def __init__(self, ratio, min_level, history_sec=1.5):
        self.ratio = ratio
        self.min_level = min_level
        self.history = deque(maxlen=max(5, int(history_sec / CHUNK_SEC)))

    def feed(self, level):
        hit = False
        if len(self.history) >= self.history.maxlen // 2:
            baseline = float(np.median(self.history))
            hit = level > self.min_level and level > baseline * self.ratio
        if not hit:
            self.history.append(level)
        return hit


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
        self.elapsed = 0.0          # fishing time, not counting pauses
        self.next_break = None      # in `elapsed` seconds
        self.break_ends = None      # wall clock, while on a break

    # -- control ------------------------------------------------------------
    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, delay=0.0):
        if self.running:
            return
        self.paused = self.stopping = False
        self.casts = self.bites = self.misses = 0
        self.elapsed = 0.0
        self.next_break = None
        self.thread = threading.Thread(target=self._run, args=(delay,), daemon=True)
        self.thread.start()

    def toggle_pause(self):
        if self.running:
            self.paused = not self.paused

    def stop(self):
        self.stopping = True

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
            key = parse_key(self.cfg["key"])
            name, mic = open_loopback(self.cfg["device"])
        except Exception as e:  # bad key / no audio device
            self.status = f"Error: {e}"
            return

        end = time.time() + delay
        while time.time() < end and not self.stopping:
            self.status = f"Starting in {end - time.time():.0f}s, click into WoW..."
            time.sleep(0.1)

        frames = int(SAMPLE_RATE * CHUNK_SEC)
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

            # 1. cast. Open the recorder fresh so no stale audio is buffered.
            press(key)
            self.casts += 1
            t_cast = time.time()
            caught = False
            with mic.recorder(samplerate=SAMPLE_RATE, blocksize=frames) as rec:
                det = SplashDetector(c["ratio"], c["min_level"])
                self.status = "Casting..."
                # 2. listen for the splash
                while time.time() - t_cast < c["timeout"]:
                    if self.stopping or self.paused:
                        break
                    self.level = rms(rec.record(numframes=frames))
                    if time.time() - t_cast < c["settle"]:
                        continue  # ignore the cast sound and bobber plop
                    self.status = f"Waiting for a bite ({c['timeout'] - (time.time() - t_cast):.0f}s)"
                    if det.feed(self.level):
                        caught = True
                        break
            self.elapsed += time.time() - t_cast
            self.level = 0.0
            if self.stopping or self.paused:
                continue

            # 3. reel in, or 4. recast if nothing bit
            if caught:
                self.bites += 1
                self.status = "Splash! Reeling in"
                if not self._tick(between(c["reaction_min"], c["reaction_max"])):
                    continue
                press(key)
                if not self._tick(between(c["loot_min"], c["loot_max"])):
                    continue
            else:
                self.misses += 1
                self.status = "No bite, recasting"

            self._tick(between(c["recast_min"], c["recast_max"]))

        self.status = f"Stopped ({self.status})" if self.status == "Time limit reached" else "Stopped"


# --------------------------------------------------------------------------- #
# Window
# --------------------------------------------------------------------------- #
def run_gui():
    import tkinter as tk
    from tkinter import ttk

    cfg = load_settings()
    bot = Fisher(cfg)

    root = tk.Tk()
    root.title("wow-fishing-auto")
    root.resizable(False, False)
    pad = {"padx": 8, "pady": 4}

    def slider(parent, row, label, key, lo, hi, res, unit=""):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", **pad)
        var = tk.DoubleVar(value=cfg[key])

        def changed(*_):
            cfg[key] = round(var.get(), 3)

        var.trace_add("write", changed)
        tk.Scale(parent, variable=var, from_=lo, to=hi, resolution=res, orient="horizontal",
                 length=220, showvalue=True).grid(row=row, column=1, sticky="we")
        ttk.Label(parent, text=unit).grid(row=row, column=2, sticky="w")

    def range_slider(parent, row, label, kmin, kmax, lo, hi, res, unit):
        ttk.Label(parent, text=label, font=("", 9, "bold")).grid(
            row=row, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        slider(parent, row + 1, "   min", kmin, lo, hi, res, unit)
        slider(parent, row + 2, "   max", kmax, lo, hi, res, unit)

    # -- Session ------------------------------------------------------------
    sess = ttk.LabelFrame(root, text="Session")
    sess.grid(row=0, column=0, sticky="nwe", **pad)
    ttk.Label(sess, text="Fishing key").grid(row=0, column=0, sticky="w", **pad)
    key_var = tk.StringVar(value=cfg["key"])
    key_var.trace_add("write", lambda *_: cfg.update(key=key_var.get()))
    ttk.Entry(sess, textvariable=key_var, width=10).grid(row=0, column=1, sticky="w")
    slider(sess, 1, "Stop after", "max_minutes", 0, 480, 5, "min (0 = never)")

    brk_var = tk.BooleanVar(value=cfg["breaks"])
    brk_var.trace_add("write", lambda *_: cfg.update(breaks=brk_var.get()))
    ttk.Checkbutton(sess, text="Take breaks", variable=brk_var).grid(
        row=2, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
    range_slider(sess, 3, "Break every", "break_every_min", "break_every_max", 5, 120, 1, "min")
    range_slider(sess, 6, "Break length", "break_len_min", "break_len_max", 1, 30, 1, "min")

    # -- Timing -------------------------------------------------------------
    tim = ttk.LabelFrame(root, text="Timing")
    tim.grid(row=0, column=1, sticky="nwe", **pad)
    range_slider(tim, 0, "Splash -> press F", "reaction_min", "reaction_max", 0.0, 2.0, 0.05, "s")
    range_slider(tim, 3, "Pause before recasting", "recast_min", "recast_max", 0.0, 5.0, 0.1, "s")
    slider(tim, 6, "No bite, recast after", "timeout", 10, 30, 1, "s")
    slider(tim, 7, "Splash sensitivity", "ratio", 2.0, 8.0, 0.5, "x (lower = more sensitive)")

    # -- Controls / status ----------------------------------------------------
    ctl = ttk.Frame(root)
    ctl.grid(row=1, column=0, columnspan=2, sticky="we", **pad)
    start_btn = ttk.Button(ctl, text="Start (F8)", width=14)
    stop_btn = ttk.Button(ctl, text="Stop (F10)", width=14, command=bot.stop)
    start_btn.grid(row=0, column=0, padx=4)
    stop_btn.grid(row=0, column=1, padx=4)
    meter = ttk.Progressbar(ctl, length=200, maximum=0.2)
    meter.grid(row=0, column=2, padx=12)
    ttk.Label(ctl, text="audio").grid(row=0, column=3)
    status_var = tk.StringVar()
    stats_var = tk.StringVar()
    ttk.Label(ctl, textvariable=status_var, width=60).grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
    ttk.Label(ctl, textvariable=stats_var).grid(row=2, column=0, columnspan=4, sticky="w")

    def start_or_pause():
        if bot.running:
            bot.toggle_pause()
        else:
            save_settings(cfg)
            bot.start(delay=3.0)

    start_btn.configure(command=start_or_pause)

    def refresh():
        if bot.running:
            start_btn.configure(text="Resume (F8)" if bot.paused else "Pause (F8)")
        else:
            start_btn.configure(text="Start (F8)")
        status_var.set(bot.status)
        line = f"Casts {bot.casts}   Fish {bot.bites}   No bite {bot.misses}   Time {fmt_time(bot.elapsed)}"
        if cfg["max_minutes"]:
            line += f" / {fmt_time(cfg['max_minutes'] * 60)}"
        if cfg["breaks"] and bot.next_break is not None and bot.break_ends is None:
            line += f"   Next break in {fmt_time(bot.next_break - bot.elapsed)}"
        stats_var.set(line)
        meter["value"] = min(bot.level, 0.2)
        root.after(200, refresh)

    def on_hotkey(k):
        if k == keyboard.Key.f8:
            root.after(0, start_or_pause)
        elif k == keyboard.Key.f10:
            bot.stop()

    keyboard.Listener(on_press=on_hotkey, daemon=True).start()

    def on_close():
        bot.stop()
        save_settings(cfg)
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    refresh()
    root.mainloop()


# --------------------------------------------------------------------------- #
# No-window modes
# --------------------------------------------------------------------------- #
def run_cli():
    cfg = load_settings()
    bot = Fisher(cfg)

    def on_hotkey(k):
        if k == keyboard.Key.f8:
            bot.toggle_pause() if bot.running else bot.start()
        elif k == keyboard.Key.f10:
            bot.stop()

    keyboard.Listener(on_press=on_hotkey, daemon=True).start()
    print(f"Using {SETTINGS_FILE.name if SETTINGS_FILE.exists() else 'default settings'}.")
    print("Click into WoW, then press F8 to start. F8 pauses, F10 stops.")
    try:
        while not bot.running:
            time.sleep(0.1)
        while bot.running:
            print(f"\r{bot.status:<45} casts {bot.casts}  fish {bot.bites}  "
                  f"no bite {bot.misses}  {fmt_time(bot.elapsed)}   ", end="", flush=True)
            time.sleep(0.25)
    except KeyboardInterrupt:
        bot.stop()
    print(f"\nDone. {bot.casts} casts, {bot.bites} fish.")


def calibrate():
    """Print live loudness so you can see what a splash looks like."""
    cfg = load_settings()
    name, mic = open_loopback(cfg["device"])
    print(f"Listening to: {name}\nCast manually and watch the levels. Ctrl+C to stop.\n")
    frames = int(SAMPLE_RATE * CHUNK_SEC)
    det = SplashDetector(cfg["ratio"], cfg["min_level"])
    with mic.recorder(samplerate=SAMPLE_RATE, blocksize=frames) as rec:
        try:
            while True:
                level = rms(rec.record(numframes=frames))
                hit = det.feed(level)
                bar = "#" * min(60, int(level * 600))
                print(f"{level:.4f} {bar:<60} {'<-- SPLASH' if hit else ''}")
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    if "--calibrate" in sys.argv:
        calibrate()
    elif "--cli" in sys.argv:
        run_cli()
    else:
        run_gui()
