"""Accuracy harness for the Phosphorous detector.

Runs the local OCR detector over every labelled image in Sample_Images (your
real screenshots, kept local) and tests/fixtures/pages (synthetic, public) plus a
set of realistic variants (desktop-sized canvas, 4K/200% DPI, rescaled,
JPEG-compressed, region-only fast path) and negatives that must NOT trigger a
capture (tag erased, empty desktop, page body without header/tag).

    python tools/evaluate.py                 # Sample_Images (if present) + synthetic pages
    python tools/evaluate.py path/to/images  # any folder with labels.json

Add new screenshots + entries to labels.json whenever the app misses a screen;
the run must stay at 100% before shipping a change.
Exit code is non-zero if anything is wrong.
"""

from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from phosphorous.detector import Detector  # noqa: E402


def canvas(img: Image.Image, w: int, h: int, at: tuple[int, int]) -> Image.Image:
    c = Image.new("RGB", (w, h), (32, 32, 36))
    d = ImageDraw.Draw(c)
    d.rectangle([0, h - 48, w, h], fill=(20, 20, 24))  # fake taskbar
    c.paste(img, at)
    return c


def rescale(img: Image.Image, f: float) -> Image.Image:
    return img.resize((int(img.width * f), int(img.height * f)), Image.LANCZOS)


def jpeg(img: Image.Image, q: int) -> Image.Image:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=q)
    return Image.open(io.BytesIO(buf.getvalue())).convert("RGB")


def variants(img: Image.Image):
    yield "original", img
    yield "scale_0.8", rescale(img, 0.8)
    yield "scale_1.5", rescale(img, 1.5)
    yield "desktop_1080p", canvas(img, 1920, 1080, (180, 90))
    yield "desktop_4k_200%", canvas(rescale(img, 2.0), 3840, 2160, (300, 120))
    yield "jpeg_q60", jpeg(img, 60)


def main() -> int:
    if len(sys.argv) > 1:
        folders = [Path(a) for a in sys.argv[1:]]
    else:  # real screenshots (local only, git-ignored) + synthetic pages (public)
        folders = [f for f in (ROOT / "Sample_Images", ROOT / "tests" / "fixtures" / "pages")
                   if (f / "labels.json").exists()]
    det = Detector()
    det.warm_up()

    total = ok = 0
    failures: list[str] = []
    timings: list[float] = []

    def check(name: str, arr: np.ndarray, expect: dict | None, region=None, manual=False):
        nonlocal total, ok
        total += 1
        t = time.perf_counter()
        got = det.detect(arr, region, require_tag=not manual)
        timings.append(time.perf_counter() - t)
        if expect is None:
            good = got is None
            desc = "no capture" if good else f"FALSE HIT Q{got.question} {got.status}"
        else:
            good = (got is not None and got.question == expect["question"]
                    and (expect["status"] is None or got.status == expect["status"]))
            desc = "MISS" if got is None else f"Q{got.question} of {got.total} {got.status or '(no tag)'} ({got.confidence:.2f})"
        ok += good
        print(f"  [{'PASS' if good else 'FAIL'}] {name:<34} {desc}  {timings[-1]:.2f}s")
        if not good:
            failures.append(name)
        return got

    cases = [(f, f.name + "/" + n, e) for f in folders
             for n, e in json.loads((f / "labels.json").read_text()).items()]
    for folder, fname, expect in cases:
        img = Image.open(folder / fname.split("/", 1)[1]).convert("RGB")
        print(f"{fname}  (expect Q{expect['question']} {expect['status'] or 'no tag'})")
        # status null = page without the result tag (test still running):
        # watching mode must ignore it, Ctrl+F3 must still read the number.
        watch_expect = expect if expect["status"] else None
        base = None
        for vname, v in variants(img):
            arr = np.asarray(v)
            got = check(f"{fname}:{vname}", arr, watch_expect)
            if vname == "original":
                base = got
            if vname == "desktop_1080p" and got is not None:
                rois = got.rois(arr.shape[1], arr.shape[0])
                check(f"{fname}:desktop_1080p:roi_fastpath", arr, watch_expect, region=rois)

        # negatives (watching mode) --------------------------------------
        erased = None
        if base is not None and base.tag_box:
            erased = img.copy()
            x0, y0, x1, y1 = base.tag_box
            ImageDraw.Draw(erased).rectangle([x0 - 4, y0 - 4, x1 + 4, y1 + 4], fill=(255, 255, 255))
            check(f"{fname}:NEG_tag_erased", np.asarray(erased), None)
        body = img.crop((0, int(img.height * 0.3), img.width, img.height))
        check(f"{fname}:NEG_body_only", np.asarray(body), None)

        # manual Ctrl+F3 mode: question number without needing the tag ----
        q_only = {"question": expect["question"], "status": None}
        check(f"{fname}:MANUAL_original", np.asarray(img), q_only, manual=True)
        check(f"{fname}:MANUAL_desktop_1080p", np.asarray(canvas(img, 1920, 1080, (180, 90))),
              q_only, manual=True)
        if erased is not None and expect["status"]:
            check(f"{fname}:MANUAL_no_tag_on_screen", np.asarray(erased), q_only, manual=True)
        check(f"{fname}:MANUAL_NEG_body_only", np.asarray(body), None, manual=True)

    print("Empty desktop")
    check("NEG_empty_desktop", np.asarray(canvas(Image.new("RGB", (10, 10)), 1920, 1080, (0, 0))), None)

    acc = 100.0 * ok / total
    print(f"\nAccuracy: {ok}/{total} = {acc:.1f}%   "
          f"(median {sorted(timings)[len(timings)//2]:.2f}s per frame)")
    if failures:
        print("Failures:\n  " + "\n  ".join(failures))
    return 0 if ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
