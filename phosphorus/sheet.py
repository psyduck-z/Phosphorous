"""Answers.xlsx: one row per question, filled in while you review.

    Question | Result | My answer | Correct answer
    1        |        |           |
    ...
    16       | Incorrect |     C     |       B

Plain text; the rows of wrong (and unanswered) questions are bright red. Rows 1-40 are written
up front. Only these four columns are touched; anything else you type in the
workbook is kept. If Excel has the file open (it locks
it), the answers wait in memory and are written as soon as it's closed. Quit
before that and they're kept in "Answers (waiting for Excel).xlsx", which is
merged in (and removed) the next time Phosphorus writes to that folder.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

NAME = "Answers.xlsx"
ASIDE = "Answers (waiting for Excel).xlsx"  # answers kept when quitting while Excel had it open
ROWS = 40
HEAD = ("Question", "Result", "My answer", "Correct answer")
COLS = {"result": 2, "mine": 3, "correct": 4}
RED = "FF0000"  # wrong answers' rows
WRONG = ("Incorrect", "Not answered")
OLD_RESULT = {"✓": "Correct", "✗": "Incorrect"}  # what 0.5.0-0.5.2 wrote


@dataclass
class Row:
    result: str = ""   # "Correct" / "Incorrect" / "Not answered"
    mine: str = ""     # A-E, "-" when not answered, "?" when it couldn't be read
    correct: str = ""  # A-E, or "?" when it couldn't be read


class AnswerSheet:
    def __init__(self, folder: Path, rows: int = ROWS):
        self.path = Path(folder) / NAME
        self.rows = rows
        self._pending: dict[int, dict[str, str]] = {}
        self._known: dict[int, Row] | None = None
        self.error = ""  # last write problem, "" when everything is on disk
        self._aside: bool | None = None  # answers from an earlier quit: None = not looked yet

    # ---- reading ----------------------------------------------------------------
    def _load_known(self) -> dict[int, Row]:
        self._adopt_aside()
        if self._known is None:
            try:
                self._known = _rows(self.path)
            except PermissionError:  # locked right now: look again next time
                log.warning("Can't read %s yet (locked)", self.path)
                return {}
            except Exception:
                log.exception("Could not read %s", self.path)
                self._known = {}
        return self._known

    def _adopt_aside(self) -> None:
        """Answers kept aside when Phosphorus quit while Excel had the sheet: written next."""
        if self._aside is not None:
            return
        aside = self.path.with_name(ASIDE)
        try:
            rows = _rows(aside)
        except Exception:
            log.exception("Could not read %s", aside)
            return  # tried again next time
        self._aside = aside.exists()
        rows = {q: r for q, r in rows.items() if any(vars(r).values())}
        for q, row in rows.items():
            mine = self._pending.setdefault(q, {})
            for k, v in vars(row).items():
                if v:
                    mine.setdefault(k, v)  # what was just read wins over the older kept one
        if rows:
            log.info("Merging %d answer(s) kept in %s", len(rows), aside)

    def save_aside(self) -> Path | None:
        """Quitting with answers still waiting for Excel: keep them in a file of their own."""
        if not self._pending:
            return None
        other = AnswerSheet(self.path.parent, self.rows)
        other.path = self.path.with_name(ASIDE)
        other._aside = False
        other._pending = {q: dict(v) for q, v in self._pending.items()}
        if not other.flush():
            log.error("Could not keep the waiting answers: %s", other.error)
            return None
        log.warning("%d answer(s) kept in %s (Excel had %s open)", len(self._pending),
                    other.path, NAME)
        return other.path

    def get(self, q: int) -> Row:
        row = Row(**vars(self._load_known().get(q, Row())))
        for k, v in self._pending.get(q, {}).items():
            setattr(row, k, v)
        return row

    def has_correct(self, q: int) -> bool:
        c = self.get(q).correct
        return bool(c) and c != "?"

    # ---- writing ----------------------------------------------------------------
    def record(self, q: int, **values: str) -> bool:
        """Set some of result/mine/correct for question q. True once it's on disk."""
        vals = {k: v for k, v in values.items() if k in COLS and v is not None}
        if not vals:
            return True
        self._pending.setdefault(q, {}).update(vals)
        return self.flush()

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def flush(self) -> bool:
        self._adopt_aside()
        if not self._pending:
            return True
        try:
            self._write()
        except PermissionError:
            self.error = f"Close {NAME} in Excel so Phosphorus can fill it in"
            log.warning("%s is locked (open in Excel?); %d answer(s) waiting",
                        self.path, len(self._pending))
            return False
        except OSError as e:
            self.error = f"Can't write {NAME}: {e.strerror or e}"
            log.error("Could not write %s: %s", self.path, e)
            return False
        known = self._load_known()
        for q, vals in self._pending.items():
            row = known.setdefault(q, Row())
            for k, v in vals.items():
                setattr(row, k, v)
        self._pending.clear()
        self.error = ""
        if self._aside:  # its answers are in the sheet now
            self.path.with_name(ASIDE).unlink(missing_ok=True)
            self._aside = False
        return True

    def _write(self) -> None:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill

        plain = dict(font=Font(), fill=PatternFill(), alignment=Alignment())

        wb = None
        if self.path.exists():
            try:
                wb = _open(self.path)
            except OSError:  # locked, still syncing (OneDrive), drive gone: not now, later
                raise
            except Exception:  # not a workbook any more: keep it, start a fresh one
                log.exception("%s is unreadable; starting a new one", self.path)
                bad = self.path.with_name(f"{self.path.stem} (unreadable).xlsx")
                n = 2
                while bad.exists():  # never over an earlier one
                    bad = self.path.with_name(f"{self.path.stem} (unreadable {n}).xlsx")
                    n += 1
                os.replace(self.path, bad)
                wb = None
        if wb is None:
            wb = Workbook()
            ws = wb.active
            ws.title = "Answers"
            for c, text in enumerate(HEAD, start=1):
                ws.cell(1, c, text)
            for col, width in zip("ABCD", (10, 10, 11, 15)):
                ws.column_dimensions[col].width = width
        ws = _sheet(wb)
        # older versions used a coloured header, bold colours and ✓/✗: tidy that once
        legacy = ws.cell(1, 1).value == HEAD[0] and ws.cell(1, 1).fill.fill_type is not None
        if legacy:
            for c in range(1, len(HEAD) + 1):
                _style(ws.cell(1, c), plain)

        rows = {}
        for r in range(2, ws.max_row + 1):
            q = ws.cell(r, 1).value
            if isinstance(q, (int, float)):
                rows[int(q)] = r
        need = max([self.rows, *self._pending]) if self._pending else self.rows
        for q in range(1, need + 1):  # question numbers written up front
            if q not in rows:
                r = 1 + q if ws.cell(1 + q, 1).value in (None, "") else ws.max_row + 1
                ws.cell(r, 1, q)
                rows[q] = r
        for r in rows.values() if legacy else ():
            res = ws.cell(r, COLS["result"])
            if res.value in OLD_RESULT:
                res.value = OLD_RESULT[res.value]
            for c in range(1, len(HEAD) + 1):
                _style(ws.cell(r, c), plain)
        for q, vals in self._pending.items():
            for k, v in vals.items():
                ws.cell(rows[q], COLS[k], v)
        red = PatternFill("solid", fgColor=RED)
        for r in rows.values():  # wrong answers: the row in bright red
            wrong = ws.cell(r, COLS["result"]).value in WRONG
            for c in range(1, len(HEAD) + 1):
                cell = ws.cell(r, c)
                ours = cell.fill.fill_type == "solid" and str(cell.fill.fgColor.rgb)[-6:] == RED
                if wrong and not ours:
                    cell.fill = red
                elif not wrong and ours:  # fixed since (or re-recorded): not red any more
                    cell.fill = PatternFill()

        tmp = self.path.with_name(f"~{self.path.stem}.tmp.xlsx")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(tmp)
        try:
            os.replace(tmp, self.path)  # Excel holding the file -> PermissionError
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)


def _rows(path: Path) -> dict[int, Row]:
    """The answers in a sheet ({} if there's no file)."""
    out: dict[int, Row] = {}
    if not path.exists():
        return out
    wb = _open(path)
    try:
        ws = _sheet(wb)
        for r in range(2, ws.max_row + 1):
            q = ws.cell(r, 1).value
            if isinstance(q, (int, float)) and q >= 1:
                vals = {k: str(ws.cell(r, c).value or "").strip() for k, c in COLS.items()}
                vals["result"] = OLD_RESULT.get(vals["result"], vals["result"])
                out[int(q)] = Row(**vals)
    finally:
        wb.close()
    return out


def _style(cell, plain: dict) -> None:
    for k, v in plain.items():
        setattr(cell, k, v)


def _open(path: Path):
    from openpyxl import load_workbook

    with open(path, "rb"):  # raises PermissionError early when it's locked
        pass
    return load_workbook(path)


def _sheet(wb):
    return wb["Answers"] if "Answers" in wb.sheetnames else wb.worksheets[0]
