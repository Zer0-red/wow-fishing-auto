"""
wow-fishing-auto: a tiny splash listener for the Forever Fishing addon.

Forever Fishing turns fishing into one key: press it to cast, press it again
when the fish bites to reel in. All this script does is:

    1. press F                          (addon casts, handles lures)
    2. listen to the game audio for the splash
    3. wait a random 0.1-0.8 s, press F (addon reels in and loots)
    4. no splash before the cast runs out? -> recast
    5. repeat

No screen reading, no bobber hunting, no memory access.

Hotkeys (work while the game has focus):
    F8   pause / resume
    F10  quit
"""

import argparse
import random
import sys
import threading
import time
from collections import deque

import numpy as np
import soundcard as sc
from pynput import keyboard

SAMPLE_RATE = 48000
CHUNK_SEC = 0.05  # 50 ms audio blocks

state = {"paused": True, "quit": False}


# --------------------------------------------------------------------------- #
# Keyboard
# --------------------------------------------------------------------------- #
kb = keyboard.Controller()


def parse_key(name):
    """'space' -> Key.space, 'f' -> 'f', 'f5' -> Key.f5."""
    name = name.strip().lower()
    if len(name) == 1:
        return name
    try:
        return getattr(keyboard.Key, name)
    except AttributeError:
        sys.exit(f"Unknown key: {name!r}")


def press(key):
    """Press and release with a small, slightly random hold time."""
    kb.press(key)
    time.sleep(random.uniform(0.04, 0.09))
    kb.release(key)


def on_hotkey(key):
    if key == keyboard.Key.f8:
        state["paused"] = not state["paused"]
        print("\n[paused]" if state["paused"] else "\n[running]", flush=True)
    elif key == keyboard.Key.f10:
        state["quit"] = True
        print("\n[quitting]", flush=True)
        return False  # stop listener


# --------------------------------------------------------------------------- #
# Audio
# --------------------------------------------------------------------------- #
def open_loopback(device_name=None):
    """Return a 'microphone' that records what the speakers are playing."""
    speaker = sc.default_speaker()
    if device_name:
        matches = [s for s in sc.all_speakers() if device_name.lower() in s.name.lower()]
        if not matches:
            names = "\n  ".join(s.name for s in sc.all_speakers())
            sys.exit(f"No output device matching {device_name!r}. Available:\n  {names}")
        speaker = matches[0]
    print(f"Listening to: {speaker.name}")
    return sc.get_microphone(id=str(speaker.name), include_loopback=True)


def rms(block):
    """Loudness of an audio block (0.0 - ~1.0)."""
    if block.ndim > 1:
        block = block.mean(axis=1)
    return float(np.sqrt(np.mean(np.square(block))) + 1e-9)


class SplashDetector:
    """
    Fires when loudness jumps well above the recent background level.

    A bite is a sharp splash on top of fairly steady ambient sound, so we
    compare each block against the median of the last ~1.5 s.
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
# Main loop
# --------------------------------------------------------------------------- #
def wait_while_paused():
    while state["paused"] and not state["quit"]:
        time.sleep(0.1)


def sleep_unless_quit(seconds):
    end = time.time() + seconds
    while time.time() < end and not state["quit"]:
        time.sleep(0.05)


def fish(args):
    key = parse_key(args.key)
    mic = open_loopback(args.device)
    frames = int(SAMPLE_RATE * CHUNK_SEC)
    casts = bites = 0
    start = time.time()

    with mic.recorder(samplerate=SAMPLE_RATE, blocksize=frames) as rec:
        while not state["quit"]:
            wait_while_paused()
            if state["quit"]:
                break
            if args.minutes and time.time() - start > args.minutes * 60:
                print("\nTime limit reached.")
                break

            # 1. cast
            press(key)
            casts += 1
            print(f"\rcast #{casts}  bites {bites}            ", end="", flush=True)

            # Let the cast sound and bobber plop finish, then drain stale audio.
            t_cast = time.time()
            while time.time() - t_cast < args.settle and not state["quit"]:
                rec.record(numframes=frames)

            # 2. listen for the splash
            det = SplashDetector(args.ratio, args.min_level)
            caught = False
            while time.time() - t_cast < args.timeout and not state["quit"]:
                if state["paused"]:
                    break
                level = rms(rec.record(numframes=frames))
                if args.verbose:
                    bar = "#" * min(60, int(level * 600))
                    print(f"\r{level:.4f} {bar:<60}", end="", flush=True)
                if det.feed(level):
                    caught = True
                    break

            if state["quit"] or state["paused"]:
                continue

            # 3. reel in
            if caught:
                bites += 1
                sleep_unless_quit(random.uniform(*args.reaction))
                press(key)
                print(f"\rcast #{casts}  bites {bites}  splash!  ", end="", flush=True)
                sleep_unless_quit(random.uniform(*args.loot))
            else:
                # No splash before the cast ran out: nothing bit, so recast.
                print(f"\rcast #{casts}  bites {bites}  no bite, recasting", end="", flush=True)

            sleep_unless_quit(random.uniform(0.2, 0.6))

    print(f"\nDone. {casts} casts, {bites} bites.")


def calibrate(args):
    """Print live loudness so you can see what a splash looks like."""
    mic = open_loopback(args.device)
    frames = int(SAMPLE_RATE * CHUNK_SEC)
    det = SplashDetector(args.ratio, args.min_level)
    print("Cast manually and watch the levels. Ctrl+C to stop.\n")
    with mic.recorder(samplerate=SAMPLE_RATE, blocksize=frames) as rec:
        try:
            while True:
                level = rms(rec.record(numframes=frames))
                hit = det.feed(level)
                bar = "#" * min(60, int(level * 600))
                print(f"{level:.4f} {bar:<60} {'<-- SPLASH' if hit else ''}")
        except KeyboardInterrupt:
            pass


def range_arg(text):
    lo, hi = (float(x) for x in text.split("-"))
    return lo, hi


def main():
    p = argparse.ArgumentParser(description="Splash listener for the Forever Fishing addon.")
    p.add_argument("--key", default="f", help="Forever Fishing key (default: f)")
    p.add_argument("--device", help="part of the output device name to listen to")
    p.add_argument("--ratio", type=float, default=4.0,
                   help="splash must be this many times louder than background (default 4)")
    p.add_argument("--min-level", type=float, default=0.02,
                   help="ignore anything quieter than this (default 0.02)")
    p.add_argument("--settle", type=float, default=2.0,
                   help="seconds to ignore audio after casting (default 2)")
    p.add_argument("--timeout", type=float, default=22.0,
                   help="no splash after this many seconds = no fish, recast (default 22)")
    p.add_argument("--reaction", type=range_arg, default=(0.1, 0.8),
                   help="random delay before reeling in (default 0.1-0.8)")
    p.add_argument("--loot", type=range_arg, default=(1.2, 2.0),
                   help="random wait for looting, e.g. 1.2-2.0")
    p.add_argument("--minutes", type=float, default=0, help="stop after N minutes (0 = never)")
    p.add_argument("--calibrate", action="store_true", help="just show audio levels")
    p.add_argument("-v", "--verbose", action="store_true", help="show live audio level")
    args = p.parse_args()

    if args.calibrate:
        calibrate(args)
        return

    threading.Thread(
        target=lambda: keyboard.Listener(on_press=on_hotkey).run(), daemon=True
    ).start()

    print("Click into WoW, then press F8 to start. F8 pauses, F10 quits.")
    try:
        fish(args)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
