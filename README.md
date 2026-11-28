# Phosphorous
 A smart screen capturer

Phosphorous sits in the Windows tray. Press **Ctrl+F2** and it starts watching
your screen with a **local** OCR model (nothing leaves your PC). When it sees a
CBT review page, it saves a screenshot of the whole screen named after the
question number (`Q16.png`, `Q20.png`, ...). The page must show:

* the result tag **`My Answer : CORRECT`** / **`My Answer : INCORRECT`**
* the header **`Question 16 of 35`** (cross-checked against `Review Sequence 16`)

Each save is confirmed by a tiny, silent, semi-transparent blip of the logo in
the bottom-right corner. It makes no sound, shows no Windows notification,
doesn't take focus, and is left out of the screenshots themselves.

## Using it

1. Run `Phosphorous.exe`. The tray icon is grey while idle.
2. Right-click the tray icon, then **Choose save folder…** (if you skip this,
   you'll be asked on first activation).
3. Press **Ctrl+F2**. The tray icon lights up and watching starts.
4. Step through the review questions. Each new question is saved once.
5. Press **Ctrl+F2** again to stop.

**Ctrl+F3 saves a screenshot right now**, named after the question number
(`Q16.png`), whether or not the CORRECT/INCORRECT tag is showing. The screen
is grabbed the instant you press the keys. If no question number is visible,
the screenshot is still saved as `Screenshot <date time>.png`. A second
Ctrl+F3 on the same question makes `Q16 (2).png`, and watching mode won't
re-save a question you've already captured with Ctrl+F3.

Tray menu: toggle watching, capture now, choose/open the save folder, start with
Windows, open the settings file, quit.

### How it decides when to take the photo

* Every ~0.6 s it grabs each monitor. If the picture hasn't changed, it skips
  the work (so CPU stays near idle on a static page).
* The first find runs OCR on the whole screen. After that it re-reads only two
  small regions around the tag and the header, which is fast.
* It saves only after the same question and result are read on 2 frames in a
  row with no visual change, so half-loaded pages and page transitions are
  never saved.
* Each question number is saved once per watching session. If the file already
  exists, it becomes `Q16 (2).png` and nothing is overwritten.

## Settings

`%APPDATA%\Phosphorous\config.json` (tray → *Settings file…*, then restart):

| key | default | meaning |
|---|---|---|
| `hotkey` | `ctrl+f2` | start/stop watching, e.g. `ctrl+shift+f9`, `alt+q` |
| `capture_hotkey` | `ctrl+f3` | screenshot now |
| `manual_filename_template` | `Q{question}` | name for Ctrl+F3 shots, e.g. `Q{question} {status}` |
| `filename_template` | `Q{question}` | fields: `{question}` `{total}` `{status}` |
| `if_exists` | `number` | `number`, `overwrite`, or `skip` |
| `statuses` | `["CORRECT","INCORRECT"]` | which tags trigger a capture |
| `capture` | `monitor` | `monitor` = screen the question is on, `all` = every monitor |
| `toast_size` / `toast_opacity` / `toast_ms` | `18` / `0.35` / `1100` | the popup |
| `scan_interval_s` | `0.6` | how often the screen is checked |

Log file: `%APPDATA%\Phosphorous\phosphorous.log`.

## Logo

The logo is the blue energy orb. `phosphorous/assets/logo_source.png` is the
original, and `logo.png` / `logo.ico` are made from it (black turned
transparent, cropped square). To try another logo without rebuilding, drop a
square PNG at `%APPDATA%\Phosphorous\logo.png` and restart. To bake it into the
exe, run `python tools/make_icon.py path\to\logo.png`, then rebuild.

## Offline & startup

* **Fully offline.** The OCR models ship inside the app and nothing is ever
  downloaded or sent. CI firewall-blocks the exe, confirms the block is real,
  then runs the accuracy gate, the self-test and a full launch with no network.
* **Starts with Windows** (on by default). It adds a per-user startup entry
  (no admin needed) and re-points it on every launch, so moving the folder is
  fine. Starting with Windows turns on the tray app only. Watching still starts
  with Ctrl+F2. To turn it off, untick *Start with Windows* in the tray menu.
* **Unzip first.** If you run the exe straight from inside the zip, Windows
  runs a temporary copy, so Phosphorous won't register that copy for startup.
  Put the `Phosphorous` folder somewhere permanent, e.g.
  `%LOCALAPPDATA%\Programs\Phosphorous`.

## The model and accuracy

Recognition uses PP-OCRv4 (text detection and recognition) running on ONNX
Runtime on the CPU. Those are pretrained OCR networks. On top of them sits a
rule layer, `phosphorous/detector.py`, tuned on `Sample_Images/` to find the
tag and the question number. It tolerates OCR quirks such as `MyAnsWer:`,
partly covered text, and numbers split across boxes.

`tools/evaluate.py` is the accuracy gate. It checks every labelled sample as-is
and in realistic variants:

* embedded in a 1080p desktop
* 4K at 200% scaling
* rescaled ×0.8 and ×1.5
* JPEG-compressed
* through the fast region-only path

It also runs negatives that must **not** trigger a capture: the tag erased,
the page body only, and an empty desktop.

```
python tools/evaluate.py      ->  Accuracy: 79/79 = 100.0%
```

**If it ever misses a screen:** save that screenshot into `Sample_Images/`, add
it to `Sample_Images/labels.json`, run `python tools/evaluate.py`, and adjust the
rules until it's back at 100%. The build refuses to ship below 100%.

## Building

GitHub Actions (`.github/workflows/build.yml`) does the following on every push
to `main`:

1. runs the tests and the accuracy gate on Windows
2. builds the exe with PyInstaller
3. self-tests the built exe (OCR on the samples, screen grab, popup, tray)
4. uploads `Phosphorous-windows.zip` as a build artifact

Locally on Windows (Python 3.12):

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
# -> dist\Phosphorous\Phosphorous.exe
```

Dev run: `pip install -r requirements-dev.txt`, then `python -m phosphorous`.
Tests: `python -m pytest tests`.
