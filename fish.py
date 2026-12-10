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
from audio_capture import AudioCapture, CaptureStopped, open_loopback, rms

SAMPLE_RATE = 48000
CHUNK_SEC = 0.05  # 50 ms audio blocks
SETTINGS_FILE = Path(__file__).with_name("settings.json")
DEFAULT_GAME_WINDOW = "World of Warcraft"

DEFAULTS = {
    "key": "f",
    "device": "",
    "game_window": DEFAULT_GAME_WINDOW,  # only press keys while this is the active window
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
    # Older settings allowed an empty title to turn off the Windows guard.
    title = cfg["game_window"]
    cfg["game_window"] = title.strip() if isinstance(title, str) and title.strip() else DEFAULT_GAME_WINDOW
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
def parse_key(name):
    """'f' -> 'f', 'space' -> Key.space, 'f5' -> Key.f5."""
    name = name.strip().lower()
    if len(name) == 1:
        return name
    if name in {"f8", "f10"}:
        raise ValueError(f"{name.upper()} is reserved for session controls")
    from pynput import keyboard

    try:
        return getattr(keyboard.Key, name)
    except AttributeError:
        raise ValueError(f"Unknown key: {name!r}")


def active_window_title():
    """Title of the window that has keyboard focus, or None if unknown.

    Uses the normal Windows calls every taskbar tool uses. It only reads the
    window's title bar text, nothing inside the game."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    if not length:
        return None
    buf = ctypes.create_unicode_buffer(length + 1)
    return buf.value if user32.GetWindowTextW(hwnd, buf, len(buf)) else None


def game_focused(cfg):
    """On Windows, allow input only when the configured title matches."""
    if sys.platform != "win32":
        return True
    target = cfg.get("game_window")
    title = active_window_title()
    return bool(
        isinstance(target, str) and target.strip()
        and title and title.strip().casefold() == target.strip().casefold()
    )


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
        self.elapsed = 0.0          # fishing time, not counting pauses
        self.next_break = None      # in `elapsed` seconds
        self.break_ends = None      # wall clock, while on a break
        self.input_lock = threading.Lock()
        self.started = threading.Event()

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
        self.started.set()

    def toggle_pause(self):
        with self.input_lock:
            if self.running and not self.stopping:
                self.paused = not self.paused

    def stop(self):
        with self.input_lock:
            self.stopping = True

    def _press_if_active(self, controller, key):
        # Stop and Pause share this lock with key-down. Always release a key
        # already pressed, even if the session stops during the hold.
        with self.input_lock:
            if self.stopping or self.paused or not game_focused(self.cfg):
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
        while not game_focused(self.cfg):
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
            controller = keyboard.Controller()
            frames = int(SAMPLE_RATE * CHUNK_SEC)
            self.status = "Starting audio..."
            with AudioCapture(self.cfg["device"], SAMPLE_RATE, frames, lambda: self.stopping) as audio:
                audio.wait_ready()
                self._loop(delay, audio, controller, key)
            if self.status != "Time limit reached":
                self.status = "Stopped"
        except CaptureStopped:
            self.status = "Stopped"
        except Exception as e:
            self.status = f"Stopped, error: {e}"
        finally:
            self.level = 0.0

    def _loop(self, delay, audio, controller, key):

        end = time.time() + delay
        while time.time() < end and not self.stopping:
            self.status = f"Starting in {end - time.time():.0f}s, click into WoW..."
            time.sleep(0.1)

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

            # 1. cast, only if the game is the active window.
            #    Open the recorder fresh so no stale audio is buffered.
            if not self._wait_for_game() or not self._press_if_active(controller, key):
                continue
            self.casts += 1
            t_cast = time.time()
            caught = False
            self.status = "Opening audio recorder..."
            audio.open()
            det = SplashDetector(c["ratio"], c["min_level"])
            self.status = "Casting..."
            while time.time() - t_cast < c["timeout"]:
                if self.stopping or self.paused:
                    break
                self.level = audio.read_level()
                if time.time() - t_cast < c["settle"]:
                    continue  # ignore the cast sound and bobber plop
                self.status = f"Waiting for a bite ({c['timeout'] - (time.time() - t_cast):.0f}s)"
                if det.feed(self.level):
                    caught = True
                    break
            audio.close()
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
                if not self._press_if_active(controller, key):
                    continue
                if not self._tick(between(c["loot_min"], c["loot_max"])):
                    continue
            else:
                self.misses += 1
                self.status = "No bite, recasting"

            self._tick(between(c["recast_min"], c["recast_max"]))


# --------------------------------------------------------------------------- #
# Window
# --------------------------------------------------------------------------- #
def run_gui():
    import tkinter as tk
    from tkinter import ttk
    from pynput import keyboard

    cfg = load_settings()
    bot = Fisher(cfg)

    # -- look -----------------------------------------------------------------
    BG, CARD, FIELD = "#17181c", "#22242b", "#2e3139"
    TEXT, MUTED, ACCENT, ERROR = "#e8e9ed", "#9095a3", "#3b82f6", "#ef4444"
    GOOD, WARN = "#22c55e", "#f59e0b"

    root = tk.Tk()
    root.title("Settings")
    root.configure(bg=BG)
    root.resizable(False, False)

    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=BG, foreground=TEXT, font=("Segoe UI", 10))
    st.configure("Card.TFrame", background=CARD)
    st.configure("Card.TLabel", background=CARD, foreground=TEXT)
    st.configure("Muted.TLabel", background=CARD, foreground=MUTED)
    st.configure("Head.TLabel", background=CARD, foreground=TEXT, font=("Segoe UI", 11, "bold"))
    st.configure("Title.TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 15, "bold"))
    st.configure("Sub.TLabel", background=BG, foreground=MUTED)
    st.configure("Status.TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 12, "bold"))
    st.configure("Stat.TLabel", background=CARD, foreground=TEXT, font=("Segoe UI", 16, "bold"))
    st.configure("TEntry", fieldbackground=FIELD, foreground=TEXT, insertcolor=TEXT,
                 bordercolor=FIELD, lightcolor=FIELD, darkcolor=FIELD, padding=4)
    st.configure("Bad.TEntry", fieldbackground="#4a1f24", foreground=TEXT, insertcolor=TEXT,
                 bordercolor=ERROR, lightcolor=ERROR, darkcolor=ERROR, padding=4)
    st.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])
    st.configure("Card.TCheckbutton", background=CARD, foreground=TEXT,
                 indicatorbackground=FIELD, indicatorforeground=TEXT)
    st.map("Card.TCheckbutton", background=[("active", CARD)],
           indicatorbackground=[("selected", ACCENT)])
    for name, color, hover in (("Accent", ACCENT, "#2563eb"), ("Plain", FIELD, "#3a3e48")):
        st.configure(f"{name}.TButton", background=color, foreground="white", borderwidth=0,
                     focusthickness=0, padding=(16, 8), font=("Segoe UI", 10, "bold"))
        st.map(f"{name}.TButton", background=[("active", hover), ("disabled", CARD)],
               foreground=[("disabled", MUTED)])
    st.configure("Meter.Horizontal.TProgressbar", background=GOOD, troughcolor=FIELD,
                 bordercolor=FIELD, lightcolor=GOOD, darkcolor=GOOD)

    def card(parent, title):
        f = ttk.Frame(parent, style="Card.TFrame", padding=(14, 10, 14, 12))
        ttk.Label(f, text=title, style="Head.TLabel").grid(row=0, column=0, columnspan=5,
                                                           sticky="w", pady=(0, 6))
        f.columnconfigure(0, minsize=170)
        return f

    # -- settings screen --------------------------------------------------------
    # (key, kind) for every field so we can validate and save on Start
    fields = {}

    def num_entry(parent, key):
        var = tk.StringVar(value=f"{cfg[key]:g}" if isinstance(cfg[key], (int, float)) else cfg[key])
        e = ttk.Entry(parent, textvariable=var, width=7, justify="center")
        fields[key] = (var, e)
        return e

    def row(parent, r, label, key, unit, key2=None):
        ttk.Label(parent, text=label, style="Card.TLabel").grid(row=r, column=0, sticky="w", pady=3)
        num_entry(parent, key).grid(row=r, column=1)
        col = 2
        if key2:
            ttk.Label(parent, text="to", style="Muted.TLabel").grid(row=r, column=2, padx=6)
            num_entry(parent, key2).grid(row=r, column=3)
            col = 4
        ttk.Label(parent, text=unit, style="Muted.TLabel").grid(row=r, column=col, sticky="w", padx=(6, 0))

    settings = ttk.Frame(root, padding=18)
    ttk.Label(settings, text="Settings", style="Title.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(settings, text="Presses your Forever Fishing key when the splash happens.",
              style="Sub.TLabel").grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 12))

    left = ttk.Frame(settings)
    right = ttk.Frame(settings)
    left.grid(row=2, column=0, sticky="n", padx=(0, 10))
    right.grid(row=2, column=1, sticky="n")

    s = card(left, "Session")
    s.pack(fill="x")
    ttk.Label(s, text="Fishing key", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=3)
    key_var = tk.StringVar(value=cfg["key"])
    ttk.Entry(s, textvariable=key_var, width=7, justify="center").grid(row=1, column=1)
    row(s, 2, "Stop after", "max_minutes", "min  (0 = never)")
    ttk.Label(s, text="Only press keys in", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=3)
    win_var = tk.StringVar(value=cfg["game_window"])
    win_entry = ttk.Entry(s, textvariable=win_var, width=22)
    win_entry.grid(row=3, column=1, columnspan=4, sticky="w")

    b = card(left, "Breaks")
    b.pack(fill="x", pady=(10, 0))
    brk_var = tk.BooleanVar(value=cfg["breaks"])
    ttk.Checkbutton(b, text="Take breaks now and then", variable=brk_var,
                    style="Card.TCheckbutton").grid(row=1, column=0, columnspan=5, sticky="w", pady=3)
    row(b, 2, "Break every", "break_every_min", "min", "break_every_max")
    row(b, 3, "Break length", "break_len_min", "min", "break_len_max")

    t = card(right, "Timing")
    t.pack(fill="x")
    row(t, 1, "Splash → press F", "reaction_min", "s", "reaction_max")
    row(t, 2, "Wait after a catch", "loot_min", "s", "loot_max")
    row(t, 3, "Pause before recasting", "recast_min", "s", "recast_max")
    row(t, 4, "No bite, recast after", "timeout", "s")

    d = card(right, "Splash detection")
    d.pack(fill="x", pady=(10, 0))
    row(d, 1, "Sensitivity", "ratio", "×  (lower = more sensitive)")
    row(d, 2, "Ignore sounds below", "min_level", "")

    bottom = ttk.Frame(settings)
    bottom.grid(row=3, column=0, columnspan=2, sticky="we", pady=(14, 0))
    error_var = tk.StringVar()
    tk.Label(bottom, textvariable=error_var, bg=BG, fg=ERROR, font=("Segoe UI", 10)).pack(side="left")
    start_btn = ttk.Button(bottom, text="Start fishing  ▶", style="Accent.TButton")
    start_btn.pack(side="right")

    # limits per field: (min, max)
    LIMITS = {
        "max_minutes": (0, 1440), "break_every_min": (1, 600), "break_every_max": (1, 600),
        "break_len_min": (0, 120), "break_len_max": (0, 120),
        "reaction_min": (0, 5), "reaction_max": (0, 5), "loot_min": (0, 10), "loot_max": (0, 10),
        "recast_min": (0, 30), "recast_max": (0, 30), "timeout": (5, 60),
        "ratio": (1.2, 20), "min_level": (0, 1),
    }
    PAIRS = [("break_every_min", "break_every_max"), ("break_len_min", "break_len_max"),
             ("reaction_min", "reaction_max"), ("loot_min", "loot_max"),
             ("recast_min", "recast_max")]

    def read_settings():
        """Validate every field. Returns True and fills cfg if all good."""
        problems, values = [], {}
        for key, (var, entry) in fields.items():
            entry.configure(style="TEntry")
            try:
                v = float(var.get().replace(",", "."))
                lo, hi = LIMITS[key]
                if not lo <= v <= hi:
                    raise ValueError(f"must be {lo:g}–{hi:g}")
                values[key] = v
            except ValueError as e:
                entry.configure(style="Bad.TEntry")
                problems.append(str(e) if "must be" in str(e) else "not a number")
        for a, z in PAIRS:
            if a in values and z in values and values[a] > values[z]:
                fields[a][1].configure(style="Bad.TEntry")
                fields[z][1].configure(style="Bad.TEntry")
                problems.append("first number of a range is bigger than the second")
        key = key_var.get().strip()
        try:
            parse_key(key)
        except ValueError as e:
            problems.append(str(e))
        title = win_var.get().strip()
        win_entry.configure(style="TEntry")
        if sys.platform == "win32" and not title:
            win_entry.configure(style="Bad.TEntry")
            problems.append("enter the title of the WoW window")
        if problems:
            error_var.set("Check the red fields: " + problems[0])
            return False
        error_var.set("")
        cfg.update(values, key=key, breaks=brk_var.get(), game_window=title or DEFAULT_GAME_WINDOW)
        save_settings(cfg)
        return True

    # -- running screen ---------------------------------------------------------
    run = ttk.Frame(root, padding=16)
    status_var = tk.StringVar(value="")
    dot = tk.Label(run, text="●", bg=BG, fg=WARN, font=("Segoe UI", 14))
    dot.grid(row=0, column=0, sticky="w")
    ttk.Label(run, textvariable=status_var, style="Status.TLabel", width=34).grid(
        row=0, column=1, columnspan=3, sticky="w", padx=(6, 0))

    stats = ttk.Frame(run, style="Card.TFrame", padding=(12, 8))
    stats.grid(row=1, column=0, columnspan=4, sticky="we", pady=10)
    stat_vars = {}
    for i, name in enumerate(("Casts", "Bites", "No bite", "Time")):
        stat_vars[name] = tk.StringVar(value="0")
        ttk.Label(stats, textvariable=stat_vars[name], style="Stat.TLabel").grid(row=0, column=i, padx=14)
        ttk.Label(stats, text=name, style="Muted.TLabel").grid(row=1, column=i, padx=14)
    info_var = tk.StringVar()
    ttk.Label(run, textvariable=info_var, style="Sub.TLabel").grid(row=2, column=0, columnspan=4, sticky="w")

    meter = ttk.Progressbar(run, length=360, maximum=0.2, style="Meter.Horizontal.TProgressbar")
    meter.grid(row=3, column=0, columnspan=4, sticky="we", pady=(8, 12))

    pause_btn = ttk.Button(run, text="Pause  (F8)", style="Accent.TButton")
    stop_btn = ttk.Button(run, text="Stop  (F10)", style="Plain.TButton", command=bot.stop)
    back_btn = ttk.Button(run, text="Settings", style="Plain.TButton")
    pause_btn.grid(row=4, column=0, columnspan=2, sticky="we")
    stop_btn.grid(row=4, column=2, sticky="we", padx=8)
    back_btn.grid(row=4, column=3, sticky="we")

    # -- switching screens ------------------------------------------------------
    def show(frame):
        for f in (settings, run):
            f.pack_forget()
        frame.pack()

    def start():
        if read_settings():
            show(run)
            root.attributes("-topmost", True)  # small status window stays visible
            bot.start(delay=3.0)

    def back_to_settings():
        bot.stop()
        root.attributes("-topmost", False)
        show(settings)

    closing = False

    def f8():
        if closing:
            return
        if bot.running:
            bot.toggle_pause()
        elif run.winfo_ismapped():
            bot.start(delay=0.0)       # already in game, start straight away
        else:
            start()

    start_btn.configure(command=start)
    pause_btn.configure(command=lambda: bot.toggle_pause() if bot.running else bot.start(delay=3.0))
    back_btn.configure(command=back_to_settings)

    def refresh():
        if run.winfo_ismapped():
            status = bot.status
            if bot.running and bot.stopping:
                status = "Stopping..."
            status_var.set(status)
            if not bot.running:
                pause_btn.configure(text="Start  (F8)")
                dot.configure(fg=MUTED)
            elif bot.paused or bot.break_ends:
                pause_btn.configure(text="Resume  (F8)" if bot.paused else "Pause  (F8)")
                dot.configure(fg=WARN)
            else:
                pause_btn.configure(text="Pause  (F8)")
                dot.configure(fg=GOOD)
            stat_vars["Casts"].set(bot.casts)
            stat_vars["Bites"].set(bot.bites)
            stat_vars["No bite"].set(bot.misses)
            stat_vars["Time"].set(fmt_time(bot.elapsed))
            info = []
            if cfg["max_minutes"]:
                info.append(f"Stops at {fmt_time(cfg['max_minutes'] * 60)}")
            if cfg["breaks"] and bot.next_break is not None and bot.break_ends is None:
                info.append(f"Next break in {fmt_time(bot.next_break - bot.elapsed)}")
            info_var.set("   ·   ".join(info) or "Audio level")
            meter["value"] = min(bot.level, 0.2)
        root.after(200, refresh)

    def on_hotkey(k):
        if k == keyboard.Key.f8:
            root.after(0, f8)
        elif k == keyboard.Key.f10:
            bot.stop()

    listener = keyboard.Listener(on_press=on_hotkey, daemon=True)
    listener.start()

    def finish_close():
        if bot.running:
            root.after(50, finish_close)
        else:
            root.destroy()

    def on_close():
        nonlocal closing
        closing = True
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

    keyboard.Listener(on_press=on_hotkey, daemon=True).start()
    print(f"Using {SETTINGS_FILE.name if SETTINGS_FILE.exists() else 'default settings'}.")
    print("Click into WoW, then press F8 to start. F8 pauses, F10 stops.")
    try:
        while not bot.started.wait(0.1):
            pass
        while bot.running:
            print(f"\r{bot.status:<45} casts {bot.casts}  bites {bot.bites}  "
                  f"no bite {bot.misses}  {fmt_time(bot.elapsed)}   ", end="", flush=True)
            time.sleep(0.25)
    except KeyboardInterrupt:
        bot.stop()
        if bot.thread is not None:
            bot.thread.join(2)
    print(f"\n{bot.status}. {bot.casts} casts, {bot.bites} bites.")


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
