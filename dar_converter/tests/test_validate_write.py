from datetime import datetime, timedelta

import openpyxl
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.formula import ArrayFormula

from dar.build import Builder
from dar.extract import extract_all
from dar.validate import validate_day
from dar.write import load_template, write_dar, write_review
from tests.conftest import AVI, DAY, NOA, msg


def make_template(path):
    """A tiny stand-in for the real DAR template: same layout, one day sheet."""
    wb = openpyxl.Workbook()
    dt = wb.active
    dt.title = "Daily Totals"
    dt["B2"] = datetime(2026, 8, 1)
    ws = wb.create_sheet("0805")
    ws["A2"] = "='Daily Totals'!B6"
    ws["A8"], ws["C8"] = "Shift", "Action"
    ws["H9"] = ArrayFormula("H9:H40", "=IF(LEN(C9:C40), MOD(G9:G40-F9:F40,1),)")
    for r in range(10, 41):
        for c in "DEFG":
            ws[f"{c}{r}"].number_format = "[h]:mm:ss"
    ws["A10"], ws["B10"], ws["C10"] = "Shift 3", "Old Name", "Patrol: Interior"   # manual data
    ws["D10"] = timedelta(hours=7)
    ws["H10"] = timedelta(minutes=3)                                              # cached result
    dv = DataValidation(type="list", formula1='"Shift 1,Shift 2,Shift 3"')
    dv.add("A10:A40")
    ws.add_data_validation(dv)
    act = DataValidation(type="list", formula1="Legend!$A$2:$A$51")
    act.add("C9:C40")
    ws.add_data_validation(act)
    cause = DataValidation(type="list", formula1="Legend!$A$55:$A$90")
    cause.add("L9:L40")
    ws.add_data_validation(cause)
    lg = wb.create_sheet("Legend")
    for r, v in enumerate(["Administrative Note", "Alarm: Rejected Access", "Assumed Post",
                           "Escort: Foot", "Vehicle Search"], start=2):
        lg.cell(r, 1).value = v
    wb.save(path)


def day_result(ref, settings, messages):
    res = Builder(ref, settings).build_day(DAY, extract_all(messages, ref))
    validate_day(res, settings, ref)
    return res


def test_validation_flags_gaps_and_long_patrol(ref, settings):
    res = day_result(ref, settings, [msg("07:46", NOA, "39-42 אבי סרק נועה בדקה c2"),
                                     msg("12:10", NOA, "05-08 אבי סרק נועה בדקה c1"),
                                     msg("14:40", NOA, "10-35 אבי סרק נועה בדקה c2")])
    kinds = [i.kind for i in res.issues]
    assert "gap" in kinds
    long = [r for r in res.rows if r.start == 14 * 60 + 10 and r.action == "Patrol: Interior"]
    assert long and any("משך חריג" in f for f in long[0].flags)


def test_write_keeps_template_and_fills_rows(tmp_path, ref, settings):
    tpl = tmp_path / "tpl.xlsx"
    make_template(tpl)
    s = settings.with_overrides({"template": {"last_data_row": 40}})
    res = day_result(ref, s, [msg("07:46", NOA, "39-42 אבי סרק נועה בדקה c2"),
                              msg("11:46", NOA, "44 בדיקה לרון c2"),
                              msg("15:49", NOA, "49 תחילת ליווי צביקה במשרד")])  # unknown name -> review
    wb = load_template(tpl, s)
    where = write_dar(wb, [res], s)
    out = tmp_path / "out.xlsx"
    wb.save(out)
    write_review(tmp_path / "review.xlsx", [res], where, s, [], [])

    ws = openpyxl.load_workbook(out)["0805"]
    assert ws["H9"].value is None and ws["H10"].value is None   # copy-friendly: H:J left empty
    dvs = {str(dv.sqref): dv.formula1 for dv in ws.data_validations.dataValidation}
    assert dvs["A10:A40"] == '"Shift 1,Shift 2,Shift 3"'
    assert dvs["C9:C40"] == "Legend!$A$2:$A$51"                  # the official full Action list
    assert "L9:L40" not in dvs                                    # alarm cause: camera company only
    lg = openpyxl.load_workbook(out)["Legend"]
    assert [lg.cell(r, 1).value for r in range(2, 8)] == [
        "Assumed Post", "Administrative Note", "Alarm: Rejected Access", "Escort: Foot",
        "Vehicle Search", None]                                    # Assumed Post first, as in the sheet
    rows = [[c.value for c in r] for r in ws.iter_rows(min_row=10, max_row=20, max_col=11)]
    rows = [r for r in rows if any(r)]
    actions = [r[2] for r in rows]
    assert actions.count("Assumed Post") == 3 and "Old Name" not in [r[1] for r in rows]
    patrol = next(r for r in rows if r[2] == "Patrol: Interior")
    assert patrol[3] == timedelta(hours=7, minutes=38) and patrol[6] == timedelta(hours=7, minutes=42)
    assert ws["D10"].number_format == "[h]:mm:ss"
    assert ws["C4"].value == 48 and ws["C5"].value == 0
    esc = next(i for i, r in enumerate(rows) if r[2] == "Escort: Foot")   # unknown name
    assert rows[esc][10].startswith("⚠ דרוש תיקון")           # visible marker, red row, note
    assert ws.cell(10 + esc, 2).fill.fgColor.rgb.endswith("FFC7CE")
    assert ws.cell(10 + esc, 3).comment is not None
    review = openpyxl.load_workbook(tmp_path / "review.xlsx")["שורות לבדיקה"]
    assert any(row[3] == "דרוש תיקון" for row in review.iter_rows(min_row=2, values_only=True))


def test_retarget_month_renames_tabs_formulas_and_dates(tmp_path):
    from dar.write import retarget_month, template_month
    wb = openpyxl.Workbook()
    dt = wb.active
    dt.title = "Daily Totals"
    for d in range(1, 32):
        dt.cell(d + 1, 2).value = datetime(2026, 8, d)
        dt.cell(d + 1, 3).value = "=TOTALS!$F$4"
    tot = wb.create_sheet("TOTALS")
    for d in (1, 30, 31):
        wb.create_sheet(f"08{d:02d}")["A2"] = f"='Daily Totals'!B{d + 1}"
    tot["C4"] = "=COUNTIFS('0801'!$A$10:$A150,\"Shift 1\")"
    tot["D4"] = "=COUNTIFS('0831'!$A$10:$A150,\"Shift 1\")"
    retarget_month(wb, 2026, 9)                       # September has 30 days
    assert [n for n in wb.sheetnames if n[:2] == "09"] == ["0901", "0930"]
    assert "0831" not in wb.sheetnames and tot["D4"].value is None
    assert tot["C4"].value == "=COUNTIFS('0901'!$A$10:$A150,\"Shift 1\")"
    assert template_month(wb) == (2026, 9) and dt["B31"].value == datetime(2026, 9, 30)
    assert dt["B32"].value is None and dt["C32"].value is None



def test_template_kept_as_is_when_copy_friendly_is_off(tmp_path, ref, settings):
    tpl = tmp_path / "tpl.xlsx"
    make_template(tpl)
    s = settings.with_overrides({"template": {"last_data_row": 40, "copy_friendly": False}})
    ws = load_template(tpl, s)["0805"]
    assert isinstance(ws["H9"].value, ArrayFormula) and ws["H10"].value is None


def test_damaged_day_tab_gets_the_common_format_and_rules():
    from openpyxl.styles import Alignment
    from dar.write import repair_day_sheets
    wb = openpyxl.Workbook()
    for name in ("0801", "0802", "0803"):
        ws = wb.create_sheet(name)
        first = 13 if name == "0803" else 10          # 0803: rows 10-12 cleared by hand
        act = DataValidation(type="list", formula1="Legend!$A$2:$A$51")
        act.add(f"C{first}:C40")
        ws.add_data_validation(act)
        for r in range(first, 41):
            ws.cell(r, 3).alignment = Alignment(horizontal="center")
            ws.cell(r, 4).number_format = "[h]:mm:ss"
    assert repair_day_sheets(wb, 10, 40) == ["0803"]
    ws = wb["0803"]
    assert ws["D10"].number_format == "[h]:mm:ss" and ws["C11"].alignment.horizontal == "center"
    assert [str(dv.sqref) for dv in ws.data_validations.dataValidation] == ["C10:C40"]
