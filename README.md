# wow-fishing-auto

A small splash listener made to work with the
[Forever Fishing](https://www.curseforge.com/wow/addons/forever-fishing) addon.

It's a much simpler take on
[wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever). Forever
Fishing already turns fishing into one key, handles lures, isolates the splash
sound and loots the fish. So this script only has to **press F when the splash
happens**:

1. press **F** (the addon casts)
2. listen to the game audio for the splash
3. wait a random 0.1–0.8 s, then press **F** (the addon reels in and loots)
4. no splash before the cast runs out? Nothing bit, so recast
5. take a random break now and then, and stop after a set time (both optional)

![settings window](docs/window.png)

Press **Start fishing** and the settings window turns into a small status
window that stays on top of the game:

![running](docs/running.png)

## What it does *not* do
It never reads or writes game memory, never injects anything into the game,
never reads the screen and never uses the network. It only:
- records your speaker output (the same sound you hear), and
- presses one key, as if you typed it.

It uses Python's standard library plus `numpy` (audio maths), `soundcard`
(speaker recording) and `pynput` (key presses and the F8/F10 hotkeys).

## Setup

**In game:** install **Forever Fishing**, set its Fishing Key to **F**, and turn
on **Focus Splash Sound**.

**On your PC** (Python 3.9+, tkinter included, as in the standard Windows
installer):
```
pip install -r requirements.txt
```

## Use
```
python fish.py
```
The settings window opens. Fill in the numbers and press **Start fishing**;
anything invalid turns red. You then have 3 seconds to click into WoW. **F8**
pauses and resumes, **F10** stops, and **Settings** takes you back. WoW has to
be the focused window while it runs. Settings are saved to `settings.json`.

| setting | default | what it does |
|---|---|---|
| Fishing key | `f` | key to press (`f`, `space`, `f5`, ...) |
| Stop after | 0 (never) | stop after this many minutes of fishing |
| Take breaks | off | take a random break now and then |
| Break every | 20 to 40 min | random time between breaks |
| Break length | 1 to 5 min | random length of each break |
| Splash → press F | 0.1 to 0.8 s | random delay before reeling in |
| Wait after a catch | 1.2 to 2 s | random wait while the addon loots |
| Pause before recasting | 0.2 to 0.6 s | random pause before each new cast |
| No bite, recast after | 22 s | no splash by then means no fish, so recast |
| Sensitivity | 4× | how much louder than the background a splash must be |
| Ignore sounds below | 0.02 | ignore anything quieter than this |

Other modes:
- `python fish.py --calibrate` prints live audio levels and marks each detected
  splash. Use it to check the sensitivity for your fishing spot.
- `python fish.py --cli` runs without the window, using the saved settings.

**Tuning:** if it misses bites, lower the sensitivity (try 3). If it presses F
too early, raise it.

## Platforms
- **Windows**: works out of the box.
- **Linux**: works with PulseAudio or PipeWire. You may need `python3-tk`.
- **macOS**: there's no system loopback, so you need a virtual audio device
  such as BlackHole.

## Heads up
Automating gameplay is against Blizzard's Terms of Service and can get your
account banned. Use at your own risk.
