"""Write rows into the exact DAR template (openpyxl keeps the formatting) + a separate review file."""
from __future__ import annotations

import copy
import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .build import DayResult, sources_text
from .models import Event, Row, fmt_minutes, fmt_seconds
from .settings import Settings

DAY_SHEET = re.compile(r"^\d{4}$")
HEADER_CELLS = ("C4", "C5", "E4", "E5", "E6", "G4", "G5")
FILL_REVIEW = PatternFill("solid", fgColor="F8D7DA")     # not written to the DAR
FILL_FLAG = PatternFill("solid", fgColor="FFF3CD")       # written, please check
FILL_HEAD = PatternFill("solid", fgColor="D9E2F3")


# ------------------------------------------------------------------ template
def template_month(wb) -> tuple[int, int]:
    v = wb["Daily Totals"]["B2"].value if "Daily Totals" in wb.sheetnames else None
    if isinstance(v, datetime):
        return v.year, v.month
    first = next(n for n in wb.sheetnames if DAY_SHEET.match(n))
    return datetime.now().year, int(first[:2])


def day_sheet_name(d: date) -> str:
    return f"{d.month:02d}{d.day:02d}"


def _rules_signature(ws) -> tuple:
    return (tuple(sorted(str(dv.sqref) for dv in ws.data_validations.dataValidation)),
            tuple(sorted(str(k.sqref) for k in ws.conditional_formatting._cf_rules)))


def repair_day_sheets(wb, first_row: int = 10, last_row: int = 2200, last_col: int = 12) -> list[str]:
    """A day tab of the template may have been damaged by hand (e.g. rows 10-12 of one day
    cleared of their format, and the dropdowns / colour rules starting only at row 13 - its
    Assumed Post rows were not coloured). Such a tab gets the rules and the row format of
    the tabs that share the common layout. Returns the repaired tab names."""
    days = [ws for ws in wb.worksheets if DAY_SHEET.match(ws.title)]
    if len(days) < 3:
        return []
    common = Counter(_rules_signature(ws) for ws in days).most_common(1)[0][0]
    ref = next(ws for ws in days if _rules_signature(ws) == common)
    fixed = []
    for ws in days:
        if ws is ref:
            continue
        # a cleared row: the time column lost its time format, the Action column its centring
        bad_rows = [r for r in range(first_row, last_row + 1)
                    if (ws.cell(r, 4).number_format == "General"
                        and ref.cell(r, 4).number_format != "General")
                    or (ws.cell(r, 3).alignment.horizontal is None
                        and ref.cell(r, 3).alignment.horizontal is not None)]
        # the tabs differ a little anyway (rules and format far down the sheet): only a tab
        # whose first data rows were cleared, or whose Action dropdown misses row 10, is repaired
        action = [dv for dv in ws.data_validations.dataValidation
                  if "Legend!$A$2" in str(dv.formula1 or "")]
        covered = any(f"C{first_row}" in dv.sqref for dv in action)
        if covered and not any(r < first_row + 50 for r in bad_rows):
            continue
        ws.data_validations = copy.deepcopy(ref.data_validations)
        ws.conditional_formatting = copy.deepcopy(ref.conditional_formatting)
        for r in bad_rows:
            for c in range(1, last_col + 1):
                ws.cell(r, c)._style = copy.copy(ref.cell(r, c)._style)
        fixed.append(ws.title)
    return fixed


def blank_template(wb, first_row: int = 10, last_row: int = 2200) -> None:
    """Remove manual data from all day sheets but keep formats, dropdowns and formulas."""
    for ws in wb.worksheets:
        if not DAY_SHEET.match(ws.title):
            continue
        for row in ws.iter_rows(min_row=first_row, max_row=last_row, min_col=1, max_col=12):
            for c in row:
                if c.value is not None:
                    c.value = None          # H:J below row 9 only hold cached array results
                if c.comment is not None:
                    c.comment = None
        for coord in HEADER_CELLS:
            ws[coord].value = None


def retarget_month(wb, year: int, month: int) -> None:
    """Turn a month file into the file of another month (when the official file of that month
    is not at hand): day tabs renamed (0801 -> 1001), formulas pointing at them rewritten,
    days the month does not have removed, and the dates in 'Daily Totals' updated."""
    import calendar
    n_days = calendar.monthrange(year, month)[1]
    tabs = sorted(n for n in wb.sheetnames if DAY_SHEET.match(n))
    if not tabs or int(tabs[0][:2]) == month and template_month(wb) == (year, month):
        return
    mapping = {t: (f"{month:02d}{int(t[2:]):02d}" if int(t[2:]) <= n_days else None) for t in tabs}
    ref = re.compile(r"'?(" + "|".join(tabs) + r")'?!")
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if isinstance(v, str) and v.startswith("=") and ref.search(v):
                    if any(mapping[t] is None for t in ref.findall(v)):
                        c.value = None                       # a day this month does not have
                    else:
                        c.value = ref.sub(lambda m: f"'{mapping[m.group(1)]}'!", v)
    for t in tabs:
        if mapping[t] is None:
            wb.remove(wb[t])
        else:
            wb[t].title = mapping[t]
    if "Daily Totals" in wb.sheetnames:
        ws = wb["Daily Totals"]
        for d in range(1, 32):
            cell = ws.cell(d + 1, 2)
            if d <= n_days:
                cell.value = datetime(year, month, d)
            else:
                for col in range(1, ws.max_column + 1):
                    ws.cell(d + 1, col).value = None


FIRST_ACTION = "Assumed Post"           # first in the official sheet's dropdown


def action_list_first(wb) -> None:
    """The Action dropdown is the official one: the full list in Legend!A2:A51, with
    Assumed Post at the top as in the official monthly sheet."""
    if "Legend" not in wb.sheetnames:
        return
    lg = wb["Legend"]
    vals = [lg.cell(r, 1).value for r in range(2, 52)]
    if FIRST_ACTION not in vals or vals[0] == FIRST_ACTION:
        return
    vals.remove(FIRST_ACTION)
    for r, v in enumerate([FIRST_ACTION] + vals + [None], start=2):
        lg.cell(r, 1).value = v


def copy_friendly(wb) -> None:
    """The rows are copied from this file into the official Google Sheet. The Action dropdown
    stays the official full list (Legend!A2:A51), so the rows are pasted as values only
    (Ctrl+Shift+V): a normal paste takes the rule along, and a rule that points at this
    file's Legend gives every Action cell a red triangle in the other file. The alarm-cause
    dropdown (L) is dropped (camera company only), and H:J (durations) are left empty:
    pasted values there would block the official sheet's own duration formula."""
    action_list_first(wb)
    for ws in wb.worksheets:
        if not DAY_SHEET.match(ws.title):
            continue
        for coord in ("H9", "I9", "J9"):
            ws[coord].value = None
        ws.data_validations.dataValidation = [
            dv for dv in ws.data_validations.dataValidation
            if "Legend!$A$55" not in str(dv.formula1 or "")]


def load_template(path: str | Path, s: Settings, blank: bool = True):
    wb = load_workbook(path)
    repair_day_sheets(wb, int(s.get("template.first_data_row", 10)),
                      int(s.get("template.last_data_row", 2200)))
    if blank:
        blank_template(wb, int(s.get("template.first_data_row", 10)),
                       int(s.get("template.last_data_row", 2200)))
    if s.get("template.copy_friendly", True):
        copy_friendly(wb)
    return wb


def main_rows(res: DayResult, s: Settings) -> list[Row]:
    th = float(s.get("review.min_confidence_main", 0))
    return [r for r in res.rows if r.confidence >= th]


DAY_FIX_ISSUES = ("roster",)          # a missing supervisor gets its own red Shift 1 row


def write_dar(wb, results: list[DayResult], s: Settings) -> dict[tuple[date, int], int]:
    """Fill the day sheets. Returns {(day, row.seq): sheet row number}."""
    first = int(s.get("template.first_data_row", 10))
    last = int(s.get("template.last_data_row", 2200))
    notes = bool(s.get("review.cell_notes", True))
    badges = s.get("badges", {}) or {}
    fix_fill = PatternFill("solid", fgColor=str(s.get("review.fix_fill", "FFC7CE")))
    where: dict[tuple[date, int], int] = {}
    for res in results:
        name = day_sheet_name(res.day)
        if name not in wb.sheetnames:
            raise ValueError(f"בתבנית אין לשונית {name} - צריך את התבנית של החודש הזה")
        ws = wb[name]
        rows = main_rows(res, s)
        if len(rows) > last - first + 1:
            raise ValueError(f"{name}: יותר שורות ({len(rows)}) ממה שהתבנית מאפשרת")
        i = first
        for r in rows:
            ws.cell(i, 1).value = r.shift
            ws.cell(i, 2).value = r.officer
            ws.cell(i, 3).value = r.action
            for col, sec in zip((4, 5, 6, 7), r.times_seconds()):
                ws.cell(i, col).value = None if sec is None else timedelta(seconds=sec)
            ws.cell(i, 11).value = r.comment
            if r.fix:
                # needs a human fix: prominent - red row, note, and a marker if the comment is empty
                for col in (1, 2, 3, 4, 5, 6, 7, 11):
                    ws.cell(i, col).fill = fix_fill
                if not r.comment:
                    ws.cell(i, 11).value = "⚠ דרוש תיקון: " + r.fix[0]
                text = "דרוש תיקון:\n" + "\n".join(f"- {f}" for f in r.fix)
                ws.cell(i, 3).comment = Comment(text, "DAR converter", width=340, height=150)
            elif notes and r.flags:
                text = "לבדיקה:\n" + "\n".join(f"- {f}" for f in r.flags)
                ws.cell(i, 3).comment = Comment(text, "DAR converter", width=320, height=140)
            where[(res.day, r.seq)] = i
            i += 1
        day_fix = [x.message for x in res.issues if x.kind in DAY_FIX_ISSUES]
        if day_fix:
            ws.cell(first, 1).fill = fix_fill
            ws.cell(first, 1).comment = Comment("דרוש תיקון:\n" + "\n".join(f"- {m}" for m in day_fix),
                                                "DAR converter", width=340, height=150)
        if any(r.action != "Assumed Post" for r in rows):
            if badges.get("employee") is not None:
                ws["C4"].value = badges["employee"]
            if badges.get("visitor") is not None:
                ws["C5"].value = badges["visitor"]
    return where


# ------------------------------------------------------------------ review file
def _sheet(wb, title: str, headers: list[str], widths: list[int]):
    ws = wb.create_sheet(title)
    ws.sheet_view.rightToLeft = True
    ws.append(headers)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
        c = ws.cell(1, i)
        c.font = Font(bold=True)
        c.fill = FILL_HEAD
        c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    return ws


def _wrap(ws):
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions


def write_review(path: str | Path, results: list[DayResult], where: dict, s: Settings,
                 pending: list[Event], chatter: list[Event]) -> None:
    wb = Workbook()
    summary = wb.active
    summary.title = "סיכום"
    summary.sheet_view.rightToLeft = True
    th = float(s.get("review.min_confidence_main", 0))

    rv = _sheet(wb, "שורות לבדיקה",
                ["תאריך", "לשונית", "שורה ב-DAR", "מצב", "סיבות", "Shift", "Officer", "Action",
                 "Time Started", "Time Ended", "Comments/Notes", "הודעות מקור"],
                [11, 8, 10, 14, 45, 9, 18, 18, 11, 11, 42, 70])
    items = []
    for res in results:
        for r in res.rows:
            if not r.flags and not r.fix and r.confidence >= th:
                continue
            row_no = where.get((res.day, r.seq))
            state = "לא נכתבה" if not row_no else ("דרוש תיקון" if r.fix else "לבדיקה")
            items.append((0 if r.fix or not row_no else 1, res.day, r, row_no, state))
    for _, day, r, row_no, state in sorted(items, key=lambda x: (x[0], x[1], x[2].seq)):
        _, _, f, g = r.times_seconds()
        reasons = r.fix + [x for x in r.flags if x not in r.fix]
        rv.append([day.strftime("%d/%m/%Y"), day_sheet_name(day), row_no or "", state,
                   "\n".join(reasons), r.shift, r.officer, r.action, fmt_seconds(f),
                   fmt_seconds(g), r.comment, sources_text(r.sources)])
        fill = FILL_REVIEW if state != "לבדיקה" else FILL_FLAG
        for c in rv[rv.max_row]:
            c.fill = fill
    _wrap(rv)

    iss = _sheet(wb, "בעיות ביום", ["תאריך", "סוג", "תיאור", "הודעות מקור"], [11, 18, 60, 80])
    for res in results:
        for i in res.issues:
            iss.append([res.day.strftime("%d/%m/%Y"), i.kind, i.message, sources_text(i.sources)])
    _wrap(iss)

    un = _sheet(wb, "הודעות שלא זוהו",
                ["תאריך", "שעה", "שולח", "שורה", "סיבה", "ההודעה המלאה", "מזהה הודעה"],
                [11, 7, 24, 40, 30, 60, 22])
    for e in pending:
        un.append([e.msg.ts.strftime("%d/%m/%Y"), e.msg.ts.strftime("%H:%M"), e.msg.sender,
                   e.line, "\n".join(e.notes), e.msg.text, e.msg.id])
    _wrap(un)

    auto = _sheet(wb, "שורות שנוספו אוטומטית",
                  ["תאריך", "לשונית", "שורה ב-DAR", "Shift", "Officer", "Action", "Time Started",
                   "Time Ended", "Comments/Notes", "למה", "הודעות מקור"],
                  [11, 8, 10, 9, 18, 18, 11, 11, 42, 40, 70])
    for res in results:
        for r in res.rows:
            if r.inferred:
                _, _, f, g = r.times_seconds()
                auto.append([res.day.strftime("%d/%m/%Y"), day_sheet_name(res.day),
                             where.get((res.day, r.seq)) or "", r.shift, r.officer, r.action,
                             fmt_seconds(f), fmt_seconds(g), r.comment, "\n".join(r.info),
                             sources_text(r.sources)])
    _wrap(auto)

    ros = _sheet(wb, "מאבטחים ביום", ["תאריך", "Shift", "Officer", "התחלה", "סיום", "הוסק", "הערה"],
                 [11, 9, 20, 8, 8, 6, 40])
    for res in results:
        for r in sorted(res.roster, key=lambda r: (r.slot, r.start)):
            ros.append([res.day.strftime("%d/%m/%Y"), f"Shift {r.slot}", r.officer,
                        fmt_minutes(r.start), fmt_minutes(r.end), "כן" if r.inferred else "", r.note])
    _wrap(ros)

    ch = _sheet(wb, "הודעות שאינן דיווח", ["תאריך", "שעה", "שולח", "טקסט"], [11, 7, 24, 80])
    for e in chatter:
        ch.append([e.msg.ts.strftime("%d/%m/%Y"), e.msg.ts.strftime("%H:%M"), e.msg.sender, e.line])
    _wrap(ch)

    # summary
    summary.append(["תאריך", "שורות שנכתבו", "דרוש תיקון (אדום)", "לבדיקה (הערה)", "בעיות ביום"])
    for c in summary[1]:
        c.font = Font(bold=True)
        c.fill = FILL_HEAD
    for res in results:
        written = [r for r in res.rows if (res.day, r.seq) in where]
        fix = [r for r in written if r.fix]
        flagged = [r for r in written if r.flags and not r.fix]
        summary.append([res.day.strftime("%d/%m/%Y"), len(written), len(fix), len(flagged),
                        len(res.issues)])
    summary.append([])
    summary.append(["אדום = מסומן גם בקובץ ה-DAR כ'דרוש תיקון'; צהוב = נכתב עם הערה בתא, כדאי להציץ."])
    summary.append(["תיקונים: data/corrections.yaml (הסבר ב-README). הרצה חוזרת מחילה אותם."])
    for col, w in zip("ABCDE", (12, 14, 16, 18, 12)):
        summary.column_dimensions[col].width = w
    wb.save(path)


def write_pending_json(path: str | Path, pending: list[Event], msgs_by_day: dict) -> None:
    """Unrecognised lines + context, for resolving in a Claude session (no API needed)."""
    items = []
    for e in pending:
        day = e.msg.ts.date()
        ctx = [m for m in msgs_by_day.get(day, [])
               if m.id != e.msg.id and abs((m.ts - e.msg.ts).total_seconds()) <= 3600
               and (m.sender == e.msg.sender or abs((m.ts - e.msg.ts).total_seconds()) <= 1200)]
        items.append({
            "id": e.msg.id, "date": day.isoformat(), "time": e.msg.ts.strftime("%H:%M"),
            "sender": e.msg.sender, "line": e.line, "message": e.msg.text, "reasons": e.notes,
            "context": [f"[{m.ts:%H:%M}] {m.sender}: {m.text}" for m in ctx],
        })
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(items, fh, ensure_ascii=False, indent=2)
