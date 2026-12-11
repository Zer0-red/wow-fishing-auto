# wow-fishing-auto

A compact desktop fishing helper for the
[Forever Fishing](https://www.curseforge.com/wow/addons/forever-fishing) addon.
The addon uses one fishing key to cast and reel in. This app listens for the
splash and presses that key.

On Windows, it captures **WoW's audio**, matches against four original splash
clips, and checks for the **gold gear above the bobber** before waiting for a bite.

### Settings

The **Audio settings** view keeps session, timing, detection, and break controls
visible inside the illustrated gold frame.

![Audio settings in the new fantasy interface](docs/audio-settings.png)

The desktop views use an original antique-gold frame, a dark stone palette,
and blue accents. Every setting stays visible on one screen.

**Start fishing** switches the same window to a compact status view.

### Running view

The matching status view shows attempts, bites, timeouts, the audio meter,
and the best splash score alongside Pause, Stop, and Settings.

![Running status in the new fantasy interface](docs/session-status.png)

## Install and start on Windows

The entry script is **`soundcheck.py`**. Keep it with the other Python files,
the `bobber_cv` package, and the `assets` folder when extracting or updating.

Use **Windows 11** and a current Python installation with tkinter.
Python 3.11 or newer is recommended. Process audio capture requires Windows
build **20348 or newer**, which excludes most Windows 10 desktop installations.

1. [Download the latest ZIP](https://github.com/Zer0-red/wow-fishing-auto/archive/refs/heads/main.zip)
   and extract the whole folder.
2. Install **Forever Fishing** in WoW. Set its Fishing Key to **F**, enable
   **Focus Splash Sound**, and enable Auto Loot.
3. Open PowerShell in the extracted folder containing `soundcheck.py`, then run:

   ```powershell
   py -m pip install -r requirements.txt
   py soundcheck.py
   ```

4. Check that the app's **Fishing key** matches the addon's key. Keep **Original
   clips** selected and **Confirm bobber before waiting** enabled.
5. Click **Start fishing**, then click into WoW when prompted. Keep the game
   focused and the gold gear visible. Windowed or borderless mode is recommended.

The first start downloads the splash clips and gear templates from a pinned
version of [wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever).
It verifies the files and saves them in `.splash-clips` beside the script.
Later starts use the cached files offline.

## Controls

To use the addon's **red bobber marker**, leave **Confirm bobber before waiting**
enabled and click **Choose marker…** in Settings. Select a close-up PNG with a
little padding around the marker. The app saves the path in `settings.json`
immediately, so you can launch normally next time. Keep the PNG at that path.
Click **Use gold gear** to switch back. If you have the old PowerShell marker
variable set, pressing **Start fishing** also saves that path as your preference
the first time.

| Control | Action |
|---|---|
| Start fishing | Save the settings and start a session |
| F8 | Start, pause, or resume |
| F9 | Retry during the splash wait if you can see that the cast failed |
| F10 | Stop the session and leave the window open |
| Settings | Stop and return to the settings form |
| Close window | Stop the session and exit |

F8, F9, and F10 are reserved for these controls. On Windows, the app checks
the foreground title and selected process before sending the fishing key.
If you switch away from WoW, it waits or skips the reel-in press. It resumes
when the game is focused again.

## How a Windows session works

1. **Select the game.** The app waits for the configured WoW window to be
   focused, verifies its executable, and opens an audio stream for that process
   and its child processes.
2. **Cast and confirm.** It sends the fishing key and looks for a newly visible
   gold interact gear using the calibrated OpenCV matcher from
   **wow-fishing-forever**, or for the red marker if configured above. On the
   first cast, it waits about **1.5 seconds** for
   landing, measures the icon's size, and derives its visual match threshold.
   This first measurement can take several seconds and has a separate **20-second**
   limit. Two nearby matches across three frames confirm the cast. Later casts
   reuse the measured size. Empty frames alone do not trigger another size scan;
   two failed cast attempts request a new measurement on the next attempt.
   If no gear is confirmed within about **4 seconds**, excluding size-measurement
   time, it allows at least **8 seconds from the fishing key press** before
   retrying, plus the configured recast pause. This gives the addon time to apply
   a lure when that key press did not produce a cast. A size-measurement timeout
   also goes through recovery instead of stopping immediately. Three unconfirmed
   attempts still stop the session.
3. **Listen for the splash.** It compares the sound's frequency pattern over
   time against the four reference clips. The matcher also accepts quieter
   splash recordings. Audio continues to be processed during the bobber check.
4. **Reel in and loot.** After a match and the reaction delay, it presses the
   fishing key again, then waits for the configured loot and recast delays.
5. **Clear the old bobber.** Before the next cast, it waits for two frames
   without the last confirmed gear. If the gear stays visible for **4 seconds**,
   it stops with a message so you can check looting. A new bobber can then be
   accepted at the same spot.

The recorder stays open between casts. During a size measurement, a separate
reader keeps processing audio so a splash is retained until visual confirmation,
within the configured no-bite timeout. The visual matcher uses the gear's opaque
pixels, ignores its blended shadow, checks gold colouring, and tracks a small
area after finding it. Its visual threshold is automatic; **Match threshold** in
the settings still controls splash audio only.

The initial measurement is slower than a cached lookup. Very small, dim, or
partly covered gears can still fail, and similar sounds or UI shapes can cause
errors. A match in a screenshot does not establish reliability in live gameplay.

Lure recovery is a timed allowance, not a reading of the addon's lure state.
Normal confirmed casts do not receive this extra wait. If an addon action takes
longer than eight seconds, another attempt may still be unconfirmed; the existing
three-attempt limit prevents endless retries. Pause and Stop interrupt the wait.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| Fishing key | `f` | Same key as the addon's Fishing Key. Single characters and names such as `space` or `f5` are supported |
| Stop after | `0` min | Session fishing-time limit. `0` means unlimited |
| WoW window title | `World of Warcraft` | Exact window title, ignoring case. Required on Windows |
| Take breaks | On | Enable periodic breaks |
| Break every | 20–40 min | Range for scheduling breaks |
| Break length | 1–5 min | Duration of each break |
| Reaction delay | 0.1–0.8 s | Delay after a splash match before pressing the key |
| After a bite | 0.4–1.2 s | Time allowed for looting after reeling in |
| Before recasting | 0.2–0.6 s | Additional pause before the next cast |
| No-bite timeout | 30 s | Time from a cast attempt before retrying when no splash matched |
| Match threshold | `0.66` | Windows splash similarity required to trigger. Higher requires a closer match |
| Confirm bobber before waiting | On | Windows visual confirmation and automatic retry |

Settings are saved to `settings.json` beside the script when you start a session.
A new ZIP folder uses the defaults unless you copy your existing
`settings.json` into it.

**Choose WAV…** overrides the default reference set with one local recording.
Use a 16-bit PCM WAV containing a clean splash, with one or two channels and
a duration of at most five seconds. **Use originals** restores the four defaults.

## Read the status view

| Display | Meaning |
|---|---|
| Attempts | Cast key presses sent. Some attempts may be rejected by the game |
| Bites | Audio detections |
| Timeouts | Splash waits that expired without a match |
| Time | Recorded session fishing time |
| Best splash match `0.58 / 0.66` | Best score this cast, followed by the required threshold |
| Last timeout `0.58 / 0.66` | Best score from the most recent cast that timed out, or “no usable match” if no comparison returned a score. The audio bar shows signal level, which can rise for other sounds too |
| Checking for bobber… | Looking for visual confirmation before the normal splash wait |
| Measuring bobber size… | Automatically finding the gear size and visual threshold; later casts reuse these |
| No bobber yet. Waiting for addon/lure before retry… | Giving the addon time to finish a possible lure application before pressing the fishing key again |
| Waiting for loot… | Applying the **After a bite** delay |
| Preparing next cast… | Applying the **Before recasting** delay |
| Waiting for previous bobber to disappear… | Waiting for the old gear to clear before sending the next cast |

The counters estimate activity from input, audio, and images. They do not
read your inventory or verify the number of fish collected.

## Troubleshooting

| Problem | What to check |
|---|---|
| `No module named 'PIL'` | Pillow is missing. Run `py -m pip install -r requirements.txt`, then launch with `py soundcheck.py` from the same PowerShell window |
| `No module named 'numpy'` or `pynput` | Reinstall requirements using the same Python launcher you use to run the app |
| `No module named 'cv2'` | Reinstall requirements with `py -m pip install -r requirements.txt` to add OpenCV |
| Bobber size scan repeatedly reaches 20 seconds | An unconfirmed attempt now waits and retries. If this keeps happening, try a smaller game window; the initial full scale scan needs more work than a cached lookup |
| Lure application temporarily leaves no bobber | Keep the addon enabled; the app waits until at least eight seconds after the key press before retrying. It preserves the known gear size during the first recovery retry |
| No gold gear found | Keep the gear visible and unobstructed. Try windowed or borderless mode. **Confirm bobber before waiting** can be disabled for audio-only operation |
| Previous bobber still visible | Check that the catch was looted and the old bobber disappeared. Keep **After a bite** at 1.2–2.0 s initially |
| A catch is followed by a rejected cast | A very short loot delay may send the next key before the addon is ready. Restore the default **After a bite** range |
| Waiting for a bite although no bobber went out | Enable the bobber check, or press F9 during the splash wait to retry |
| A splash is audible but the app keeps waiting | Check **Focus Splash Sound**, **Use originals**, and the best-match score. Use calibration mode below to inspect the audio |
| Audio or game process error | Stop and start a new session. Restarting WoW changes its process ID |
| Reference download fails | First use needs access to GitHub. Try again when connected. A custom WAV can replace the splash clips, but the bobber check also needs its gear references |

### Test audio without sending keys

From the project folder:

```powershell
py soundcheck.py --calibrate
```

Focus WoW, cast manually, and watch the audio levels and match scores in the
terminal. Press **Ctrl+C** to exit. Normal mode's best-match display helps
distinguish a low audio score from a key press or looting problem.

### Run without the settings window

```powershell
py soundcheck.py --cli
```

This uses saved settings. Focus WoW and press F8 to start. F8, F9, and F10 retain
their session functions.

## Updating

Close the old app before launching a new copy. Download and extract the
latest ZIP, reinstall its requirements, and run `soundcheck.py` from that folder.
You can copy `settings.json` and `.splash-clips` from your previous folder to
keep your settings and cached references.

## Linux and macOS

These platforms retain the speaker-output volume detector. The Windows
process-audio capture and bobber confirmation are Windows-specific.

- **Linux:** SoundCard uses PulseAudio or a compatible PipeWire setup.
  You may need `python3-tk`. Global hotkeys depend on your display server.
- **macOS:** route game sound through a virtual audio input such as BlackHole.
  Allow the required audio and keyboard permissions.

Install requirements with `python3 -m pip install -r requirements.txt` and
start with `python3 soundcheck.py`. Keep the game focused. **Sensitivity** (default
`4×`) and **Ignore sounds below** (default `0.02`) control the volume detector.
Other apps playing through the captured output can trigger it.

## Credits and limitations

The Windows WASAPI backend and log-mel fingerprint scorer are adapted from
[rsamf/wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever/tree/b1b88a35c9d2446806e1c8e2bbce3db85844f1c2/src/wowfish/audio),
with its MIT licence notices retained in the source. The OpenCV matcher,
opaque-pixel templates, automatic scale calibration, and threshold calculation
are adapted from that version's `vision` modules; their MIT notice is retained
in [`bobber_cv/LICENSE`](bobber_cv/LICENSE). The adapter retains this app's RGB
capture, two-frame cast confirmation, and old-bobber disappearance checks.
The original splash clips and gold gear references are fetched from the same
pinned upstream version.

The frame artwork is included in the `assets` folder. Keep the whole extracted
project folder together when updating.

The app uses OS audio capture, visible game-window images, and simulated key
presses. Frames are processed in memory. Installation and initial reference
downloads require network access.

Automating gameplay can put your game account at risk. Detection has been
tested with reference audio, synthetic scenes, a supplied screenshot, and
a Windows test process. Live WoW behaviour still needs verification.
