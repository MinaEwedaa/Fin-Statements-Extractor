import io
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter


def build_excel_workbook(
    rows: list[dict],
    company_name: str = "Company",
    member: str = "",
    sector: str = "",
) -> io.BytesIO:
    """
    Builds a formatted .xlsx workbook (single-company or multi-company combined on one sheet)
    matching the project schema and audit conventions.
    """
    wb = openpyxl.Workbook()
    ws = wb.active

    unique_companies = list(dict.fromkeys((r.get("company_name") or company_name) for r in rows))
    is_multi = len(unique_companies) > 1

    raw_title = f"Combined_{len(unique_companies)}_Companies" if is_multi else company_name
    sanitized_title = "".join(c for c in raw_title if c not in r':\/?[*]')[:28] or "Financial_Statements"
    ws.title = sanitized_title

    headers = [
        "Member", "Company Name", "Sector\n(Auto)", "Year", "Quarter", "Period",
        "FX Exposure\n(1=High, 0=Low)", "Short-Term Debt\n(STD)", "Long-Term Debt\n(LTD)",
        "Total Assets", "Total Liabilities", "Total Equity",
        "Net Income\n(Quarterly)", "EBIT", "Net Sales", "Notes",
    ]
    widths = (
        [10, 34, 30, 8, 10, 11, 16, 20, 20, 20, 20, 20, 20, 20, 20, 75]
        if is_multi
        else [12, 26, 24, 8, 10, 12, 16, 20, 20, 20, 20, 20, 20, 20, 20, 68]
    )

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    data_font = Font(name="Calibri", size=11, color="000000")
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    alt_fill = PatternFill(start_color="F5F8FC", end_color="F5F8FC", fill_type="solid")

    thin_border = Side(border_style="thin", color="D9D9D9")
    sep_border = Side(border_style="medium", color="8EA9DB")
    header_border = Border(left=thin_border, right=thin_border, top=thin_border, bottom=thin_border)

    ws.append(headers)
    ws.row_dimensions[1].height = 30
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = header_border
        ws.column_dimensions[get_column_letter(col_idx)].width = widths[col_idx - 1]

    comp_band_map = {cname: i for i, cname in enumerate(unique_companies)}

    prev_company = None
    for idx, r in enumerate(rows):
        row_num = idx + 2
        row_comp = r.get("company_name") or company_name
        row_sector = r.get("sector") or sector
        row_member = r.get("member") if r.get("member") is not None else member
        if not row_member:
            row_member = None

        cidx = comp_band_map.get(row_comp, 0)
        is_new_comp = prev_company is not None and row_comp != prev_company
        prev_company = row_comp

        row_fill = alt_fill if (is_multi and cidx % 2 == 1) else None
        top_side = sep_border if is_new_comp else thin_border
        row_border = Border(left=thin_border, right=thin_border, top=top_side, bottom=thin_border)

        row_vals = [
            (row_member, "left", "@"),
            (row_comp, "left", "@"),
            (row_sector, "left", "@"),
            (r.get("year"), "center", "0"),
            (r.get("quarter"), "center", "@"),
            (r.get("period"), "center", "@"),
            (r.get("fx_exposure"), "center", "0"),
            (r.get("std"), "right", "#,##0"),
            (r.get("ltd"), "right", "#,##0"),
            (r.get("total_assets"), "right", "#,##0"),
            (r.get("total_liabilities"), "right", "#,##0"),
            (r.get("total_equity"), "right", "#,##0"),
            (r.get("net_income"), "right", "#,##0"),
            (r.get("ebit"), "right", "#,##0"),
            (r.get("net_sales"), "right", "#,##0"),
            (r.get("notes"), "left", "@"),
        ]

        ws.row_dimensions[row_num].height = 20
        for col_idx, (val, align, num_fmt) in enumerate(row_vals, start=1):
            cell = ws.cell(row=row_num, column=col_idx, value=val)
            cell.font = data_font
            cell.border = row_border
            if row_fill is not None:
                cell.fill = row_fill
            cell.alignment = Alignment(horizontal=align, vertical="center")
            cell.number_format = num_fmt

    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = f"A1:P{len(rows) + 1}"

    stream = io.BytesIO()
    wb.save(stream)
    stream.seek(0)
    return stream
