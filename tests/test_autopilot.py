"""Autopilot against a simulated review page.

The page is drawn like the real one (grey radio discs with a darker rim, a
blue dot on the picked answer, a "Show Answer" button bottom-right) and
reacts to clicks and the mouse wheel. Only OCR is faked: it reports the
buttons that are drawn.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from phosphorus import options as op
from phosphorus.autopilot import Autopilot
from phosphorus.config import Config
from phosphorus.detector import Detection, OcrItem
from phosphorus.sheet import AnswerSheet
from phosphorus.watcher import Watcher

W, H = 1000, 650
PANE_TOP = 110
GAP = 40
BUTTON = (880, 596, 985, 640)
BLUE = (66, 144, 222)
FAINT = (170, 200, 240)
GREEN = (52, 168, 83)
ROW = "row"  # the right answer's row gets a green background and a tick, no dot


def radio(d: ImageDraw.ImageDraw, cx: int, cy: int, r: int = 14, dot=None) -> None:
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(221, 221, 221), outline=(170, 170, 170),
              width=2)
    if dot:
        k = r // 2
        d.ellipse([cx - k, cy - k, cx + k, cy + k], fill=dot)


class Page:
    """One question of the review, as the browser would show it."""

    def __init__(self, q=16, total=35, status="INCORRECT", n=5, mine=2, correct=1, view=None,
                 keep_mine=True, mark=FAINT, has_hide=True, reveal_works=True, revealed=False):
        self.q, self.total, self.status = q, total, status
        self.n, self.mine, self.correct = n, mine, correct
        self.view = view or n  # options visible without scrolling
        self.keep_mine, self.mark = keep_mine, mark
        self.has_hide, self.reveal_works = has_hide, reveal_works
        self.revealed = revealed
        self.scroll = 0

    @property
    def max_scroll(self) -> int:
        return max(0, (self.n - self.view) * GAP)

    def render(self) -> np.ndarray:
        img = Image.new("RGB", (W, H), (255, 255, 255))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, W, 46], fill=(36, 116, 186))
        d.text((420, 15), f"Question {self.q} of {self.total}", fill=(255, 255, 255))
        # each question has its own figure on the left, like the real ones
        d.rectangle([60, 100, 420, 100 + (self.q % 9 + 2) * 30], fill=(200, 220, 190))
        if self.revealed:
            d.text((60, 60), "Correct Answer", fill=(20, 20, 20))
        else:
            d.text((60, 60), f"My Answer : {self.status}", fill=(200, 30, 30))
        # the answer list scrolls inside its pane
        pane_h = self.view * GAP + 10
        tall = Image.new("RGB", (460, self.n * GAP + 20), (255, 255, 255))
        td = ImageDraw.Draw(tall)
        for i in range(self.n):
            cy = 20 + i * GAP
            dot = None
            if i == self.mine and (not self.revealed or self.keep_mine):
                dot = BLUE
            if self.revealed and i == self.correct:
                if self.mark == ROW:
                    td.rectangle([4, cy - 17, 455, cy + 17], fill=(214, 240, 220))
                    td.line([(430, cy), (437, cy + 7), (450, cy - 8)], fill=GREEN, width=3)
                else:
                    dot = self.mark
            radio(td, 22, cy, dot=dot)
            td.text((56, cy - 6), f"Option {i + 1}: {(i * 37 + 11) % 97} widgets", fill=(0, 0, 0))
        img.paste(tall.crop((0, self.scroll, 460, self.scroll + pane_h)), (520, PANE_TOP))
        if self.max_scroll:  # the list is longer than its pane: the browser shows a scroll bar
            full = self.n * GAP + 20
            top = PANE_TOP + round(self.scroll * pane_h / full)
            d.rounded_rectangle([986, top, 993, top + round(pane_h * pane_h / full)], radius=3,
                                fill=(133, 133, 133))
        d.rectangle(BUTTON, fill=(250, 250, 250), outline=(210, 210, 210))
        d.text((BUTTON[0] + 12, BUTTON[1] + 16), self.button() or "", fill=(0, 0, 0))
        return np.asarray(img)

    def button(self) -> str | None:
        if not self.revealed:
            return "Show Answer"
        return "Hide Answer" if self.has_hide else None


class Review:
    """The CBT window: a run of pages, a mouse, a screen and OCR that read it."""

    def __init__(self, pages: list[Page]):
        self.pages = pages
        self.i = 0
        self.clicks: list[tuple[int, int]] = []
        self.scrolls: list[int] = []
        self.t = 0.0
        self.grabs = 0
        self.on_grab = None   # (n) -> None: you doing something between screenshots
        self.on_click = None  # (n) -> None
        self.held = False     # you're holding a mouse button
        self.takes_posted = True  # the window acts on clicks/wheel sent to it (no pointer)
        self.pointer_used = 0     # times the real pointer was moved

    @property
    def page(self) -> Page:
        return self.pages[self.i]

    # mouse
    def click(self, x, y, real=False):
        if real:
            self.pointer_used += 1
        elif not self.takes_posted:
            return "posted"  # sent, but the page ignores it
        self.clicks.append((x, y))
        x0, y0, x1, y1 = BUTTON
        if x0 <= x <= x1 and y0 <= y <= y1:
            p = self.page
            if not p.revealed:
                p.revealed = p.reveal_works
            elif p.has_hide:
                p.revealed = False
        if self.on_click:
            self.on_click(len(self.clicks))
        return "pointer" if real else "posted"

    def busy(self):
        return self.held

    def scroll(self, x, y, notches, real=False):
        if real:
            self.pointer_used += 1
        elif not self.takes_posted:
            return "posted"
        self.scrolls.append(notches)
        p = self.page
        if 520 <= x <= 995 and PANE_TOP <= y <= PANE_TOP + p.view * GAP:
            p.scroll = min(p.max_scroll, max(0, p.scroll - notches * 25))
        return "pointer" if real else "posted"

    # screen
    def monitors(self):
        return [{"left": 0, "top": 0, "width": W, "height": H}]

    def grab(self, mon):
        self.grabs += 1
        if self.on_grab:
            self.on_grab(self.grabs)
        return self.page.render()

    # OCR / detection
    def ocr_items(self, frame, regions):
        items = []
        label = self.page.button()
        if label:
            for x0, y0, x1, y1 in regions:
                if y0 <= BUTTON[1] and BUTTON[3] <= y1:
                    items.append(OcrItem(label, 0.95, (BUTTON[0] + 10, BUTTON[1] + 12,
                                                       BUTTON[0] + 90, BUTTON[1] + 30)))
        return items

    def detect(self, img, regions=None, require_tag=True, hint=None):
        p = self.page
        if p.revealed and require_tag:
            return None  # the tag became "Correct Answer"
        return self.detection()

    def detection(self) -> Detection:
        p = self.page
        return Detection(p.q, p.total, p.status, 0.9, (60, 60, 200, 74), (420, 15, 560, 30))

    def ocr(self, img):
        return []

    def warm_up(self):
        pass

    def sleep(self, s):
        self.t += s

    def clock(self):
        return self.t


def pilot(review: Review, tmp_path: Path, **cfg) -> Autopilot:
    c = Config(save_folder=str(tmp_path), **cfg)
    ap = Autopilot(c, review, review, sleep=review.sleep, clock=review.clock)
    ap._ocr = review.ocr_items
    return ap


def handle(ap: Autopilot, review: Review, tmp_path: Path):
    mon = review.monitors()[0]
    return ap.handle(review, mon, review.grab(mon), review.detection(), tmp_path)


# ---- reading the page ------------------------------------------------------------------

def test_finds_options_and_the_picked_one():
    for mine in range(5):
        img = Page(mine=mine).render()
        opts = op.find_options(img)
        assert len(opts) == 5
        assert op.selected(img, opts) == mine


def test_pick_correct_rules():
    # picked answer stays blue, the right one turns faint blue
    assert op.pick_correct([0, 0.4, 0, 0.1], mine=1, before=[0, 0.4, 0, 0]) == 3
    # nothing changed: can't tell
    assert op.pick_correct([0, 0.4, 0, 0], mine=1, before=[0, 0.4, 0, 0]) is None
    # two new marks: don't guess
    assert op.pick_correct([0.3, 0, 0.3], mine=None, before=[0, 0, 0]) is None


# ---- whole flow ---------------------------------------------------------------------------

@pytest.mark.parametrize("keep_mine,mark", [(True, FAINT), (False, BLUE), (True, BLUE)])
def test_wrong_answer_is_revealed_and_written(tmp_path, keep_mine, mark):
    review = Review([Page(mine=2, correct=4, keep_mine=keep_mine, mark=mark)])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert (out.mine, out.correct, out.revealed, out.hidden) == ("C", "E", True, True)
    row = AnswerSheet(tmp_path).get(16)
    assert (row.result, row.mine, row.correct) == ("Incorrect", "C", "E")
    assert len(review.clicks) == 2  # "Show Answer", then the same button: "Hide Answer"
    assert not review.page.revealed  # page is back the way it was


def test_correct_answer_needs_no_click(tmp_path):
    review = Review([Page(status="CORRECT", mine=0)])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert (out.mine, out.correct, out.revealed) == ("A", "A", False)
    assert review.clicks == []
    assert AnswerSheet(tmp_path).get(16).result == "Correct"


def test_long_answer_list_is_scrolled(tmp_path):
    # 7 options, only 4 fit; the right one (G) is below the fold
    review = Review([Page(n=7, view=4, mine=1, correct=6)])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert out.correct == "G"
    assert review.page.scroll == 0  # scrolled back up afterwards
    assert review.scrolls and sum(review.scrolls) == 0


def test_unreadable_reveal_is_marked_not_guessed(tmp_path, monkeypatch):
    import phosphorus.config as cmod

    monkeypatch.setattr(cmod, "data_dir", lambda: tmp_path / "data")
    (tmp_path / "data").mkdir()
    review = Review([Page(mine=2, correct=2, reveal_works=True)])  # marks nothing new
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert out.correct == "?"
    assert list((tmp_path / "data" / "unread").glob("*.png"))  # kept for a look


def test_no_show_answer_button(tmp_path):
    review = Review([Page()])
    ap = pilot(review, tmp_path)
    ap._ocr = lambda frame, regions: []
    out = handle(ap, review, tmp_path)
    assert out.correct == "?" and "Show Answer" in out.note and review.clicks == []


def test_already_answered_is_not_clicked_again(tmp_path):
    AnswerSheet(tmp_path).record(16, result="Incorrect", mine="C", correct="B")
    review = Review([Page()])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert out.correct == "B" and review.clicks == []


def test_missing_hide_button_is_noted(tmp_path):
    review = Review([Page(has_hide=False, mine=1, correct=3)])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert out.correct == "D" and not out.hidden and "Hide Answer" in out.note
    assert len(review.clicks) == 1


def test_never_clicks_anything_but_show_and_hide(tmp_path):
    review = Review([Page(q=5, status="CORRECT", mine=3), Page(q=6, mine=0, correct=1)])
    ap = pilot(review, tmp_path)
    handle(ap, review, tmp_path)
    assert review.clicks == []  # a correct answer needs no clicking at all
    review.i = 1
    handle(ap, review, tmp_path)
    x0, y0, x1, y1 = BUTTON
    assert len(review.clicks) == 2
    assert all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in review.clicks)
    assert review.page.q == 6  # never moves to another question


def test_switching_off_stops_clicking(tmp_path):
    review = Review([Page()])
    ap = pilot(review, tmp_path)
    ap.alive = lambda: False
    handle(ap, review, tmp_path)
    assert review.clicks == []


def test_locked_sheet_waits_and_is_written_later(tmp_path, monkeypatch):
    import phosphorus.sheet as sh

    real = sh.os.replace
    locked = {"on": True}

    def replace(a, b):
        if locked["on"] and Path(b).name == sh.NAME:
            raise PermissionError(13, "in use")
        return real(a, b)

    monkeypatch.setattr(sh.os, "replace", replace)
    review = Review([Page(mine=2, correct=4)])
    ap = pilot(review, tmp_path)
    out = handle(ap, review, tmp_path)
    assert out.correct == "E" and "Close Answers.xlsx" in out.sheet_error
    assert not (tmp_path / sh.NAME).exists()
    locked["on"] = False
    assert ap.flush() == ""
    assert AnswerSheet(tmp_path).get(16).correct == "E"
    assert ap.flush() is None  # nothing waiting any more


def test_quitting_while_excel_has_the_sheet_keeps_the_answers(tmp_path, monkeypatch):
    import phosphorus.sheet as sh

    real = sh.os.replace
    locked = {"on": False}

    def replace(a, b):
        if locked["on"] and Path(b).name == sh.NAME:
            raise PermissionError(13, "in use")
        return real(a, b)

    monkeypatch.setattr(sh.os, "replace", replace)
    AnswerSheet(tmp_path).record(3, result="Correct", mine="A", correct="A")  # Excel not open yet
    locked["on"] = True
    review = Review([Page(mine=2, correct=4)])
    ap = pilot(review, tmp_path)
    handle(ap, review, tmp_path)
    assert ap.close() == [tmp_path / sh.ASIDE]  # quit with Excel still open: kept aside
    locked["on"] = False  # next time (Excel closed): merged in, and the extra file goes
    later = AnswerSheet(tmp_path)
    assert later.get(16).correct == "E" and later.has_correct(16)
    later.record(17, result="Correct", mine="B", correct="B")
    fresh = AnswerSheet(tmp_path)
    assert [fresh.get(q).correct for q in (3, 16, 17)] == ["A", "E", "B"]
    assert not (tmp_path / sh.ASIDE).exists()


def test_sheet_is_plain_and_tidies_older_sheets(tmp_path):
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    # a sheet the way 0.5.0-0.5.2 wrote it: blue header, bold colours, ✓ / ✗
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Answers"
    for c, t in enumerate(("Question", "Result", "My answer", "Correct answer"), 1):
        ws.cell(1, c, t).fill = PatternFill("solid", fgColor="1F3B73")
        ws.cell(1, c).font = Font(bold=True, color="FFFFFF")
    for q in range(1, 41):
        ws.cell(q + 1, 1, q)
    ws.cell(4, 2, "\u2713").font = Font(bold=True, color="1E8E3E")
    ws.cell(4, 3, "A"), ws.cell(4, 4, "A")
    wb.save(tmp_path / "Answers.xlsx")
    s = AnswerSheet(tmp_path)
    assert s.get(3).result == "Correct"
    s.record(16, result="Incorrect", mine="C", correct="B")
    ws = openpyxl.load_workbook(tmp_path / "Answers.xlsx").active
    assert ws.cell(4, 2).value == "Correct" and ws.cell(17, 2).value == "Incorrect"
    for r in (1, 4, 17):
        for c in range(1, 5):
            cell = ws.cell(r, c)
            assert not cell.font.b, (r, c)
            assert cell.font.color is None or cell.font.color.rgb in (None, "FF000000")
            if r == 17:  # the wrong one: bright red row
                assert cell.fill.fill_type == "solid" and cell.fill.fgColor.rgb.endswith("FF0000")
            else:
                assert cell.fill.fill_type is None, (r, c)


def test_wrong_rows_are_red_and_turn_back_when_fixed(tmp_path):
    import openpyxl

    s = AnswerSheet(tmp_path)
    s.record(5, result="Incorrect", mine="A", correct="C")
    s.record(6, result="Correct", mine="B", correct="B")
    ws = openpyxl.load_workbook(tmp_path / "Answers.xlsx").active
    assert all(ws.cell(6, c).fill.fgColor.rgb.endswith("FF0000") for c in range(1, 5))
    assert all(ws.cell(7, c).fill.fill_type is None for c in range(1, 5))
    ws.cell(6, 6, "my note")  # your own column next to it isn't coloured
    ws.parent.save(tmp_path / "Answers.xlsx")
    AnswerSheet(tmp_path).record(5, result="Correct", mine="C", correct="C")  # redone, right now
    ws = openpyxl.load_workbook(tmp_path / "Answers.xlsx").active
    assert all(ws.cell(6, c).fill.fill_type is None for c in range(1, 5))
    assert ws.cell(6, 6).value == "my note"


def test_sheet_has_question_numbers_and_keeps_your_notes(tmp_path):
    import openpyxl

    s = AnswerSheet(tmp_path)
    s.record(3, result="Correct", mine="A", correct="A")
    wb = openpyxl.load_workbook(tmp_path / "Answers.xlsx")
    ws = wb.active
    assert [ws.cell(1, c).value for c in range(1, 5)] == [
        "Question", "Result", "My answer", "Correct answer"]
    assert [ws.cell(r, 1).value for r in range(2, 42)] == list(range(1, 41))
    ws.cell(4, 6, "revise this one")  # your own note next to Q3
    wb.save(tmp_path / "Answers.xlsx")
    AnswerSheet(tmp_path).record(16, result="Incorrect", mine="C", correct="B")
    ws = openpyxl.load_workbook(tmp_path / "Answers.xlsx").active
    assert ws.cell(4, 6).value == "revise this one"
    assert [ws.cell(17, c).value for c in range(1, 5)] == [16, "Incorrect", "C", "B"]


# ---- watcher: screenshot first, then the autopilot, once per question ------------------------

def test_watcher_saves_then_answers_once_per_question(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4), Page(q=17, status="CORRECT", mine=1),
                     Page(q=18, mine=0, correct=3)])
    cfg = Config(save_folder=str(tmp_path), full_scan_interval_s=0.0, confirm_scans=2)
    ap = Autopilot(cfg, review, review, sleep=review.sleep, clock=review.clock)
    ap._ocr = review.ocr_items
    answers = []
    w = Watcher(cfg, review, lambda: review, autopilot=ap, on_answer=answers.append)
    w.grabber = review
    w.activate(tmp_path)
    saved = []
    for i in range(3):  # you move to the next question; Phosphorus does the rest
        review.i = i
        for _ in range(4):
            saved += [e.path.name for e in w.tick()]
    assert saved == ["Q16.png", "Q17.png", "Q18.png"]
    assert [(a.question, a.correct) for a in answers] == [(16, "E"), (17, "B"), (18, "D")]
    assert len(review.clicks) == 4  # Show + Hide on the two wrong ones, nothing else
    sheet = AnswerSheet(tmp_path)
    assert [sheet.get(q).correct for q in (16, 17, 18)] == ["E", "B", "D"]


# ---- refinements: other marks, answer already open, you moving on -------------------------

@pytest.mark.parametrize("mark", [GREEN, ROW])
def test_answer_marked_some_other_way(tmp_path, mark):
    # not blue: a green dot, or a highlighted row with a tick
    review = Review([Page(mine=0, correct=3, mark=mark)])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert (out.mine, out.correct, out.hidden) == ("A", "D", True)


def test_answer_you_opened_yourself_is_read_and_left_open(tmp_path):
    review = Review([Page(mine=1, correct=4, revealed=True)])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert (out.mine, out.correct) == ("B", "E")
    assert review.clicks == [] and review.page.revealed


def test_moving_on_before_show_answer_clicks_nothing(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4), Page(q=17, mine=0, correct=1)])
    review.on_grab = lambda n: setattr(review, "i", 1) if n == 2 else None
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert out.later and review.clicks == []
    assert not review.pages[1].revealed
    row = AnswerSheet(tmp_path).get(16)
    assert (row.mine, row.correct) == ("C", "?")  # your answer is kept, the right one later (never blank)


def test_moving_on_during_show_answer_doesnt_read_or_hide_the_next_one(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4), Page(q=17, mine=0, correct=1)])
    review.on_click = lambda n: setattr(review, "i", 1)  # you clicked Next at the same time
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert out.retry and out.correct == ""
    assert len(review.clicks) == 1  # no Hide Answer on Q17
    assert not review.pages[1].revealed
    assert AnswerSheet(tmp_path).get(17).correct == ""  # Q17 untouched
    assert AnswerSheet(tmp_path).get(16).correct == "?"  # Q16 to do: "?" until then


def test_moving_on_before_hide_answer(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4), Page(q=17, mine=0, correct=1)])
    after_click = {}

    def grabbed(n):
        if after_click and n == after_click["n"] + 3:  # page shown, read... then you move on
            review.i = 1

    review.on_click = lambda n: after_click.setdefault("n", review.grabs)
    review.on_grab = grabbed
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert out.correct == "E" and not out.hidden and "moved on" in out.note
    assert len(review.clicks) == 1 and not review.pages[1].revealed


def test_no_click_while_you_hold_the_mouse(tmp_path):
    review = Review([Page()])
    review.held = True
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert out.later and not out.retry and review.clicks == [] and "mouse" in out.note


def test_watcher_does_it_when_you_come_back(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4), Page(q=17, status="CORRECT", mine=1)])
    cfg = Config(save_folder=str(tmp_path), full_scan_interval_s=0.0, confirm_scans=2)
    ap = Autopilot(cfg, review, review, sleep=review.sleep, clock=review.clock)
    ap._ocr = review.ocr_items
    w = Watcher(cfg, review, lambda: review, autopilot=ap)
    w.grabber = review
    w.activate(tmp_path)
    review.held = True  # busy with the mouse while Q16 comes up
    for _ in range(3):
        w.tick()
    assert review.clicks == [] and AnswerSheet(tmp_path).get(16).correct == "?"
    review.held = False
    review.i = 1
    for _ in range(3):
        w.tick()
    review.i = 0  # back to Q16
    for _ in range(4):
        w.tick()
    assert AnswerSheet(tmp_path).get(16).correct == "E"
    assert len(review.clicks) == 2
    assert sorted(p.name for p in tmp_path.glob("*.png")) == ["Q16.png", "Q17.png"]


# ---- every question, logged right -------------------------------------------------------------

def _watch(review, tmp_path):
    cfg = Config(save_folder=str(tmp_path), full_scan_interval_s=0.0, confirm_scans=2)
    ap = Autopilot(cfg, review, review, sleep=review.sleep, clock=review.clock)
    ap._ocr = review.ocr_items
    w = Watcher(cfg, review, lambda: review, autopilot=ap)
    w.grabber = review
    w.activate(tmp_path)
    return w


def _red(tmp_path, q):
    from openpyxl import load_workbook

    ws = load_workbook(tmp_path / "Answers.xlsx").active
    row = next(r for r in range(2, ws.max_row + 1) if ws.cell(r, 1).value == q)
    return ws.cell(row, 2).fill.fill_type == "solid"


def test_unanswered_question_is_captured_revealed_and_red(tmp_path):
    review = Review([Page(status="NOT ANSWERED", mine=None, correct=2)])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert (out.mine, out.correct, out.hidden) == ("-", "C", True)
    row = AnswerSheet(tmp_path).get(16)
    assert (row.result, row.mine, row.correct) == ("Not answered", "-", "C")
    assert _red(tmp_path, 16)


def test_unreadable_pick_is_a_question_mark_not_a_blank(tmp_path):
    review = Review([Page(status="CORRECT", mine=None)])
    handle(pilot(review, tmp_path), review, tmp_path)
    row = AnswerSheet(tmp_path).get(16)
    assert (row.result, row.mine, row.correct) == ("Correct", "?", "?")
    assert not _red(tmp_path, 16)


def test_every_question_right_wrong_or_skipped_is_saved_and_logged(tmp_path):
    pages = [Page(q=1, total=4, status="CORRECT", mine=0), Page(q=2, total=4, mine=1, correct=3),
             Page(q=3, total=4, status="NOT ANSWERED", mine=None, correct=0),
             Page(q=4, total=4, status="CORRECT", mine=2)]
    review = Review(pages)
    w = _watch(review, tmp_path)
    saved = []
    for i in range(4):
        review.i = i
        for _ in range(4):
            saved += [e.path.name for e in w.tick()]
    assert saved == ["Q1.png", "Q2.png", "Q3.png", "Q4.png"]
    sheet = AnswerSheet(tmp_path)
    got = [(sheet.get(q).result, sheet.get(q).mine, sheet.get(q).correct) for q in range(1, 5)]
    assert got == [("Correct", "A", "A"), ("Incorrect", "B", "D"),
                   ("Not answered", "-", "A"), ("Correct", "C", "C")]
    assert [_red(tmp_path, q) for q in range(1, 5)] == [False, True, True, False]
    assert w.missing() == (4, [])


def test_questions_not_captured_are_listed(tmp_path):
    review = Review([Page(q=2, total=5, status="CORRECT", mine=0)])
    (tmp_path / "Q4.png").write_bytes(b"from an earlier go")
    w = _watch(review, tmp_path)
    for _ in range(4):
        w.tick()
    assert w.missing() == (5, [1, 3, 5])


def test_using_the_mouse_for_a_long_time_only_puts_the_answer_off(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4)])
    w = _watch(review, tmp_path)
    review.held = True  # e.g. scrolling or dragging the whole time
    for _ in range(30):
        w.tick()
    assert review.clicks == [] and (tmp_path / "Q16.png").exists()
    review.held = False  # you let go, still on Q16: no need to leave and come back
    for _ in range(4):
        w.tick()
    assert AnswerSheet(tmp_path).get(16).correct == "E" and len(review.clicks) == 2


def test_watching_isnt_held_up_while_you_use_the_mouse(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4), Page(q=17, status="CORRECT", mine=1)])
    w = _watch(review, tmp_path)
    review.held = True
    t0 = review.t
    for _ in range(3):
        w.tick()
    assert review.t - t0 <= 1.0  # waited under a second for the mouse, then moved on
    review.i = 1  # you went to the next question meanwhile: it's saved as normal
    for _ in range(3):
        w.tick()
    assert (tmp_path / "Q17.png").exists()


def test_one_misread_total_doesnt_change_the_test_length(tmp_path):
    pages = [Page(q=1, total=5, status="CORRECT", mine=0), Page(q=2, total=85, status="CORRECT",
                                                                  mine=0),  # "of 5" misread
             Page(q=3, total=5, status="CORRECT", mine=1)]
    review = Review(pages)
    w = _watch(review, tmp_path)
    for i in range(3):
        review.i = i
        for _ in range(4):
            w.tick()
    assert w.missing() == (5, [4, 5])
    from openpyxl import load_workbook

    assert load_workbook(tmp_path / "Answers.xlsx").active.max_row == 41  # no rows up to 85


def test_a_pick_read_before_isnt_lost_to_a_bad_read(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4)])
    AnswerSheet(tmp_path).record(16, result="Incorrect", mine="C", correct="?")
    review.pages[0].mine = None  # this time the dot can't be seen (pointer over it)
    handle(pilot(review, tmp_path), review, tmp_path)
    row = AnswerSheet(tmp_path).get(16)
    assert (row.mine, row.correct) == ("C", "E")


def test_long_question_on_a_page_that_never_holds_still_is_kept_plain(tmp_path):
    review = Review([Page(q=16, status="CORRECT", mine=2)])
    w = _watch(review, tmp_path)
    w.cfg.scroll_capture = True
    calls = []

    def never_still(*a, **k):
        calls.append(1)
        w.autopilot.deferred = "page"
        return None

    w.autopilot.full_page = never_still
    for _ in range(60):
        w.tick()
    assert (tmp_path / "Q16.png").exists() and 16 not in w._session.tall
    assert len(calls) == 10  # tried a few times, then left alone


def test_show_and_hide_answer_without_moving_your_pointer(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4)])
    out = handle(pilot(review, tmp_path), review, tmp_path)
    assert (out.correct, out.hidden) == ("E", True) and review.pointer_used == 0


def test_a_page_that_ignores_the_second_mouse_gets_your_pointer_and_its_remembered(tmp_path):
    review = Review([Page(q=16, mine=2, correct=4), Page(q=17, mine=0, correct=3)])
    review.takes_posted = False
    ap = pilot(review, tmp_path)
    out = handle(ap, review, tmp_path)
    assert (out.correct, out.hidden) == ("E", True)
    first = review.pointer_used
    review.i = 1
    t0 = review.t
    out = handle(ap, review, tmp_path)
    assert (out.correct, out.hidden) == ("D", True)
    assert review.pointer_used == first + 2  # straight to the pointer: Show + Hide
    assert review.t - t0 < 3  # no waiting on a click the page ignores


def test_long_answer_list_isnt_scrolled_when_it_all_fits(tmp_path):
    review = Review([Page(n=5, view=5, mine=2, correct=4, mark=(250, 250, 250))])  # unreadable
    handle(pilot(review, tmp_path), review, tmp_path)
    assert review.scrolls == []  # no scroll bar beside the answers: nothing to look for


def test_long_question_is_written_once(tmp_path, monkeypatch):
    import phosphorus.watcher as wmod

    writes = []
    real = wmod.save_png
    monkeypatch.setattr(wmod, "save_png", lambda img, path: writes.append(path) or real(img, path))
    review = Review([Page(q=16, n=9, view=4, status="CORRECT", mine=1)])
    w = _watch(review, tmp_path)
    w.cfg.scroll_capture = True
    for _ in range(4):
        w.tick()
    assert [p.name for p in writes] == ["Q16.png"]  # the tall picture, once (no plain one first)
