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

The settings window shows session, break, timing, and detection options
together. **Start fishing** switches to a compact status view that stays
on top of the game:

![running](docs/running.png)

## What it does *not* do
It never reads or writes game memory, never injects anything into the game,
never reads the screen and never uses the network. It only:
- records your speaker output (the same sound you hear),
- presses one key, as if you typed it, and
- on Windows, checks the title of the active window (the text in its title
  bar) so it only presses keys while WoW is in front.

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
Review your settings and press **Start fishing**. If a value needs attention,
the app highlights the field and explains what to enter. After audio initializes,
you have 3 seconds to click into WoW. **F8** pauses or resumes, **F10** stops,
and **Settings** returns to the form. Settings are saved to `settings.json`.

| setting | default | what it does |
|---|---|---|
| Fishing key | `f` | key to press (`f`, `space`, `f5`, ...). F8 and F10 are reserved for session controls. |
| Stop after | 0 (never) | stop after this many minutes of fishing |
| WoW window title | `World of Warcraft` | title of the game window; keys are only sent while it's the active window |
| Take breaks | off | take a random break now and then |
| Break every | 20 to 40 min | random time between breaks |
| Break length | 1 to 5 min | random length of each break |
| Reaction delay | 0.1 to 0.8 s | random delay before reeling in |
| After a bite | 1.2 to 2 s | random wait while the addon loots |
| Before recasting | 0.2 to 0.6 s | random pause before each new cast |
| No-bite timeout | 22 s | no splash by then means no fish, so recast |
| Sensitivity | 4× | how much louder than the background a splash must be |
| Ignore sounds below | 0.02 | ignore anything quieter than this |

### Safety
- **Window focus (Windows):** before each key press, the script checks that
  the active window's title matches "WoW window title". The title is required
  on Windows. The script waits before casting if the title doesn't match and
  resumes when it matches again. It skips reeling if the title doesn't match
  at that point. On Linux and macOS, keep the game focused yourself.
- **Other sounds:** it listens to everything your PC plays, so a loud
  notification can look like a splash. The detector requires two consecutive
  loud audio blocks. A short sound that spans both blocks can still count.
  **Bites** counts audio detections.
- **Audio problems:** the session stops and shows an error when the output
  device fails or the recorder stops responding. F10 can stop the session
  while it is waiting for audio. Start a new session to retry.

Other modes:
- `python fish.py --calibrate` prints live audio levels and marks each detected
  splash. Use it to check the sensitivity for your fishing spot.
- `python fish.py --cli` runs without the window, using the saved settings.

**Tuning:** if it misses bites, lower the sensitivity (try 3). If it presses F
too early, raise it.

## Platforms
- **Windows**: uses SoundCard's WASAPI loopback. The game must play through the selected output device.
- **Linux**: works with PulseAudio or PipeWire. You may need `python3-tk`.
- **macOS**: there's no system loopback, so you need a virtual audio device
  such as BlackHole.

## Heads up
Automating gameplay is against Blizzard's Terms of Service and can get your
account banned. Use at your own risk.
