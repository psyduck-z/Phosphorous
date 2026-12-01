"""Answers.xlsx: one row per question, filled in while you review.

    Question | Result | My answer | Correct answer
    1        |        |           |
    ...
    16       | Incorrect |     C     |       B

Plain text; the rows of wrong (and unanswered) questions are bright red. Rows 1-40 are written
up front. Only these four columns are touched; anything else you type in the
workbook is kept. If Excel has the file open (it locks
it), the answers wait in memory and are written as soon as it's closed.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

NAME = "Answers.xlsx"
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

    # ---- reading ----------------------------------------------------------------
    def _load_known(self) -> dict[int, Row]:
        if self._known is None:
            self._known = {}
            if self.path.exists():
                try:
                    wb = _open(self.path)
                    ws = _sheet(wb)
                    for r in range(2, ws.max_row + 1):
                        q = ws.cell(r, 1).value
                        if isinstance(q, (int, float)) and q >= 1:
                            vals = {k: str(ws.cell(r, c).value or "").strip()
                                    for k, c in COLS.items()}
                            vals["result"] = OLD_RESULT.get(vals["result"], vals["result"])
                            self._known[int(q)] = Row(**vals)
                    wb.close()
                except Exception:
                    log.exception("Could not read %s", self.path)
        return self._known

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
        return True

    def _write(self) -> None:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill

        plain = dict(font=Font(), fill=PatternFill(), alignment=Alignment())

        wb = None
        if self.path.exists():
            try:
                wb = _open(self.path)
            except PermissionError:
                raise
            except Exception:  # not a workbook any more: keep it, start a fresh one
                log.exception("%s is unreadable; starting a new one", self.path)
                bad = self.path.with_name(f"{self.path.stem} (unreadable).xlsx")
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
