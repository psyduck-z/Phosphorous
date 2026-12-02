# Phosphorus
 A smart screen capturer

Phosphorus sits in the Windows tray. **Tap Ctrl three times** and it starts watching
your screen with a **local** OCR model (nothing leaves your PC). When it sees a
CBT review page, it saves a screenshot of the whole screen named after the
question number (`Q16.png`, `Q20.png`, ...). The page must show:

* the result tag **`My Answer : CORRECT`** / **`My Answer : INCORRECT`**
  (or `NOT ANSWERED` for a question you skipped)
* the header **`Question 16 of 35`** (cross-checked against `Review Sequence 16`)

Then it fills in **`Answers.xlsx`** for you: for each wrong answer it clicks
**Show Answer**, sees which option turned blue, writes the right letter down,
and clicks **Hide Answer** to put the page back. You just go from question to
question.

Each save is confirmed by a small, silent, semi-transparent blip of the logo in
the bottom-left corner. It makes no sound, shows no Windows notification,
doesn't take focus, and is left out of the screenshots themselves.

## Install

1. Download **`Phosphorus-Setup.exe`** from the
   [latest release](https://github.com/psyduck-z/Phosphorous/releases/latest).
2. Run it and click **Install**. No admin rights are needed. It installs for
   your user only, into `%LOCALAPPDATA%\Programs\Phosphorus`, and adds
   Phosphorus to the Start menu.
3. The app isn't code-signed, so Windows SmartScreen may warn you the first
   time: click *More info*, then *Run anyway*.

**Had it as "Phosphorous"?** Up to 0.5.3 the name was misspelt. Updating
from inside the app, or running the new Setup, moves everything over by
itself: the new install replaces the old folder, Start menu entry and
start-with-Windows entry, and your settings (save folder, shortcuts) move from
`%APPDATA%\Phosphorous` to `%APPDATA%\Phosphorus`. Your screenshots and
`Answers.xlsx` stay where they are.

Upgrading from an older copy? Just run the new Setup. It closes the running
Phosphorus first, and your settings are kept. If you used the old zip, you
can delete that folder afterwards.

To uninstall: open *Settings → Apps → Installed apps → Phosphorus →
Uninstall*. Your settings in `%APPDATA%\Phosphorus` stay unless you delete
them.

**Portable instead:** `Phosphorus-windows.zip` from the same release works
without installing. Unzip it somewhere permanent, not straight from inside the
zip, and run `Phosphorus.exe`.

## Using it

1. On first run, Settings opens with `Pictures\Phosphorus` suggested as the
   save folder. Change it if you like, then click **Save**. The tray icon is
   grey while idle.
2. Open the first question of the test review, then **tap Ctrl three times**
   (quickly, like a double-click). The tray icon lights up and watching starts.
3. Go through the questions as usual. Each one is saved once and its answer
   goes into `Answers.xlsx` (see below). On a wrong one, wait a moment while
   it shows and hides the answer before moving on.
4. Tap Ctrl three times again to stop. It stops clicking right away. If any
   question of the test (1 to the "of 35") wasn't captured, a small window
   lists them, such as `Not captured yet: Q7, Q19`. Open those with watching on
   and they're added. A question already in the folder or in Answers.xlsx from
   an earlier go counts as captured.

**Tap Ctrl+Shift three times** (hold both, let go, three times) **to save a
screenshot right now**, named after the question number
(`Q16.png`), whether or not the CORRECT/INCORRECT tag is showing. The screen
is grabbed the instant you press the keys. If no question number is visible,
the screenshot is still saved as `Screenshot <date time>.png`.

**One file per question, never duplicates.** If `Q16.png` is already in the
folder, watching mode leaves it alone, even after you restart watching or the
app. Capture-now on Q16 replaces it with the current screen. **Use a separate
folder for each test,** because Q16 of the next test would otherwise count as
already saved. Settings → *Browse…* switches folders quickly.

### Answers.xlsx

After each question's screenshot is saved (always the screenshot first):

1. It reads which option you picked: the blue dot. A is the top option, then
   B, C, ...
2. **Correct:** your answer is the right one, so it's written down as is.
   **Incorrect** or **Not answered:** it clicks **Show Answer**, waits for the page to change, and
   finds the option that turned blue (or, if it's marked another way, such as
   green, a tick or a highlighted row, the one whose row changed). If the
   answer list is too long for the screen, it scrolls down to look, then
   scrolls back up. Then it clicks the same button, now **Hide Answer**, so
   the page is back the way it was. If you already opened the answer
   yourself, it's read as it is and left open.
3. It writes the row in `Answers.xlsx` in the save folder:

   | Question | Result | My answer | Correct answer |
   |---|---|---|---|
   | 15 | Correct | A | A |
   | 16 | Incorrect | C | B |
   | 17 | Not answered | - | D |

   Nothing is left blank: what couldn't be read is written as **`?`**.
   Plain text; the rows of wrong and unanswered questions are filled **bright red**, so they
   stand out when you revise. Question numbers 1-40 are written in from the
   start. If you add your own notes in other columns, they're kept. If Excel has the file open (Excel
   locks it), the answers wait and are written as soon as you close it. The
   red blip and the Settings banner tell you when that happens. If you quit
   Phosphorus before closing Excel, they're kept in
   `Answers (waiting for Excel).xlsx` and merged in (that file then goes) the
   next time Phosphorus writes to that folder.

You're in charge of the page: before each click it checks the same question is
still on screen, and it doesn't click while you're holding a mouse button or
moving the pointer. Watching doesn't stop for that: it waits under a second,
keeps watching, and clicks as soon as you leave the mouse alone (the
screenshot, result and your answer are written straight away). If you move on
before it's done, nothing is clicked on the next question; the one you left is
done when you come back to it. A long question is saved whole the same way.
Capture-now (Ctrl+Shift ×3) fills in Answers.xlsx too.

It only ever clicks the *Show Answer* / *Hide Answer* button, found by reading
its text on screen, never anything else, and it never moves to another
question. Clicks are sent straight to the page's window, so your pointer
doesn't move; only if the page ignores that does it use the real pointer (and
put it back). A correct question isn't
clicked at all, and a question whose answer is already in the sheet isn't
clicked again. If it can't tell which option was marked, it writes **`?`**
instead of guessing, and keeps that screen in `%APPDATA%\Phosphorus\unread\`
so it can be improved. Turn it off in Settings → *On the review page*.

### Long questions

If a question doesn't fit on the screen, the saved picture still has all of
it. Phosphorus only scrolls a pane that shows a **scroll bar** (a question that
fits has none, so it's never scrolled and costs no time). It goes down that pane
a step at a time, works out exactly how far the text moved each time, and
stitches the steps into **one tall picture**: the header on top, the whole
question and answer list, the bottom bar under them. Then it scrolls the pane
back to where it was. The wheel turns are sent straight to the page's window,
like a second mouse: your pointer stays where it is and you keep control (the
real pointer is only used if the page ignores that). Each picture is written
once. Turn it off in Settings → *Capture long questions whole*.

If Windows says a screenshot is "open in COM Surrogate" when you delete it,
that's Explorer making its thumbnail (or the preview pane showing it): wait a
few seconds, or close that Explorer window, and delete again.

**Tray:** left-click opens Settings. Right-click for watching, capture now,
open save folder, Settings, *Update to …* (when an update is available) and
Quit. You can't find the tray icon? Just start Phosphorus again from the
Start menu. The running copy opens its Settings, so you never get two copies.

**If something's wrong,** you get the same tiny blip but **red** instead of
blue. This happens when, for example, the save folder is on a drive that was
unplugged, or another program already uses your shortcut. Hover over the tray
icon or open Settings to see the reason. A question that failed to save isn't
marked as done, so showing it again retries.

### How it decides when to take the photo

* Every ~0.4 s it grabs each monitor. If the picture hasn't changed, it skips
  the work (so CPU stays near idle on a static page).
* Once it knows where the header and the tag are, it re-reads only those two
  small spots, which is fast. If they've moved (a page laid out differently), it
  reads the whole screen, but only once the page has stopped loading. It finds
  where all the text is on a smaller copy of the screen, reads the boxes near
  where the header was first, and stops as soon as it has the header and tag.
* It saves only when the same question and result are on 2 frames in a row
  with no visual change, so half-loaded pages and page transitions are never
  saved. If the header and tag pixels are identical, the second frame doesn't
  need reading again.
* Each question is saved once. If `Q16.png` already exists in the folder,
  for example from capture-now or an earlier run, it's skipped.

## Settings

Left-click the tray icon, or start Phosphorus again, to open Settings. At
the top there's a big **Start / Stop watching** button, the last screenshot
saved (with *Show in folder*), and any problem that needs your attention.
Below that you'll find:

* the save folder and the file name pattern
* both shortcuts: click the box, then either press a combination
  (`Ctrl+F2`) or tap a key a few times (Ctrl Ctrl Ctrl → `Ctrl ×3`)
* *Answers*: fill in Answers.xlsx
* the saved indicator's size, opacity and corner (left or right), with a live
  preview
* Start with Windows
* updates

*Save changes* lights up once you've changed something.

Everything is stored in `%APPDATA%\Phosphorus\config.json` (if it's ever
damaged, it's kept as `config (unreadable).json` and the defaults are used). Some extra keys
are only there:

| key | default | meaning |
|---|---|---|
| `hotkey` | `ctrl x3` | start/stop watching: taps (`ctrl x3`, `shift x2`) or a combination (`ctrl+f2`, `alt+q`) |
| `capture_hotkey` | `ctrl+shift x3` | screenshot now |
| `record_answers` | `true` | fill in Answers.xlsx (also in Settings) |
| `scroll_capture` | `true` | stitch questions taller than the screen into one picture (also in Settings) |
| `sheet_rows` | `40` | question numbers written into Answers.xlsx up front |
| `manual_filename_template` | `Q{question}` | name for capture-now shots, e.g. `Q{question} {status}` |
| `filename_template` | `Q{question}` | fields: `{question}` `{total}` `{status}` |
| `if_exists` | `skip` | `skip`: one file per question (watching skips, capture-now replaces). `overwrite`: both replace. `number`: keep every copy as `Q16 (2).png` |
| `statuses` | `["CORRECT","INCORRECT","NOT ANSWERED","UNANSWERED"]` | which tags trigger a capture |
| `capture` | `monitor` | `monitor` = screen the question is on, `all` = every monitor |
| `toast_size` / `toast_opacity` / `toast_ms` | `30` / `0.7` / `1600` | the popup (also in Settings) |
| `toast_corner` | `left` | `left` or `right` bottom corner |
| `scan_interval_s` | `0.4` | how often the screen is checked |

Log file: `%APPDATA%\Phosphorus\phosphorus.log`.

## Logo

The logo is the blue energy orb. `phosphorus/assets/logo_source.png` is the
original, and `logo.png` / `logo.ico` are made from it (black turned
transparent, cropped square). To try another logo without rebuilding, drop a
square PNG at `%APPDATA%\Phosphorus\logo.png` and restart. To bake it into the
exe, run `python tools/make_icon.py path\to\logo.png`, then rebuild.

## Updates

Phosphorus checks GitHub once a day for a newer release, but only when
you're online. It's silent: if there is one, **Update to x.y.z…** appears in the
tray menu and in Settings → Updates (*Check now* checks immediately).
Installing does the following:

1. downloads the release zip
2. verifies its SHA-256 against the checksum published with the release (if
   that can't be fetched, nothing is installed)
3. closes Phosphorus and swaps in the new files (rolling back if anything
   fails)
4. starts the new version

Your settings live in `%APPDATA%` and are kept. To turn auto-checking off,
untick it in Settings.

If Settings says **Couldn't reach GitHub**, it also says why. School and
office networks often get in the way: the GitHub API's hourly limit is shared
by everyone on the network, or HTTPS is inspected with the network's own
certificate. Phosphorus handles both: it checks certificates the way Windows
and your browser do, and if the API is unavailable it reads the release page
instead. If it still can't, download `Phosphorus-Setup.exe` from the
releases page and run it; your settings are kept.
`Phosphorus.exe --check-update` tries both routes and writes the result to the
log.

**Publishing an update:** bump `__version__` in `phosphorus/__init__.py` and
push to `main`. CI tests and builds it, then publishes release `vX.Y.Z`.

## Offline & startup

* **Fully offline.** The OCR models ship inside the app, and screenshots never
  leave your PC. Watching, capturing, long-question stitching and Answers.xlsx
  need no network at all. The only network use is the optional daily update
  check; with no internet it just notes "offline" in Settings and tries again
  later. Every unit test runs with the network cut off (`tests/conftest.py`),
  and CI firewall-blocks the exe, Python and the installers, confirms the block
  is real, then runs the accuracy gate, the self-test, the hotkeys, the review
  autopilot and the installer with no network.
* **Starts with Windows** (on by default). It adds a per-user startup entry
  (no admin needed) and re-points it on every launch, so moving the folder is
  fine. Starting with Windows turns on the tray app only. Watching still starts
  with your shortcut. To turn it off, untick *Start with Windows* in Settings.
* **Zip users: unzip first.** If you run the exe straight from inside the zip,
  Windows runs a temporary copy, so Phosphorus won't register that copy for
  startup. The installer avoids this.
* `Phosphorus.exe --quit` closes a running copy, which is handy for scripts.

## The model and accuracy

Recognition uses PP-OCRv4 (text detection and recognition) running on ONNX
Runtime on the CPU. Those are pretrained OCR networks. On top of them sits a
rule layer, `phosphorus/detector.py`, tuned on real review screenshots to find
the tag and the question number. It tolerates OCR quirks such as `MyAnsWer:`,
partly covered text, and numbers split across boxes.

`tools/evaluate.py` is the accuracy gate. It uses two sets of pages:

* **`tests/fixtures/pages/`:** synthetic review pages in the same layout,
  with made-up questions and no personal data. These are public and used by CI,
  and one page has no result tag. Regenerate them with
  `python tools/make_synthetic.py`.
* **`Sample_Images/`:** your real screenshots. This folder is git-ignored and
  never pushed. When it exists locally, `evaluate.py` includes it
  automatically.

It checks every page as-is and in realistic variants:

* embedded in a 1080p desktop
* 4K at 200% scaling
* rescaled ×0.8 and ×1.5
* JPEG-compressed
* through the fast region-only path

It also runs negatives that must **not** trigger a capture: the tag erased,
the page body only, and an empty desktop. Capture-now mode is checked separately,
since it has to read the number with or without the tag.

The answer reading (`phosphorus/options.py`) finds the round option buttons
by template matching, keeps the ones lined up in one column, and measures how
blue each one is. `tests/test_autopilot.py` runs the whole Show Answer → read
→ Hide Answer → sheet flow against a simulated review page that reacts to
clicks and scrolling.

```
python tools/evaluate.py      ->  Accuracy: 180/180 = 100.0%   (real + synthetic)
```

**If it ever misses a screen:** save that screenshot into `Sample_Images/` (it
stays local), add it to `Sample_Images/labels.json` (`"status": null` for a
page without the tag), run `python tools/evaluate.py`, and adjust the rules
until it's back at 100%. The build refuses to ship below 100%.

## Building

GitHub Actions (`.github/workflows/build.yml`) does the following on every push
to `main`:

1. runs the unit tests and the accuracy gate on Windows
2. builds the exe with PyInstaller and the installer with Inno Setup
   (`installer/Phosphorus.iss`)
3. firewall-blocks the exe and Python, and proves the block works
4. offline, it runs:
   * the accuracy gate
   * the exe self-test
   * a sign-in style launch
   * real Ctrl ×3 / Ctrl+Shift ×3 taps on synthetic pages
   * a clickable review (Show Answer ↔ Hide Answer) gone through question by
     question, and the resulting Answers.xlsx
   * a self-update file swap
   * the installer: install, a second launch, an upgrade over a running copy,
     `--quit`, and uninstall
5. publishes release `vX.Y.Z` (Setup + zip) when the version is new

Locally on Windows (Python 3.12):

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
# -> dist\Phosphorus\Phosphorus.exe (+ dist\Phosphorus-Setup.exe if Inno Setup 6 is installed)
```

Dev run: `pip install -r requirements-dev.txt`, then `python -m phosphorus`.
Tests: `python -m pytest tests`.
