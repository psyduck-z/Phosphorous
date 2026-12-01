"""Fast tests (no OCR model needed): parsing rules + when-to-capture logic."""

import json
from pathlib import Path

import numpy as np
import pytest

from phosphorus.capture import build_path
from phosphorus.config import Config
from phosphorus.detector import Detection, OcrItem, parse
from phosphorus.hotkey import parse_hotkey
from phosphorus.watcher import Watcher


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


def test_header_merged_with_review_sequence():
    # a small crop reads the two header rows as one line: "...sequence27" + "27of35"
    items = [item("Questic", 386, 6, 58, 18), item("27of35", 455, 0, 133, 35),
             item("lew Sequence 27", 451, 27, 61, 14), item("MyAnswer:INCORRECT", 85, 54)]
    d = parse(items, require_tag=False)
    assert d and d.question == 27 and d.total == 35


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

    def detect(self, img, regions=None, hint=None):
        self.calls.append("roi" if regions else "full")
        s = self.g.screen
        if s.startswith("Q"):
            q = int(s[1:].split("-")[0])
            return Detection(q, 35, "INCORRECT", 0.9, (10, 10, 50, 20), (60, 0, 120, 10))
        return None


def make_watcher(tmp_path, **kw):
    cfg = Config(save_folder=str(tmp_path), full_scan_interval_s=0.0, confirm_scans=2, **kw)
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
    # one whole-screen read; Q4 read once in the small regions; each confirmed by its
    # unchanged pixels instead of a second OCR
    assert det.calls == ["full", "roi"]


def test_no_whole_screen_read_while_the_page_is_loading(tmp_path):
    w, g, det = make_watcher(tmp_path)
    assert run(w, g, ["Q3", "Q3"]) == ["Q3.png"]
    det.calls.clear()
    # a blank frame, then a page still drawing, then the page: no full read on the
    # moving frames, and the regions from Q3 aren't forgotten
    assert run(w, g, ["blank", "Q4-a", "Q4", "Q4"]) == ["Q4.png"]
    assert "full" not in det.calls


def test_new_layout_is_read_once_the_screen_is_still(tmp_path):
    w, g, det = make_watcher(tmp_path)
    run(w, g, ["Q3", "Q3"])
    g_det = det.detect
    det.detect = lambda img, regions=None, hint=None: (
        None if regions else g_det(img, None, hint))  # Q9's header is somewhere else
    assert run(w, g, ["Q9", "Q9"]) == ["Q9.png"]


def test_inactive_does_nothing(tmp_path):
    w, g, det = make_watcher(tmp_path)
    w.deactivate()
    assert run(w, g, ["Q3", "Q3"]) == [] and det.calls == []


def test_restarting_watching_makes_no_duplicates(tmp_path):
    w, g, _ = make_watcher(tmp_path)
    assert run(w, g, ["Q3", "Q3"]) == ["Q3.png"]
    w.activate(tmp_path)  # Ctrl+F2 off/on, or the app restarted
    assert run(w, g, ["desktop", "Q3", "Q3", "Q4", "Q4"]) == ["Q4.png"]
    assert sorted(p.name for p in tmp_path.glob("*.png")) == ["Q3.png", "Q4.png"]


def test_keep_every_copy_is_still_possible(tmp_path):
    w, g, _ = make_watcher(tmp_path, if_exists="number")
    assert run(w, g, ["Q3", "Q3"]) == ["Q3.png"]
    w.activate(tmp_path)
    assert run(w, g, ["Q3", "Q3"]) == ["Q3 (2).png"]


# ---- manual capture (Ctrl+F3) ----------------------------------------------

def test_manual_parse_without_tag():
    items = [item("Question 7 of 35", 400, 5), item("Review Sequence 7", 410, 30)]
    assert parse(items) is None  # watching mode needs the tag
    d = parse(items, require_tag=False)
    assert d.question == 7 and d.status == ""


def test_manual_parse_keeps_status_when_visible():
    d = parse([item("Question 7 of 35", 400, 5), item("My Answer : CORRECT", 90, 60)],
              {"INCORRECT"}, require_tag=False)
    assert d.question == 7 and d.status == "CORRECT"  # status filter ignored in manual mode


def test_manual_ignores_random_numbers():
    assert parse([item("Add 2 of 3 apples", 100, 100, 120)], require_tag=False) is None


class MultiGrabber:
    def __init__(self, labels):
        self.labels = labels

    def monitors(self):
        return [{"left": i * 100, "top": 0, "width": 100, "height": 50, "label": l}
                for i, l in enumerate(self.labels)]

    def all_monitors(self):
        return {"left": 0, "top": 0, "width": 100 * len(self.labels), "height": 50, "label": "all"}

    def grab(self, mon):
        img = np.zeros((50, 100, 3), np.uint8)
        img[0, 0, 0] = hash(mon["label"]) % 255
        img.flags.writeable = False
        return img


class LabelDetector:
    """Recognises frames by the label baked in by MultiGrabber."""

    def __init__(self, grabber, answers):
        self.map = {hash(l) % 255: a for l, a in answers.items()}

    def detect(self, img, regions=None, require_tag=True, hint=None):
        a = self.map.get(int(img[0, 0, 0]))
        if a is None:
            return None
        q, status = a
        if require_tag and not status:
            return None
        return Detection(q, 35, status, 0.9, None, (0, 0, 10, 10))


def test_capture_now_finds_question_on_second_monitor(tmp_path):
    from phosphorus.manual import capture_now
    g = MultiGrabber(["browser", "exam"])
    det = LabelDetector(g, {"exam": (12, "")})
    r = capture_now(Config(), det, g, tmp_path)
    assert r.path.name == "Q12.png" and r.path.exists()


def test_capture_now_never_drops_a_press(tmp_path):
    from phosphorus.manual import capture_now
    g = MultiGrabber(["desktop"])
    det = LabelDetector(g, {})
    r = capture_now(Config(if_exists="skip"), det, g, tmp_path, now=lambda: 0)
    assert r.detection is None and r.path.name.startswith("Screenshot ") and r.path.exists()
    det = LabelDetector(g, {"desktop": (4, "INCORRECT")})
    a = capture_now(Config(), det, g, tmp_path)
    (tmp_path / "Q4.png").write_bytes(b"old")
    b = capture_now(Config(), det, g, tmp_path)
    # pressed twice on Q4: still one file, holding the newest screen
    assert a.path.name == b.path.name == "Q4.png"
    assert (tmp_path / "Q4.png").read_bytes() != b"old"
    assert sorted(p.name for p in tmp_path.glob("Q4*")) == ["Q4.png"]
    c = capture_now(Config(if_exists="number"), det, g, tmp_path)
    assert c.path.name == "Q4 (2).png"


def test_capture_now_uses_cursor_monitor_when_nothing_found(tmp_path):
    from phosphorus.manual import capture_now, monitor_at
    g = MultiGrabber(["left", "right"])
    assert monitor_at(g.monitors(), (150, 10)) == 1
    r = capture_now(Config(), LabelDetector(g, {}), g, tmp_path, cursor=(150, 10))
    assert r.path.exists()


def test_manual_capture_stops_watcher_duplicate(tmp_path):
    w, g, _ = make_watcher(tmp_path)
    w.mark_saved(16)
    assert run(w, g, ["Q16", "Q16", "Q17", "Q17"]) == ["Q17.png"]


# ---- problems are reported, not swallowed ------------------------------------

def test_failed_save_is_reported_and_retried(tmp_path, monkeypatch):
    import phosphorus.watcher as wmod

    w, g, _ = make_watcher(tmp_path)
    errors = []
    w.on_error = errors.append
    real = wmod.save_png

    def broken(img, path):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(wmod, "save_png", broken)
    assert run(w, g, ["Q7", "Q7"]) == []
    assert errors and "Access is denied" in errors[0]
    monkeypatch.setattr(wmod, "save_png", real)
    # not marked as done: showing the page again saves it
    assert run(w, g, ["desktop", "Q7", "Q7"]) == ["Q7.png"]


def test_manual_capture_reports_save_errors(tmp_path, monkeypatch):
    import phosphorus.manual as mmod
    from phosphorus.manual import ManualCapturer

    g = MultiGrabber(["exam"])
    errors, done = [], []
    mc = ManualCapturer(Config(), LabelDetector(g, {"exam": (3, "")}), lambda: g,
                        on_done=done.append, on_error=errors.append)
    monkeypatch.setattr(mmod, "save_png", lambda img, p: (_ for _ in ()).throw(OSError(28, "No space")))
    mc.start()
    mc.request(tmp_path)
    mc.stop()
    mc.join(5)
    assert done == [] and errors and "No space" in errors[0]


def test_hotkey_errors_are_collected():
    from phosphorus.hotkey import HotkeyListener

    seen = []
    h = HotkeyListener([], on_error=seen.append)
    h.on_error("Ctrl+F2 is already used by another program")
    assert h.errors == seen == ["Ctrl+F2 is already used by another program"]


def test_faint_popup_defaults_are_upgraded_once(tmp_path, monkeypatch):
    import json

    import phosphorus.config as cmod

    monkeypatch.setattr(cmod, "data_dir", lambda: tmp_path)
    (tmp_path / "config.json").write_text(json.dumps(
        {"version": 2, "toast_size": 18, "toast_opacity": 0.35, "toast_ms": 1100}))
    c = cmod.Config.load()
    assert (c.toast_size, c.toast_opacity, c.toast_ms) == cmod.NEW_TOAST and c.version == 7
    assert c.if_exists == "skip"  # old "number" default made duplicates
    assert (c.hotkey, c.capture_hotkey, c.toast_corner) == ("ctrl x3", "ctrl+shift x3", "left")
    # a size the user picked themselves is kept
    (tmp_path / "config.json").write_text(json.dumps(
        {"version": 2, "toast_size": 22, "toast_opacity": 0.35, "toast_ms": 1100}))
    assert cmod.Config.load().toast_size == 22


def test_old_shortcuts_become_taps_but_custom_ones_stay(tmp_path, monkeypatch):
    import json

    import phosphorus.config as cmod

    monkeypatch.setattr(cmod, "data_dir", lambda: tmp_path)
    (tmp_path / "config.json").write_text(json.dumps(
        {"version": 4, "hotkey": "ctrl+f2", "capture_hotkey": "alt+f9", "toast_corner": "right"}))
    c = cmod.Config.load()
    assert (c.hotkey, c.capture_hotkey, c.toast_corner) == ("ctrl x3", "alt+f9", "left")
    c.toast_corner = "right"
    c.save()
    assert cmod.Config.load().toast_corner == "right"  # migrated once only


def test_settings_move_over_from_the_old_name(tmp_path, monkeypatch):
    import phosphorus.config as cmod

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(cmod.sys, "platform", "linux")
    old = tmp_path / "Phosphorous"
    old.mkdir()
    (old / "config.json").write_text('{"save_folder": "D:/shots", "version": 6}')
    (old / "logo.png").write_bytes(b"png")
    d = cmod.data_dir()
    assert d == tmp_path / "Phosphorus"
    assert (d / "logo.png").read_bytes() == b"png"
    assert cmod.Config.load().save_folder == "D:/shots"
    (d / "config.json").write_text('{"save_folder": "E:/new", "version": 6}')
    old.mkdir()
    (old / "config.json").write_text('{"save_folder": "D:/shots", "version": 6}')
    assert cmod.Config.load().save_folder == "E:/new"  # only once: never over newer settings


# ---- every question: skipped ones, long ones put off, capture-now logged ---------------------

def test_unanswered_tag_is_a_review_screen():
    for text, status in (("My Answer : NOT ANSWERED", "NOT ANSWERED"),
                         ("MyAnswer:Unanswered", "UNANSWERED")):
        items = [OcrItem(text, 0.95, (10, 60, 200, 74)),
                 OcrItem("Question 7 of 35", 0.95, (300, 10, 420, 26))]
        d = parse(items, set(Config().statuses))
        assert d is not None and (d.question, d.status) == (7, status)


def test_skipped_questions_are_watched_after_an_update(tmp_path, monkeypatch):
    import phosphorus.config as cmod

    monkeypatch.setattr(cmod, "data_dir", lambda: tmp_path)
    (tmp_path / "config.json").write_text(json.dumps(
        {"version": 6, "statuses": ["CORRECT", "INCORRECT"]}))
    assert "NOT ANSWERED" in Config.load().statuses
    (tmp_path / "config.json").write_text(json.dumps({"version": 6, "statuses": ["INCORRECT"]}))
    assert Config.load().statuses == ["INCORRECT"]  # a choice of your own stays


def test_long_question_put_off_is_finished_when_it_is_back(tmp_path):
    from phosphorus.watcher import Watcher

    class Pager:
        enabled = False
        answers = [None, None]  # mouse in use twice, then free

        def full_page(self, grabber, mon, frame, det):
            if self.answers:
                return self.answers.pop(0)
            return np.zeros((300, 192, 3), np.uint8)  # the whole question, taller

    g = FakeGrabber()
    w = Watcher(Config(save_folder=str(tmp_path), full_scan_interval_s=0.0), FakeDetector(g),
                lambda: g, autopilot=Pager())
    w.grabber = g
    w.activate(tmp_path)
    assert run(w, g, ["Q5", "Q5"]) == ["Q5.png"]
    from PIL import Image
    assert Image.open(tmp_path / "Q5.png").size == (192, 108)  # the screen for now
    run(w, g, ["Q5"] * 6)
    assert Image.open(tmp_path / "Q5.png").size == (192, 300)  # then the whole question


def test_capture_now_fills_in_the_answer(tmp_path):
    from phosphorus.manual import ManualCapturer

    g = MultiGrabber(["exam"])
    logged = []
    m = ManualCapturer(Config(), LabelDetector(g, {"exam": (9, "INCORRECT")}), lambda: g,
                       on_done=lambda r: None,
                       recorder=lambda gr, mon, frame, det, folder: logged.append(
                           (det.question, det.status, frame is not None, mon is not None)))
    m.start()
    m.request(tmp_path)
    m.stop()
    m.join(5)
    assert logged == [(9, "INCORRECT", True, True)]


# ---- headers and tags read in pieces --------------------------------------------------------

def _row(*parts, y=10):
    """OCR pieces side by side on one row: (text, x0, x1)."""
    return [OcrItem(t, 0.95, (x0, y, x1, y + 20)) for t, x0, x1 in parts]


TAG = _row(("My Answer : INCORRECT", 50, 300), y=100)


def test_sequence_found_only_in_the_pieces_doesnt_crash():
    d = parse(_row(("Review Sequence 27", 0, 200), ("27 of", 205, 250)) + TAG)
    assert d is not None and d.question == 27


def test_header_cut_by_the_cursor_next_to_the_sequence():
    d = parse(_row(("Question 1", 0, 100), ("1 of 35", 105, 170),
                   ("Review Sequence 11", 200, 380)) + TAG)
    assert (d.question, d.total) == (11, 35)


def test_sequence_digits_dont_run_into_the_next_piece():
    d = parse(_row(("Review Sequence 27", 0, 200), ("2", 205, 215)) + TAG)
    assert d.question == 27


def test_tag_with_a_word_right_after_it():
    d = parse(_row(("Question 5 of 35", 0, 200)) +
              _row(("My Answer : INCORRECT", 50, 300), ("Flag", 310, 350), y=100))
    assert (d.question, d.status) == (5, "INCORRECT")


def test_show_answer_beside_the_word_correct_is_not_a_tag():
    assert parse(_row(("Question 5 of 35", 0, 200)) +
                 _row(("Show Answer", 50, 200), ("Correct", 210, 280), y=100)) is None


# ---- tap shortcuts --------------------------------------------------------------------------

def _taps(det, vk, n, t):
    hits = []
    for _ in range(n):
        det.key(vk, True, t)
        hits.append(det.key(vk, False, t + 0.05))
        t += 0.2
    return hits, t


def test_taps_still_work_after_the_lock_screen_ate_a_key_up():
    from phosphorus.hotkey import TapDetector, parse_spec

    det = TapDetector([parse_spec("ctrl x3")])
    det.key(0x5B, True, 0.0)  # Win down, L... and Win's key-up happens on the lock screen
    det.key(0x4C, True, 0.1)
    hits, _ = _taps(det, 0xA2, 3, 60.0)  # back at the desktop a minute later
    assert hits[-1] == parse_spec("ctrl x3")


def test_holding_a_key_is_still_not_a_tap():
    from phosphorus.hotkey import TapDetector, parse_spec

    det = TapDetector([parse_spec("ctrl x3")])
    hits, t = _taps(det, 0xA2, 2, 0.0)
    for i in range(80):  # held for 8 s: the keyboard repeats key-downs
        det.key(0xA2, True, t + i * 0.1)
    assert det.key(0xA2, False, t + 8.0) is None


def test_two_tap_shortcuts_on_the_same_keys_clash():
    from phosphorus.hotkey import clash

    assert clash("ctrl x3", "ctrl x2") and clash("ctrl+shift x3", "shift+ctrl x2")
    assert not clash("ctrl x3", "ctrl+shift x3") and not clash("ctrl x3", "ctrl+f2")


def test_odd_file_name_templates_fall_back(tmp_path):
    for t in ("{question.x}", "{question[0]}", "{status[0]}"):
        assert build_path(tmp_path, t, "skip", question=4, total=9, status="").name == "Q4.png"


def test_damaged_config_is_kept_aside_and_saves_are_whole(tmp_path, monkeypatch):
    import phosphorus.config as cmod

    monkeypatch.setattr(cmod, "data_dir", lambda: tmp_path)
    (tmp_path / "config.json").write_text('{"save_folder": "D:/Exams", "hotk')  # cut off
    c = cmod.Config.load()
    assert c.save_folder == "" and (tmp_path / "config (unreadable).json").exists()
    c.save_folder = "D:/Exams"
    c.save()
    assert json.loads((tmp_path / "config.json").read_text())["save_folder"] == "D:/Exams"
    assert not list(tmp_path.glob("*.tmp"))
