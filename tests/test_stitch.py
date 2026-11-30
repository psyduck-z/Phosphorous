"""Long questions: scroll through the panes and stitch one tall screenshot.

A simulated review page: fixed header and bottom bar, a question pane and an
answers pane that scroll on their own (40 px per wheel notch), optionally a
fixed watermark over everything like the real one.
"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw

from phosphorus import stitch
from phosphorus.autopilot import Autopilot
from phosphorus.config import Config
from phosphorus.detector import Detection

W, H = 1000, 650
LEFT = (40, 90, 480, 560)     # question pane on screen
RIGHT = (520, 90, 960, 560)   # answers pane on screen
NOTCH = 40


def content(height: int, seed: int) -> np.ndarray:
    """A pane's full-length content: lines of text, a figure, varied spacing."""
    rng = np.random.default_rng(seed)
    w = LEFT[2] - LEFT[0]
    img = Image.new("RGB", (w, height), (255, 255, 255))
    d = ImageDraw.Draw(img)
    y = 10
    n = 0
    while y < height - 20:
        n += 1
        if n % 7 == 0:
            h = int(rng.integers(40, 90))
            d.rectangle([20, y, 20 + int(rng.integers(80, 300)), y + h],
                        outline=(30, 30, 30), width=2, fill=tuple(int(c) for c in rng.integers(150, 250, 3)))
            d.text((30, y + 8), f"Figure {n}", fill=(0, 0, 0))
            y += h + 14
        else:
            d.text((14, y), f"Line {n}: {int(rng.integers(10, 99999))} " + "word " * int(rng.integers(2, 9)),
                   fill=(0, 0, 0))
            y += int(rng.integers(16, 26))
    return np.asarray(img)


class LongPage:
    def __init__(self, left_h=1500, right_h=None, watermark=False):
        self.left = content(left_h, 1)
        self.right = content(right_h or (RIGHT[3] - RIGHT[1]), 2)
        self.off = {"left": 0, "right": 0}
        self.watermark = watermark
        self.scrolls = []

    def max_off(self, pane):
        tall = self.left if pane == "left" else self.right
        return max(0, tall.shape[0] - (LEFT[3] - LEFT[1]))

    def pane_at(self, x, y):
        for name, (x0, y0, x1, y1) in (("left", LEFT), ("right", RIGHT)):
            if x0 <= x < x1 and y0 <= y < y1:
                return name
        return None

    # mouse
    def scroll(self, x, y, notches):
        self.scrolls.append(notches)
        p = self.pane_at(x, y)
        if p:
            self.off[p] = int(min(self.max_off(p), max(0, self.off[p] - notches * NOTCH)))

    def click(self, x, y):
        raise AssertionError("long-question capture never clicks")

    def render(self) -> np.ndarray:
        img = np.full((H, W, 3), 245, np.uint8)
        img[:46] = (36, 116, 186)  # header
        img[600:] = (225, 232, 245)  # bottom bar
        img[612:630, 880:960] = 250  # Show Answer button
        for name, (x0, y0, x1, y1) in (("left", LEFT), ("right", RIGHT)):
            tall = self.left if name == "left" else self.right
            o = self.off[name]
            img[y0:y1, x0:x1] = tall[o:o + (y1 - y0)]
        img[60:74, 60:200] = (200, 30, 30)  # the result tag
        if self.watermark:  # fixed, faint, over everything
            pil = Image.fromarray(img)
            d = ImageDraw.Draw(pil, "RGBA")
            for yy in range(0, H, 70):
                for xx in range(-50, W, 160):
                    d.text((xx + (yy // 70) * 23 % 160, yy), "4087541 Zechariah", fill=(120, 120, 120, 60))
            img = np.asarray(pil)
        return img

    # screen
    def grab(self, mon):
        return self.render()


def det() -> Detection:
    return Detection(16, 35, "INCORRECT", 0.9, (60, 60, 200, 74), (420, 15, 560, 30))


def capture(page: LongPage):
    t = {"now": 0.0}
    ap = Autopilot(Config(), None, page, sleep=lambda s: t.__setitem__("now", t["now"] + s),
                   clock=lambda: t["now"])
    ap._options = lambda frame: []  # no answer buttons on this page: only the question pane
    frame = page.render()
    return frame, ap.full_page(page, {"left": 0, "top": 0}, frame, det())


def test_short_question_is_left_alone():
    page = LongPage(left_h=LEFT[3] - LEFT[1])
    frame, out = capture(page)
    assert out is frame
    assert page.scrolls == [-stitch_step()]  # one quick look, nothing to undo


def test_long_question_is_stitched_exactly():
    page = LongPage(left_h=1500)
    frame, out = capture(page)
    pane_h = LEFT[3] - LEFT[1]
    assert out.shape == (H + 1500 - pane_h, W, 3)
    x0, y0, x1, _ = LEFT
    assert np.array_equal(out[y0:y0 + 1500, x0:x1], page.left)  # every line, once, in order
    assert np.array_equal(out[:y0], frame[:y0])  # header untouched
    assert np.array_equal(out[-50:], frame[-50:])  # bottom bar moved down, intact
    assert page.off["left"] == 0  # scrolled back to the top (a turn at the very end moved nothing)


def test_with_a_fixed_watermark_over_it():
    page = LongPage(left_h=1300, watermark=True)
    frame, out = capture(page)
    pane_h = LEFT[3] - LEFT[1]
    assert out.shape[0] == H + 1300 - pane_h
    x0, y0, x1, _ = LEFT
    clean = page.left.astype(int)
    diff = np.abs(out[y0:y0 + 1300, x0:x1].astype(int) - clean).mean()
    assert diff < 12  # only the faint watermark differs, no doubled or missing lines
    assert page.off["left"] == 0


def test_both_panes_long():
    page = LongPage(left_h=900, right_h=1400)
    t = {"now": 0.0}
    ap = Autopilot(Config(), None, page, sleep=lambda s: t.__setitem__("now", t["now"] + s),
                   clock=lambda: t["now"])
    from phosphorus.options import Option
    ap._options = lambda frame: [Option(560, 200, 12), Option(560, 300, 12)]
    frame = page.render()
    out = ap.full_page(page, {"left": 0, "top": 0}, frame, det())
    pane_h = LEFT[3] - LEFT[1]
    assert out.shape[0] == H + 1400 - pane_h
    assert np.array_equal(out[RIGHT[1]:RIGHT[1] + 1400, RIGHT[0]:RIGHT[2]], page.right)
    assert np.array_equal(out[LEFT[1]:LEFT[1] + 900, LEFT[0]:LEFT[2]], page.left)
    assert page.off == {"left": 0, "right": 0}


def test_find_shift():
    tall = content(800, 3)
    a, b = tall[0:400], tall[120:520]
    assert stitch.find_shift(a, b) == 120
    assert stitch.find_shift(a, a) == 0
    assert stitch.find_shift(a, np.full_like(a, 255)) is None


def stitch_step():
    from phosphorus.autopilot import PAGE_STEP

    return PAGE_STEP


@pytest.mark.parametrize("on", [True, False])
def test_watcher_saves_the_tall_picture(tmp_path, on):
    from phosphorus.watcher import Watcher

    page = LongPage(left_h=1200)

    class Det:
        def warm_up(self):
            pass

        def detect(self, img, regions=None, require_tag=True, hint=None):
            return det()

    cfg = Config(save_folder=str(tmp_path), full_scan_interval_s=0.0, confirm_scans=2,
                 record_answers=False, scroll_capture=on)
    t = {"now": 0.0}
    ap = Autopilot(cfg, Det(), page, sleep=lambda s: t.__setitem__("now", t["now"] + s),
                   clock=lambda: t["now"])
    ap._options = lambda frame: []
    page.monitors = lambda: [{"left": 0, "top": 0, "width": W, "height": H}]
    w = Watcher(cfg, Det(), lambda: page, autopilot=ap)
    w.grabber = page
    w.activate(tmp_path)
    for _ in range(3):
        w.tick()
    saved = Image.open(tmp_path / "Q16.png")
    assert saved.size == (W, H + 1200 - (LEFT[3] - LEFT[1]) if on else H)
