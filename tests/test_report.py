"""Tests for Excel sorting, schema, headers, styling, auto-filter, and freeze panes."""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from berat2pdf.parser import XmlSource, decode_xml_bytes, parse_berat_record
from berat2pdf.report import COLUMNS, SHEET_NAME, sort_berat_records, write_berat_excel


def _make_gib_xml(
    *,
    entries_type: str,
    period_start: str,
    unique_id: str,
    creation_date: str,
    ettn: str,
    vkn: str,
) -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<edefter:berat xmlns:edefter="http://www.edefter.gov.tr"
               xmlns:xbrli="http://www.xbrl.org/2003/instance"
               xmlns:gl-cor="http://www.xbrl.org/int/gl/cor/2006-10-25"
               xmlns:ds="http://www.w3.org/2000/09/xmldsig#"
               xmlns:xades="http://uri.etsi.org/01903/v1.3.2#">
  <xbrli:xbrl>
    <xbrli:context id="c1"><xbrli:entity>
      <xbrli:identifier scheme="http://www.gib.gov.tr">{vkn}</xbrli:identifier>
      <xbrli:segment><gl-cor:uniqueID>{ettn}</gl-cor:uniqueID></xbrli:segment>
    </xbrli:entity></xbrli:context>
    <gl-cor:accountingEntries><gl-cor:documentInfo>
      <gl-cor:entriesType>{entries_type}</gl-cor:entriesType>
      <gl-cor:uniqueID>{unique_id}</gl-cor:uniqueID>
      <gl-cor:creationDate>{creation_date}</gl-cor:creationDate>
      <gl-cor:periodCoveredStart>{period_start}</gl-cor:periodCoveredStart>
    </gl-cor:documentInfo></gl-cor:accountingEntries>
  </xbrli:xbrl>
  <ds:Signature><ds:Object><xades:QualifyingProperties><xades:UnsignedProperties>
    <xades:CounterSignature><ds:Signature/></xades:CounterSignature>
  </xades:UnsignedProperties></xades:QualifyingProperties></ds:Object></ds:Signature>
</edefter:berat>""".encode()


def _record(
    tmp_path: Path,
    *,
    filename: str,
    entries_type: str,
    period_start: str,
    unique_id: str,
    creation_date: str,
    ettn: str,
    vkn: str,
    zip_name: str = "2025_ocak.zip",
):
    raw = _make_gib_xml(
        entries_type=entries_type,
        period_start=period_start,
        unique_id=unique_id,
        creation_date=creation_date,
        ettn=ettn,
        vkn=vkn,
    )
    src = XmlSource(tmp_path / zip_name, (filename,))
    return parse_berat_record(src, decode_xml_bytes(raw))


def test_sort_and_write_berat_excel_schema_and_styles(tmp_path: Path) -> None:
    r_feb_y = _record(
        tmp_path,
        filename="GIB-1-202502-YB-0.xml",
        entries_type="journal",
        period_start="2025-02-01",
        unique_id="YEV2",
        creation_date="2025-05-10",
        ettn="ettn-feb-y",
        vkn="1111111111",
    )
    r_jan_y = _record(
        tmp_path,
        filename="GIB-1-202501-YB-0.xml",
        entries_type="journal",
        period_start="2025-01-01",
        unique_id="YEV1",
        creation_date="2025-04-10",
        ettn="ettn-jan-y",
        vkn="1111111111",
    )
    r_jan_k = _record(
        tmp_path,
        filename="GIB-1-202501-KB-0.xml",
        entries_type="ledger",
        period_start="2025-01-01",
        unique_id="KEB1",
        creation_date="2025-04-10",
        ettn="ettn-jan-k",
        vkn="1111111111",
    )

    ordered = sort_berat_records([r_feb_y, r_jan_y, r_jan_k])
    assert [r.unique_id for r in ordered] == ["KEB1", "YEV1", "YEV2"]

    out_xlsx = tmp_path / "out" / "rapor.xlsx"
    written = write_berat_excel([r_feb_y, r_jan_y, r_jan_k], out_xlsx)
    assert written.is_file()

    wb = load_workbook(written)
    assert SHEET_NAME in wb.sheetnames
    ws = wb[SHEET_NAME]

    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == "A1:F4"

    headers = [ws.cell(row=1, column=i).value for i in range(1, 7)]
    assert headers == [title for title, _ in COLUMNS]
    for idx, (_, expected_w) in enumerate(COLUMNS, start=1):
        col_letter = ws.cell(row=1, column=idx).column_letter
        assert ws.column_dimensions[col_letter].width == expected_w
        cell = ws.cell(row=1, column=idx)
        assert cell.fill.start_color.rgb.endswith("1F4E78")
        assert cell.font.bold is True
        assert cell.font.color.rgb.endswith("FFFFFF")

    assert ws.cell(row=2, column=1).value == "Kebir Defteri / 2025-Ocak"
    assert ws.cell(row=2, column=2).value == "KEB1"
    assert ws.cell(row=2, column=3).value == "10.04.2025"
    assert ws.cell(row=2, column=4).value == "ettn-jan-k"
    assert ws.cell(row=2, column=5).value == "1111111111"
    assert ws.cell(row=2, column=6).value == "2025_ocak.zip"

    assert ws.cell(row=3, column=1).value == "Yevmiye Defteri / 2025-Ocak"
    assert ws.cell(row=4, column=1).value == "Yevmiye Defteri / 2025-Şubat"
