"""Unit and pipeline tests for berat2pdf (lxml + Playwright, no saxonche)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from berat2pdf.cli import app
from berat2pdf.converter import (
    ZipBombError,
    convert_batch,
    decode_xml_bytes,
    discover_xml_sources,
    parse_berat_xml,
    read_xml_source_bytes,
    render_berat_html,
    resolve_unique_pdf_path,
)

GIB_BERAT_XML = """<?xml version="1.0" encoding="windows-1254"?>
<edefter:berat xmlns:edefter="http://www.edefter.gov.tr"
               xmlns:xbrli="http://www.xbrl.org/2003/instance"
               xmlns:gl-cor="http://www.xbrl.org/int/gl/cor/2006-10-25"
               xmlns:gl-bus="http://www.xbrl.org/int/gl/bus/2006-10-25"
               xmlns:ds="http://www.w3.org/2000/09/xmldsig#"
               xmlns:xades="http://uri.etsi.org/01903/v1.3.2#">
  <xbrli:xbrl>
    <xbrli:context id="journal_context">
      <xbrli:entity>
        <xbrli:identifier scheme="http://www.gib.gov.tr">6340432747</xbrli:identifier>
        <xbrli:segment>
          <gl-bus:numberOfEntries>206</gl-bus:numberOfEntries>
          <gl-cor:uniqueID>7bd7af22-41c7-4c55-b81a-91b8d6670ce9</gl-cor:uniqueID>
          <gl-bus:measurableQuantity>1.75</gl-bus:measurableQuantity>
        </xbrli:segment>
      </xbrli:entity>
    </xbrli:context>
    <gl-cor:accountingEntries>
      <gl-cor:documentInfo>
        <gl-cor:entriesType>journal</gl-cor:entriesType>
        <gl-cor:uniqueID>YEV202603000003</gl-cor:uniqueID>
        <gl-cor:creationDate>2026-07-13</gl-cor:creationDate>
        <gl-bus:creator>SMMM AREVA SMMM LTD.ŞTİ.</gl-bus:creator>
        <gl-cor:entriesComment>01 Mart 2026 - 31 Mart 2026 yevmiye beratı.</gl-cor:entriesComment>
        <gl-cor:periodCoveredStart>2026-03-01</gl-cor:periodCoveredStart>
        <gl-cor:periodCoveredEnd>2026-03-31</gl-cor:periodCoveredEnd>
        <gl-bus:sourceApplication>LUCA E-DEFTER</gl-bus:sourceApplication>
      </gl-cor:documentInfo>
      <gl-cor:entityInformation>
        <gl-bus:organizationIdentifiers>
          <gl-bus:organizationIdentifier>Odak Metalurji Lojistik A.Ş</gl-bus:organizationIdentifier>
          <gl-bus:organizationDescription>Kurum Unvanı</gl-bus:organizationDescription>
        </gl-bus:organizationIdentifiers>
        <gl-bus:organizationAddress>
          <gl-bus:organizationAddressStreet>bahçelievler</gl-bus:organizationAddressStreet>
          <gl-bus:organizationAddressCity>Hatay</gl-bus:organizationAddressCity>
        </gl-bus:organizationAddress>
        <gl-bus:fiscalYearStart>2026-01-01</gl-bus:fiscalYearStart>
        <gl-bus:fiscalYearEnd>2026-12-31</gl-bus:fiscalYearEnd>
        <gl-bus:accountantInformation>
          <gl-bus:accountantName>SMMM AREVA SMMM LTD.ŞTİ.</gl-bus:accountantName>
        </gl-bus:accountantInformation>
      </gl-cor:entityInformation>
      <gl-cor:entryHeader>
        <gl-cor:entryDetail>
          <gl-cor:account>
            <gl-cor:accountMainID>391</gl-cor:accountMainID>
            <gl-cor:accountMainDescription>Hesaplanan KDV</gl-cor:accountMainDescription>
          </gl-cor:account>
          <gl-cor:amount>2553853.68</gl-cor:amount>
          <gl-cor:debitCreditCode>D</gl-cor:debitCreditCode>
        </gl-cor:entryDetail>
        <gl-cor:entryDetail>
          <gl-cor:account>
            <gl-cor:accountMainID>391</gl-cor:accountMainID>
            <gl-cor:accountMainDescription>Hesaplanan KDV</gl-cor:accountMainDescription>
          </gl-cor:account>
          <gl-cor:amount>2672665.56</gl-cor:amount>
          <gl-cor:debitCreditCode>C</gl-cor:debitCreditCode>
        </gl-cor:entryDetail>
      </gl-cor:entryHeader>
    </gl-cor:accountingEntries>
  </xbrli:xbrl>
  <ds:Signature>
    <ds:SignatureValue>MUKELLEF_SIG</ds:SignatureValue>
    <ds:KeyInfo>
      <ds:X509Data><ds:X509SubjectName>CN=Odak Metalurji</ds:X509SubjectName></ds:X509Data>
    </ds:KeyInfo>
    <xades:SigningTime>2026-07-13T10:15:00+03:00</xades:SigningTime>
  </ds:Signature>
  <ds:Signature>
    <ds:SignatureValue>GIB_SIG</ds:SignatureValue>
    <ds:KeyInfo>
      <ds:X509Data>
        <ds:X509SubjectName>CN=Gelir İdaresi Başkanlığı</ds:X509SubjectName>
      </ds:X509Data>
    </ds:KeyInfo>
    <xades:SigningTime>2026-07-13T10:16:05+03:00</xades:SigningTime>
  </ds:Signature>
</edefter:berat>
"""

SAMPLE_XSL_1_0 = """<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">
  <xsl:output method="html" encoding="UTF-8"/>
  <xsl:template match="/berat">
    <html><body><h1><xsl:value-of select="unvan"/></h1></body></html>
  </xsl:template>
</xsl:stylesheet>
"""


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_decode_xml_bytes_turkish_encodings() -> None:
    sample = (
        '<?xml version="1.0" encoding="UTF-8"?><berat><unvan>ŞİRİNOĞLU İNŞAAT ĞÜÇ</unvan></berat>'
    )

    assert "ŞİRİNOĞLU" in decode_xml_bytes(sample.encode("utf-8-sig"))
    assert "ŞİRİNOĞLU" in decode_xml_bytes(sample.encode("utf-8"))
    assert "€ ŞİRİNOĞLU" in decode_xml_bytes("€ ŞİRİNOĞLU".encode("cp1254"))
    assert "ŞİRİNOĞLU" in decode_xml_bytes(b"\x81 " + "ŞİRİNOĞLU".encode("iso-8859-9"))


def test_discover_and_read_nested_zips_without_disk_extract(tmp_path: Path) -> None:
    xml_top = b"<berat><unvan>A</unvan><donem>2026-10</donem></berat>"
    xml_z1 = b"<berat><unvan>B</unvan><donem>2026-11</donem></berat>"
    xml_z2 = b"<berat><unvan>C</unvan><donem>2026-12</donem></berat>"

    (tmp_path / "top.xml").write_bytes(xml_top)
    inner_zip = _make_zip_bytes({"deep/berat.xml": xml_z2, "__MACOSX/._berat.xml": b"junk"})
    outer_zip = _make_zip_bytes({"one.xml": xml_z1, "nested/inner.zip": inner_zip})
    (tmp_path / "archive.zip").write_bytes(outer_zip)

    sub_dir = tmp_path / "sub"
    sub_dir.mkdir()
    (sub_dir / "sub_only.xml").write_bytes(xml_top)

    non_rec, errs = discover_xml_sources(tmp_path, recursive=False)
    assert errs == []
    assert [s.display_name for s in non_rec] == [
        "archive.zip::nested/inner.zip::deep/berat.xml",
        "archive.zip::one.xml",
        "top.xml",
    ]
    assert read_xml_source_bytes(non_rec[0]) == xml_z2

    rec, _ = discover_xml_sources(tmp_path, recursive=True)
    assert any(s.display_name == "sub_only.xml" for s in rec)


def test_zip_bomb_limit_blocks_oversized_archive(tmp_path: Path) -> None:
    big_payload = b"<berat>" + (b"A" * 4096) + b"</berat>"
    zip_path = tmp_path / "bomb.zip"
    zip_path.write_bytes(_make_zip_bytes({"big.xml": big_payload}))

    sources, errs = discover_xml_sources(zip_path, max_decompressed_bytes=1024)
    assert errs == []
    assert len(sources) == 1
    with pytest.raises(ZipBombError):
        read_xml_source_bytes(sources[0], max_bytes=1024)


def test_resolve_unique_pdf_path_prevents_overwrite(tmp_path: Path) -> None:
    out_dir = tmp_path / "pdfs"
    out_dir.mkdir()
    (out_dir / "berat.pdf").write_bytes(b"existing")
    reserved: set[Path] = set()

    p1 = resolve_unique_pdf_path(out_dir, "berat", reserved)
    p2 = resolve_unique_pdf_path(out_dir, "berat", reserved)
    assert p1.name == "berat_2.pdf"
    assert p2.name == "berat_3.pdf"


def test_parse_and_render_gib_berat_cp1254_without_xslt() -> None:
    xml_text = decode_xml_bytes(GIB_BERAT_XML.encode("cp1254"))
    doc = parse_berat_xml(xml_text, source_name="GIB-6340432747-202603-YB-000000.xml")

    assert doc.book_type == "YEVMİYE DEFTERİ BERATI"
    assert doc.gib_approved is True
    assert doc.tax_id == "6340432747"
    assert doc.entity_name == "Odak Metalurji Lojistik A.Ş"
    assert doc.document_id == "YEV202603000003"
    assert doc.ettn == "7bd7af22-41c7-4c55-b81a-91b8d6670ce9"
    assert doc.entry_count == "206"
    assert doc.book_size_mb == "1.75"
    assert len(doc.tax_rows) == 1
    assert doc.tax_rows[0].account_code == "391"
    assert len(doc.signatures) == 2

    html_out = render_berat_html(doc, landscape=True)
    assert "A4 landscape" in html_out
    assert "GİB ONAYLI BERAT" in html_out
    assert "2.553.853,68" in html_out
    assert "2.672.665,56" in html_out
    assert "01.03.2026 – 31.03.2026" in html_out
    assert "MUKELLEF_SIG" in html_out
    assert "GIB_SIG" in html_out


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


def test_convert_batch_skips_non_berat_handles_collisions_and_optional_xslt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ok_xml = GIB_BERAT_XML.encode("cp1254")
    bad_xml = b"<berat><unvan>BROKEN"
    non_berat = b'<edefter:defter xmlns:edefter="http://www.edefter.gov.tr"/>'

    (tmp_path / "berat.xml").write_bytes(ok_xml)
    (tmp_path / "pack.zip").write_bytes(
        _make_zip_bytes({"berat.xml": ok_xml, "broken.xml": bad_xml, "634-Y-0.xml": non_berat})
    )

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("berat2pdf.converter.sync_playwright", lambda: _FakePlaywrightCM(calls))

    out_dir = tmp_path / "out_pdfs"
    summary = convert_batch(tmp_path, out_dir, landscape=True)

    assert summary.total == 4
    assert summary.succeeded == 2
    assert summary.skipped == 1
    assert summary.failed == 1
    assert (out_dir / "berat.pdf").is_file()
    assert (out_dir / "berat_2.pdf").is_file()
    assert not (out_dir / "broken.pdf").exists()
    assert not (out_dir / "634-Y-0.pdf").exists()

    launch_ops = [c for c in calls if c["op"] == "launch"]
    pdf_ops = [c for c in calls if c["op"] == "pdf"]
    assert len(launch_ops) == 1
    assert all(p["landscape"] is True and "Odak Metalurji" in p["html"] for p in pdf_ops)

    xsl_path = tmp_path / "custom.xslt"
    xsl_path.write_text(SAMPLE_XSL_1_0, encoding="utf-8")
    custom_dir = tmp_path / "custom_in"
    custom_dir.mkdir()
    (custom_dir / "simple.xml").write_bytes(b"<berat><unvan>OZEL XSL</unvan></berat>")
    xsl_out = tmp_path / "xsl_pdfs"
    xsl_summary = convert_batch(custom_dir, xsl_out, xsl_path=xsl_path)
    assert xsl_summary.succeeded == 1
    xsl_pdfs = [c for c in calls if c["op"] == "pdf"]
    assert "<h1>OZEL XSL</h1>" in xsl_pdfs[-1]["html"]


def test_cli_defaults_to_cwd_without_xsl_and_exits_1_on_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "ok.xml").write_bytes(GIB_BERAT_XML.encode("cp1254"))
    (tmp_path / "bad.xml").write_bytes(b"<berat><unvan>UNCLOSED")

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("berat2pdf.converter.sync_playwright", lambda: _FakePlaywrightCM(calls))
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(app, [])
    assert result.exit_code == 1
    assert (tmp_path / "pdfs" / "ok.pdf").is_file()
    assert "e-Defter Berat PDF Özeti" in result.output
