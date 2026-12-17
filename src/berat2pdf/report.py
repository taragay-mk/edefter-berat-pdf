"""Excel (.xlsx) report generation for parsed e-Defter Berat records."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from berat2pdf.parser import BeratRecord

SHEET_NAME = "Berat Bilgileri"

COLUMNS: tuple[tuple[str, int], ...] = (
    ("Defterin Nev'i ve Dönemi", 30),
    ("Berat Dosyasının Tekil No'su", 24),
    ("Berat Oluşturma Tarihi", 20),
    ("Evrensel Tekil Numara (ETTN)", 40),
    ("VKN", 14),
    ("Kaynak Zip Dosyası", 30),
)

_BOOK_ORDER: dict[str, int] = {
    "ledger": 0,
    "journal": 1,
}


def sort_berat_records(records: list[BeratRecord]) -> list[BeratRecord]:
    """Sort records ascending by period (YYYY-MM), placing Kebir before Yevmiye."""
    return sorted(
        records,
        key=lambda r: (
            r.period_ym,
            _BOOK_ORDER.get(r.entries_type, 2),
            r.unique_id,
            r.source.display_name,
        ),
    )


def default_excel_path(output_dir: Path, now: datetime | None = None) -> Path:
    """Build timestamped report path `Berat_Bilgileri_Raporu_YYYYMMDD_HHMMSS.xlsx`."""
    ts = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return output_dir / f"Berat_Bilgileri_Raporu_{ts}.xlsx"


def write_berat_excel(records: list[BeratRecord], excel_path: Path) -> Path:
    """Write sorted Berat records into a formatted 'Berat Bilgileri' Excel workbook."""
    sorted_records = sort_berat_records(records)
    resolved = excel_path.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = SHEET_NAME

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)

    data_font = Font(name="Calibri", size=11)
    thin = Side(border_style="thin", color="D9D9D9")
    cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for col_idx, (title, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_align
        cell.border = cell_border
        col_letter = cell.column_letter
        ws.column_dimensions[col_letter].width = width
    ws.row_dimensions[1].height = 26

    for row_idx, rec in enumerate(sorted_records, start=2):
        values = (
            rec.book_and_period,
            rec.unique_id,
            rec.creation_date_tr,
            rec.ettn,
            rec.vkn,
            rec.source_zip,
        )
        for col_idx, val in enumerate(values, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.font = data_font
            cell.border = cell_border

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:F{max(len(sorted_records) + 1, 1)}"

    wb.save(resolved)
    return resolved
