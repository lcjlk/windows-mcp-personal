"""Opt in via manual_excel_r9.py --strict-series. Isolated Excel fixture only."""

from windows_mcp import uia


async def verify_formulas(check, run, active, paste):
    await check(
        [paste("5\t6\n7\t8", expected_before=""), ["shift+f11"], dict(op="wait", duration=0.4)]
    )
    sheet = active().GetParentControl().GetParentControl().AutomationId
    assert sheet == "Sheet2", sheet

    def f(text, **kw):
        return paste(text, sheet=sheet, **kw)

    await check([f('1\t=IFERROR(FORMULATEXT(A1),"无公式")\n10\t1\n2\t4\n3\t7'), ["ctrl+home"]])

    def read():
        cell = active()
        assert cell.ClassName == "XLSpreadsheetCell" and cell.AutomationId == "A1"
        assert cell.GetParentControl().GetParentControl().AutomationId == sheet
        pattern = uia.PatternId
        grid = cell.GetPattern(pattern.GridItemPattern).ContainingGrid.GetPattern(
            pattern.GridPattern
        )
        return [grid.GetItem(1, c).GetPattern(pattern.ValuePattern).Value for c in [1, 2]]

    print("initial", read(), flush=True)
    samples = []
    for i in range(5):
        samples += [
            (f"=10-2+{i}", str(8 + i)),
            (f"=A2*A3+{i}", str(20 + i)),
            (f"=SUM(A2:A4)+{i}", str(15 + i)),
            (f'=IF(A3<4,"补货{i}","正常")', f"补货{i}"),
            (f"=Sheet1!B2+{i}", str(8 + i)),
            ("=B2/B3" if i == 0 else f"=IF(SUM(A2:A4)>10,{i},0)", "0.25" if i == 0 else str(i)),
        ]
    for i in range(10):
        samples.append((f"={i + 1}+{3 - i}" if i < 4 else f"={i + 5}-{i + 1}", "4"))
    for n, (formula, result) in enumerate(samples):
        old = read()[0]
        reply = await run(
            [
                f(
                    formula,
                    expected_before=old,
                    expected_results=[result],
                    strict_formulas=True,
                    verify_timeout=0.55,
                )
            ]
        )
        assert "formula_exact:1" in reply and "完成" in reply, (n + 1, reply[:200])
        assert read() == [result, formula], n + 1
    print("PASS formula 40", flush=True)
