"""Fast tests (no OCR model needed): parsing rules + when-to-capture logic."""

from pathlib import Path

import numpy as np
import pytest

from phosphorous.capture import build_path
from phosphorous.config import Config
from phosphorous.detector import Detection, OcrItem, parse
from phosphorous.hotkey import parse_hotkey
from phosphorous.watcher import Watcher


def item(text, x, y, w=160, h=20, conf=0.95):
    return OcrItem(text, conf, (x, y, x + w, y + h))


# ---- parsing --------------------------------------------------------------

@pytest.mark.parametrize("tag,status", [
    ("My Answer : INCORRECT", "INCORRECT"),
    ("MyAnsWer:INCORRECT", "INCORRECT"),
    ("My Answer:CORRECT", "CORRECT"),
    ("yAnsWer:INCORRECT", "INCORRECT"),
])
def test_tag_variants(tag, status):
    d = parse([item("Question 16 of 35", 400, 5), item(tag, 90, 60)])
    assert d and d.question == 16 and d.total == 35 and d.status == status


def test_split_boxes_on_one_line():
    d = parse([item("Question", 380, 5, 70), item("21 of 35", 455, 5, 80),
               item("My Answer :", 90, 60, 80), item("INCORRECT", 175, 60, 80)])
    assert d and d.question == 21 and d.status == "INCORRECT"


def test_no_tag_no_capture():
    assert parse([item("Question 16 of 35", 400, 5), item("Show Answer", 850, 590)]) is None


def test_show_answer_is_not_a_tag():
    assert parse([item("Question 16 of 35", 400, 5),
                  item("Show Answer correct", 850, 590)]) is None


def test_sentence_numbers_do_not_win():
    d = parse([item("she pours out enough paint to fall by 2 of 3 equal parts", 300, 160, 400),
               item("Question 20 of 35", 660, 5), item("My Answer : INCORRECT", 310, 70)])
    assert d.question == 20


def test_truncated_total_needs_question_word():
    d = parse([item("Questid n 35 of3", 387, 13), item("yAnsWer:INCORRECT", 92, 68)])
    assert d and d.question == 35 and d.total is None
    assert parse([item("35 of3", 387, 13), item("yAnsWer:INCORRECT", 92, 68)]) is None


def test_review_sequence_fallback():
    d = parse([item("Review Sequence 27", 450, 27), item("My Answer : INCORRECT", 86, 56)])
    assert d and d.question == 27


def test_status_filter():
    items = [item("Question 3 of 35", 400, 5), item("My Answer : CORRECT", 90, 60)]
    assert parse(items, {"INCORRECT"}) is None


def test_low_confidence_ignored():
    assert parse([item("Question 3 of 35", 400, 5),
                  item("My Answer : CORRECT", 90, 60, conf=0.2)]) is None


# ---- misc -----------------------------------------------------------------

def test_hotkey_parse():
    assert parse_hotkey("ctrl+f2") == (0x2, 0x71)
    assert parse_hotkey("Ctrl + Shift + P") == (0x6, ord("P"))
    with pytest.raises(ValueError):
        parse_hotkey("hyper+f2")


def test_build_path(tmp_path: Path):
    p = build_path(tmp_path, "Q{question}", "number", question=16, total=35, status="INCORRECT")
    assert p.name == "Q16.png"
    p.write_bytes(b"x")
    assert build_path(tmp_path, "Q{question}", "number", question=16, total=35,
                      status="X").name == "Q16 (2).png"
    assert build_path(tmp_path, "Q{question}", "skip", question=16, total=35, status="X") is None
    assert build_path(tmp_path, "Q{question}_{status}", "number", question=1, total=35,
                      status="NOT ANSWERED").name == "Q1_NOT ANSWERED.png"


# ---- watcher: knows WHEN to take the photo ---------------------------------

class FakeGrabber:
    """Plays back a list of screens; each 'screen' is a label."""

    def __init__(self):
        self.screen = "desktop"

    def monitors(self):
        return [{}]

    def grab(self, mon):
        seed = abs(hash(self.screen)) % 2**32
        return np.random.default_rng(seed).integers(0, 255, (108, 192, 3), dtype=np.uint8)


class FakeDetector:
    def __init__(self, grabber):
        self.g = grabber
        self.calls = []

    def warm_up(self):
        pass

    def detect(self, img, regions=None):
        self.calls.append("roi" if regions else "full")
        s = self.g.screen
        if s.startswith("Q"):
            q = int(s[1:].split("-")[0])
            return Detection(q, 35, "INCORRECT", 0.9, (10, 10, 50, 20), (60, 0, 120, 10))
        return None


def make_watcher(tmp_path):
    cfg = Config(save_folder=str(tmp_path), full_scan_interval_s=0.0, confirm_scans=2)
    g = FakeGrabber()
    det = FakeDetector(g)
    w = Watcher(cfg, det, lambda: g)
    w.grabber = g
    w.activate(tmp_path)
    return w, g, det


def run(w, g, screens):
    saved = []
    for s in screens:
        g.screen = s
        saved += [e.path.name for e in w.tick()]
    return saved


def test_captures_each_question_once(tmp_path):
    w, g, det = make_watcher(tmp_path)
    saved = run(w, g, ["desktop", "Q16", "Q16", "Q16", "Q16", "Q20", "Q20", "Q20",
                       "desktop", "Q16", "Q16", "Q21", "Q21"])
    assert saved == ["Q16.png", "Q20.png", "Q21.png"]
    assert sorted(p.name for p in tmp_path.glob("*.png")) == ["Q16.png", "Q20.png", "Q21.png"]


def test_needs_stable_confirmation(tmp_path):
    w, g, _ = make_watcher(tmp_path)
    # Q16 visible only for one frame (e.g. flicking past it) -> not saved
    assert run(w, g, ["Q16", "Q17", "Q17"]) == ["Q17.png"]


def test_unstable_frames_are_not_confirmed(tmp_path):
    w, g, _ = make_watcher(tmp_path)
    # same question detected but the picture keeps changing (still loading/animating)
    assert run(w, g, ["Q5-a", "Q5-b", "Q5-c"]) == []
    assert run(w, g, ["Q5-c"]) == ["Q5.png"]


def test_static_screen_is_not_rescanned(tmp_path):
    w, g, det = make_watcher(tmp_path)
    run(w, g, ["Q3", "Q3"])
    n = len(det.calls)
    run(w, g, ["Q3"] * 10)
    assert len(det.calls) == n  # nothing changed -> no OCR at all


def test_fast_path_used_after_lock(tmp_path):
    w, g, det = make_watcher(tmp_path)
    run(w, g, ["Q3", "Q3", "Q4", "Q4"])
    assert det.calls[0] == "full" and det.calls[1:] == ["roi", "roi", "roi"]


def test_inactive_does_nothing(tmp_path):
    w, g, det = make_watcher(tmp_path)
    w.deactivate()
    assert run(w, g, ["Q3", "Q3"]) == [] and det.calls == []


def test_new_session_resets(tmp_path):
    w, g, _ = make_watcher(tmp_path)
    assert run(w, g, ["Q3", "Q3"]) == ["Q3.png"]
    w.activate(tmp_path)
    assert run(w, g, ["Q3", "Q3"]) == ["Q3 (2).png"]
