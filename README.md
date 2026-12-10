# wow-fishing-auto

A tiny (~200 line) splash listener made to work with the
[Forever Fishing](https://www.curseforge.com/wow/addons/forever-fishing) addon.

It's a much simpler take on
[wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever). That
project has to find the bobber on screen with OpenCV, because the game needs you
to interact with it. Forever Fishing already turns fishing into **one key**:
press it to cast, press it again when the fish bites to reel in. So this script
doesn't need any vision. It just does this:

1. press **F** (the addon casts and handles lures)
2. listen to the game's audio for the splash
3. wait a random 0.1–0.8 s, then press **F** (the addon reels in and loots)
4. if no splash comes before the cast runs out (no fish bit), recast
5. repeat

## Setup

**In game**
- Install **Forever Fishing** and set its Fishing Key to **F**.
- Turn on Forever Fishing's **Focus Splash Sound** so the splash stands out.
  The addon takes care of lures and looting.

**On your PC** (Python 3.9+)
```
pip install -r requirements.txt
```

## Use

```
python fish.py
```
Click into WoW, then press **F8** to start. **F8** pauses and resumes, **F10**
quits. WoW has to be the focused window while it runs.

Try `--calibrate` first. It prints live audio levels and marks every detected
splash, so you can check the defaults work in your fishing spot:
```
python fish.py --calibrate
```

### Options

| flag | default | what it does |
|---|---|---|
| `--key` | `f` | your Forever Fishing key (`f`, `space`, `f5`, ...) |
| `--device` | default output | part of the speaker or headset name to listen to |
| `--ratio` | `4` | how much louder than the background a splash must be |
| `--min-level` | `0.02` | ignore sounds quieter than this |
| `--settle` | `2` | seconds to ignore audio after casting |
| `--timeout` | `22` | no splash after this many seconds means no fish, so recast |
| `--reaction` | `0.1-0.8` | random delay before pressing F on a splash |
| `--loot` | `1.2-2.0` | random wait for looting |
| `--minutes` | `0` | stop after N minutes (0 = run until F10) |
| `-v` | off | show a live audio level bar |

**Tuning:** if it misses bites, lower `--ratio` (try 3) or `--min-level`. If it
reels in too early, raise them.

## Platforms
- **Windows**: works out of the box (WASAPI loopback).
- **Linux**: works with PulseAudio or PipeWire (it listens to the output monitor).
- **macOS**: there's no system loopback, so you need a virtual device such as
  BlackHole and must point `--device` at it.

## Heads up
Automating gameplay is against Blizzard's Terms of Service and can get your
account banned. Use at your own risk.
