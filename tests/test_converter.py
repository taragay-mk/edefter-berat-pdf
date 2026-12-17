"""Unit and pipeline tests for berat2pdf."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from saxonche import PySaxonProcessor
from typer.testing import CliRunner

from berat2pdf.cli import app
from berat2pdf.converter import (
    ZipBombError,
    _compile_stylesheet,
    _transform_xml_to_html,
    convert_batch,
    decode_xml_bytes,
    discover_xml_sources,
    read_xml_source_bytes,
    resolve_unique_pdf_path,
)

SAMPLE_XSL = """<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet version="2.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">
  <xsl:output method="html" encoding="UTF-8"/>
  <xsl:template match="/berat">
    <html>
      <body>
        <h1><xsl:value-of select="unvan"/></h1>
        <p><xsl:value-of select="donem"/></p>
      </body>
    </html>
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
    # cp1254 handles Euro sign (0x80) and Turkish chars; iso-8859-9 handles 0x81 where cp1254 fails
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


def test_saxonche_compiles_once_and_transforms_cp1254_xml(tmp_path: Path) -> None:
    xsl_path = tmp_path / "berat.xslt"
    xsl_path.write_text(SAMPLE_XSL, encoding="utf-8")
    xml_text_src = (
        '<?xml version="1.0" encoding="windows-1254"?>'
        "<berat><unvan>GÜNEŞ A.Ş.</unvan><donem>11</donem></berat>"
    )
    xml_bytes = xml_text_src.encode("cp1254")
    xml_text = decode_xml_bytes(xml_bytes)

    with PySaxonProcessor(license=False) as proc:
        exe = _compile_stylesheet(proc, xsl_path)
        html = _transform_xml_to_html(proc, exe, xml_text)

    assert "<h1>GÜNEŞ A.Ş.</h1>" in html
    assert "<p>11</p>" in html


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


def test_convert_batch_continues_on_error_and_handles_collisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xsl_path = tmp_path / "berat.xslt"
    xsl_path.write_text(SAMPLE_XSL, encoding="utf-8")

    ok_xml = b"<berat><unvan>ALFA LTD</unvan><donem>2026-10</donem></berat>"
    bad_xml = b"<berat><unvan>BROKEN"

    (tmp_path / "berat.xml").write_bytes(ok_xml)
    (tmp_path / "pack.zip").write_bytes(
        _make_zip_bytes({"berat.xml": ok_xml, "broken.xml": bad_xml})
    )

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("berat2pdf.converter.sync_playwright", lambda: _FakePlaywrightCM(calls))

    out_dir = tmp_path / "out_pdfs"
    summary = convert_batch(tmp_path, xsl_path, out_dir, landscape=True)

    assert summary.total == 3
    assert summary.succeeded == 2
    assert summary.failed == 1
    assert (out_dir / "berat.pdf").is_file()
    assert (out_dir / "berat_2.pdf").is_file()
    assert not (out_dir / "broken.pdf").exists()

    launch_ops = [c for c in calls if c["op"] == "launch"]
    pdf_ops = [c for c in calls if c["op"] == "pdf"]
    assert len(launch_ops) == 1
    assert all(p["landscape"] is True and "ALFA LTD" in p["html"] for p in pdf_ops)


def test_cli_defaults_to_cwd_and_returns_exit_code_1_on_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xsl_path = tmp_path / "berat.xslt"
    xsl_path.write_text(SAMPLE_XSL, encoding="utf-8")
    (tmp_path / "ok.xml").write_bytes(b"<berat><unvan>BETA</unvan><donem>12</donem></berat>")
    (tmp_path / "bad.xml").write_bytes(b"<berat><unvan>UNCLOSED")

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("berat2pdf.converter.sync_playwright", lambda: _FakePlaywrightCM(calls))
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(app, [])
    assert result.exit_code == 1
    assert (tmp_path / "pdfs" / "ok.pdf").is_file()
    assert "e-Defter Berat PDF Özeti" in result.output
