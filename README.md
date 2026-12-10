# wow-fishing-auto

A small splash listener made to work with the
[Forever Fishing](https://www.curseforge.com/wow/addons/forever-fishing) addon.

It's a much simpler take on
[wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever). Forever
Fishing already turns fishing into one key, handles lures, isolates the splash
sound and loots the fish. So this script only has to **press F when the splash
happens**:

1. press **F** (the addon casts)
2. detect the splash in the game audio (on Windows, by matching reference clips)
3. wait a random 0.1–0.8 s, then press **F** (the addon reels in and loots)
4. no splash before the cast runs out? Nothing bit, so recast
5. take a random break now and then, and stop after a set time (both optional)

![settings window](docs/window.png)

The settings window shows session, break, timing, and detection options
together. **Start fishing** switches to a compact status view that stays
on top of the game:

![running](docs/running.png)

## What it does *not* do
It never reads or writes game memory or injects game code. On Windows, the default reference set is downloaded
from GitHub on first use and cached locally. During fishing the app only:
- listens to the WoW process on Windows or the selected output device on Linux and macOS,
- presses one key, as if you typed it, and
- on Windows, checks the foreground window before sending keys and, with
  **Confirm bobber before waiting** enabled, checks its visible game area
  for the gold gear icon. Frames are processed in memory.

It uses Python's standard library, `numpy` for audio processing, and `pynput`
for key presses and hotkeys. Linux and macOS use `soundcard` for speaker output.
The Windows process-audio backend and the log-mel fingerprint scorer are
adapted from [wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever/tree/b1b88a35c9d2446806e1c8e2bbce3db85844f1c2/src/wowfish/audio).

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
On Windows, the four splash clips from
[wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever/tree/b1b88a35c9d2446806e1c8e2bbce3db85844f1c2/src/wowfish/assets/clips)
are selected by default. The first start downloads them to the local
`.splash-clips` cache. Later starts use the cached copies. **Choose WAV…**
can override the set with your own 16-bit PCM WAV, and **Use originals**
restores the default. You can use a local WAV if GitHub is unavailable.

Review your settings and press **Start fishing**. Click into WoW when prompted
so the app can select and verify its process before opening the recorder. **F8**
pauses or resumes, **F9** retries if the cast did not go out, **F10** stops,
and **Settings** returns to the form. Settings
are saved to `settings.json`.

| setting | default | what it does |
|---|---|---|
| Fishing key | `f` | key to press (`f`, `space`, `f5`, ...). F8, F9, and F10 are reserved for session controls. |
| Stop after | 0 (never) | stop after this many minutes of fishing |
| WoW window title | `World of Warcraft` | title of the game window; keys are only sent while it's the active window |
| Take breaks | off | take a random break now and then |
| Break every | 20 to 40 min | random time between breaks |
| Break length | 1 to 5 min | random length of each break |
| Reaction delay | 0.1 to 0.8 s | random delay before reeling in |
| After a bite | 1.2 to 2 s | random wait while the addon loots |
| Before recasting | 0.2 to 0.6 s | random pause before each new cast |
| No-bite timeout | 22 s | no splash by then means no fish, so recast |
| Match threshold (Windows) | 0.66 | similarity required to count a splash. Higher values require a closer match |
| Sensitivity (Linux/macOS) | 4× | how much louder than the background a splash must be |
| Ignore sounds below (Linux/macOS) | 0.02 | ignore anything quieter than this |

### Safety
- **Window focus (Windows):** before each key press, the script checks that
  the active window's title matches "WoW window title". The title is required
  on Windows. The script waits before casting if the title doesn't match and
  resumes when it matches again. It skips reeling if the title doesn't match
  at that point. On Linux and macOS, keep the game focused yourself.
- **Windows audio:** the recorder captures only the verified WoW process and
  its child processes. If it cannot open that stream, the session stops with
  an error. Reopen the session if you restart WoW. A similar in-game sound can
  still count as a match. **Bites** counts audio detections.
- **Linux and macOS audio:** the volume detector still listens to the selected
  output device, so other apps on that device can trigger detections.
- **Recast timing:** on Windows the recorder stays open between casts. After a
  detected bite, the status shows **Waiting for loot…** and then **Preparing
  next cast…** for the two configured delays. If you see that no bobber went out,
  the Windows bobber check normally retries in about 4 seconds. After reeling,
  it waits for the last confirmed bobber to disappear before casting again.
  If that bobber remains visible for 4 seconds, it stops so you can check looting.
  The check uses multiple icon sizes and tolerates a briefly missed frame.
  It stops the session after three unconfirmed cast attempts. If your game view hides the gold
  interact gear or capture is blank, try windowed or borderless mode or turn
  the check off. You can also press **F9** during the splash wait to retry.
  **Attempts** counts cast key presses. **Timeouts** counts waits with no splash match.
- **Audio problems:** the session stops and shows an error when the output
  device fails or the recorder stops responding. F10 can stop the session
  while it is waiting for audio. Start a new session to retry.

Other modes:
- `python fish.py --calibrate` prints live audio levels without pressing keys.
  On Windows, it shows the best match score across the active references.
- `python fish.py --cli` runs without the window, using the saved settings.

On Windows, the status view shows the best match score for the current cast
alongside its threshold. Calibration mode shows individual scores. Lower the
match threshold to accept weaker matches or raise it if similar sounds trigger it.
On Linux and macOS, the Sensitivity field controls the volume threshold.

## Platforms
- **Windows**: requires build **20348 or newer** for process-level WASAPI capture.
  The optional bobber check uses Pillow and the original gold gear references.
  Windows 11 supports this API. Most Windows 10 desktop builds predate it.
- **Linux**: works with PulseAudio or PipeWire. You may need `python3-tk`.
- **macOS**: there's no system loopback, so you need a virtual audio device
  such as BlackHole.

## Heads up
Automating gameplay is against Blizzard's Terms of Service and can get your
account banned. Use at your own risk.
