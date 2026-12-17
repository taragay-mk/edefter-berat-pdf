"""Tests for XSLT 2.0->1.0 normalization, batch conversion, PDF/Excel flags, and CLI."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from lxml import etree
from openpyxl import load_workbook
from typer.testing import CliRunner

from berat2pdf.cli import app
from berat2pdf.converter import (
    clean_html_control_chars,
    compile_xslt_bytes,
    convert_batch,
    ensure_html_title,
    normalize_xslt_to_1_0,
    resolve_unique_pdf_path,
    resolve_xslt_bytes,
    transform_xml_with_xslt,
)


def _make_gib_xml(
    *,
    entries_type: str = "journal",
    unique_id: str = "YEV202501000001",
    ettn: str = "7bd7af22-41c7-4c55-b81a-91b8d6670ce9",
    gib_approved: bool = True,
    encoding: str = "utf-8",
) -> bytes:
    counter = (
        "<xades:CounterSignature><ds:Signature/></xades:CounterSignature>" if gib_approved else ""
    )
    return f"""<?xml version="1.0" encoding="{encoding}"?>
<edefter:berat xmlns:edefter="http://www.edefter.gov.tr"
               xmlns:xbrli="http://www.xbrl.org/2003/instance"
               xmlns:gl-cor="http://www.xbrl.org/int/gl/cor/2006-10-25"
               xmlns:ds="http://www.w3.org/2000/09/xmldsig#"
               xmlns:xades="http://uri.etsi.org/01903/v1.3.2#">
  <xbrli:xbrl>
    <xbrli:context id="c1"><xbrli:entity>
      <xbrli:identifier scheme="http://www.gib.gov.tr">6340432747</xbrli:identifier>
      <xbrli:segment><gl-cor:uniqueID>{ettn}</gl-cor:uniqueID></xbrli:segment>
    </xbrli:entity></xbrli:context>
    <gl-cor:accountingEntries><gl-cor:documentInfo>
      <gl-cor:entriesType>{entries_type}</gl-cor:entriesType>
      <gl-cor:uniqueID>{unique_id}</gl-cor:uniqueID>
      <gl-cor:creationDate>2025-04-10</gl-cor:creationDate>
      <gl-cor:entriesComment>GÜNEŞ A.Ş. Beratı</gl-cor:entriesComment>
      <gl-cor:periodCoveredStart>2025-01-01</gl-cor:periodCoveredStart>
    </gl-cor:documentInfo></gl-cor:accountingEntries>
  </xbrli:xbrl>
  <ds:Signature><ds:Object><xades:QualifyingProperties><xades:UnsignedProperties>
    {counter}
  </xades:UnsignedProperties></xades:QualifyingProperties></ds:Object></ds:Signature>
</edefter:berat>""".encode(encoding)


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


XSLT_2_0_WITH_CHARMAP = b"""<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet version="2.0"
                xmlns:xsl="http://www.w3.org/1999/XSL/Transform"
                xmlns:gl-cor="http://www.xbrl.org/int/gl/cor/2006-10-25">
  <xsl:character-map name="myMap">
    <xsl:output-character character="&#128;" string=""/>
    <xsl:output-character character="&#159;" string=""/>
  </xsl:character-map>
  <xsl:output method="html" encoding="UTF-8" use-character-maps="myMap"/>
  <xsl:template match="/">
    <html><body>
      <h1><xsl:value-of select="//gl-cor:documentInfo/gl-cor:uniqueID"/></h1>
      <p><xsl:value-of select="//gl-cor:entriesComment"/></p>
    </body></html>
  </xsl:template>
</xsl:stylesheet>
"""


def test_xslt_2_0_normalization_and_control_char_cleanup() -> None:
    norm_root = normalize_xslt_to_1_0(XSLT_2_0_WITH_CHARMAP)
    assert norm_root.get("version") == "1.0"
    assert not norm_root.xpath(
        ".//xsl:character-map", namespaces={"xsl": "http://www.w3.org/1999/XSL/Transform"}
    )
    output_el = norm_root.xpath(
        ".//xsl:output", namespaces={"xsl": "http://www.w3.org/1999/XSL/Transform"}
    )[0]
    assert "use-character-maps" not in output_el.attrib

    compiled = compile_xslt_bytes(XSLT_2_0_WITH_CHARMAP)
    xml_root = etree.fromstring(_make_gib_xml(unique_id="KEB202501"))
    html_out = transform_xml_with_xslt(compiled, xml_root)
    assert "<h1>KEB202501</h1>" in html_out
    assert "GÜNEŞ A.Ş." in html_out

    dirty = "Merhaba\x80\x9fDünya ŞĞÜ"
    assert clean_html_control_chars(dirty) == "MerhabaDünya ŞĞÜ"


def test_resolve_xslt_bytes_priority(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit.xslt"
    explicit.write_bytes(b"<explicit/>")
    cwd_xsl = tmp_path / "berat.xslt"
    cwd_xsl.write_bytes(b"<cwd/>")

    assert resolve_xslt_bytes(explicit, b"<zip/>", cwd=tmp_path) == b"<explicit/>"
    assert resolve_xslt_bytes(None, b"<zip/>", cwd=tmp_path) == b"<zip/>"
    assert resolve_xslt_bytes(None, None, cwd=tmp_path) == b"<cwd/>"

    cwd_xsl.unlink()
    with pytest.raises(FileNotFoundError, match="berat.xslt"):
        resolve_xslt_bytes(None, None, cwd=tmp_path)


def test_resolve_unique_pdf_path_prevents_overwrite(tmp_path: Path) -> None:
    out_dir = tmp_path / "pdfs"
    out_dir.mkdir()
    (out_dir / "berat.pdf").write_bytes(b"existing")
    reserved: set[Path] = set()

    assert resolve_unique_pdf_path(out_dir, "berat", reserved).name == "berat_2.pdf"
    assert resolve_unique_pdf_path(out_dir, "berat", reserved).name == "berat_3.pdf"


def test_ensure_html_title_injects_or_replaces_missing_or_blank() -> None:
    with_head = ensure_html_title(
        "<html><head><meta charset='utf-8'></head><body></body></html>", "KB-01"
    )
    assert "<head><title>KB-01</title><meta charset='utf-8'></head>" in with_head

    no_head = ensure_html_title("<html><body>Hi</body></html>", "YB-01")
    assert no_head == "<html><head><title>YB-01</title></head><body>Hi</body></html>"

    empty_title = ensure_html_title("<html><head><title>  </title></head></html>", "KB-02")
    assert "<title>KB-02</title>" in empty_title

    about_blank = ensure_html_title("<html><head><title>about:blank</title></head></html>", "KB-03")
    assert "<title>KB-03</title>" in about_blank
    assert "about:blank" not in about_blank

    existing = ensure_html_title("<html><head><title>Özel Berat</title></head></html>", "KB-04")
    assert "<title>Özel Berat</title>" in existing


class _FakePage:
    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.calls = calls
        self.last_html = ""

    def emulate_media(self, **kwargs: Any) -> None:
        self.calls.append({"op": "emulate_media", **kwargs})

    def set_content(self, html: str, **kwargs: Any) -> None:
        self.last_html = html
        self.calls.append({"op": "set_content", "html": html, **kwargs})

    def pdf(self, **kwargs: Any) -> None:
        Path(kwargs["path"]).write_bytes(b"%PDF-1.4\n%fake\n")
        self.calls.append({"op": "pdf", "html": self.last_html, **kwargs})


class _FakePlaywrightCM:
    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.calls = calls

    def __enter__(self) -> Any:
        calls = self.calls

        class _Browser:
            def new_context(self) -> Any:
                class _Ctx:
                    def new_page(self) -> _FakePage:
                        return _FakePage(calls)

                return _Ctx()

            def close(self) -> None:
                calls.append({"op": "browser_close"})

        class _Chromium:
            def launch(self, **kwargs: Any) -> _Browser:
                calls.append({"op": "launch", **kwargs})
                return _Browser()

        class _PW:
            chromium = _Chromium()

        return _PW()

    def __exit__(self, *args: object) -> None:
        return None


def test_convert_batch_with_embedded_xslt_dedup_collisions_and_excel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    yb_unsigned = _make_gib_xml(
        entries_type="journal",
        unique_id="YEV1",
        ettn="ettn-y-1",
        gib_approved=False,
        encoding="cp1254",
    )
    yb_gib = _make_gib_xml(
        entries_type="journal",
        unique_id="YEV1",
        ettn="ettn-y-1",
        gib_approved=True,
    )
    kb_gib = _make_gib_xml(
        entries_type="ledger",
        unique_id="KEB1",
        ettn="ettn-k-1",
        gib_approved=True,
    )

    zip_a = tmp_path / "a.zip"
    zip_a.write_bytes(
        _make_zip_bytes(
            {
                "berat.xslt": XSLT_2_0_WITH_CHARMAP,
                "123-202501-YB-0.xml": yb_unsigned,
                "GIB-123-202501-YB-0.xml": yb_gib,
                "123-202501-Y-0.xml": b"<defter/>",  # filtered out
                "broken-KB-0.xml": b"<broken>",
            }
        )
    )
    zip_b = tmp_path / "b.zip"
    zip_b.write_bytes(_make_zip_bytes({"GIB-123-202501-KB-0.xml": kb_gib}))

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("berat2pdf.converter.sync_playwright", lambda: _FakePlaywrightCM(calls))

    out_dir = tmp_path / "pdfs"
    summary = convert_batch(tmp_path, out_dir, landscape=True)

    assert summary.unsigned_skipped == 1
    assert summary.succeeded == 2
    assert summary.failed == 1
    assert summary.excel_path is not None and summary.excel_path.is_file()
    assert (out_dir / "GIB-123-202501-KB-0.pdf").is_file()
    assert (out_dir / "GIB-123-202501-YB-0.pdf").is_file()

    launch_ops = [c for c in calls if c["op"] == "launch"]
    pdf_ops = [c for c in calls if c["op"] == "pdf"]
    assert len(launch_ops) == 1
    assert len(pdf_ops) == 2
    assert all(p["landscape"] is True for p in pdf_ops)
    assert "<title>GIB-123-202501-KB-0</title>" in pdf_ops[0]["html"]
    assert "<title>GIB-123-202501-YB-0</title>" in pdf_ops[1]["html"]

    wb = load_workbook(summary.excel_path)
    ws = wb["Berat Bilgileri"]
    assert ws.max_row == 3
    assert ws.cell(row=2, column=1).value == "Kebir Defteri / 2025-Ocak"
    assert ws.cell(row=3, column=1).value == "Yevmiye Defteri / 2025-Ocak"


def test_cli_no_pdf_and_exit_code_1_on_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "123-202501-KB-0.xml").write_bytes(_make_gib_xml(entries_type="ledger"))
    (tmp_path / "bad-YB-0.xml").write_bytes(b"<unclosed>")
    monkeypatch.chdir(tmp_path)

    excel_target = tmp_path / "only_report.xlsx"
    runner = CliRunner()
    result = runner.invoke(app, ["--no-pdf", "--excel-out", str(excel_target)])

    assert result.exit_code == 1
    assert excel_target.is_file()
    assert not (tmp_path / "pdfs").exists()
    assert "e-Defter Berat İşlem Özeti" in result.output
