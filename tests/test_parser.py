"""Tests for XML/ZIP discovery, Turkish encodings, zip-bomb limit, XPath parsing, and GİB dedup."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from berat2pdf.parser import (
    ZipBombError,
    decode_xml_bytes,
    deduplicate_gib_records,
    discover_sources,
    is_berat_filename,
    parse_berat_record,
    read_xml_source_bytes,
)


def make_gib_xml(
    *,
    entries_type: str = "journal",
    period_start: str = "2025-01-01",
    unique_id: str = "YEV202501000001",
    creation_date: str = "2025-04-10",
    ettn: str = "7bd7af22-41c7-4c55-b81a-91b8d6670ce9",
    vkn: str = "6340432747",
    gib_approved: bool = True,
    encoding: str = "utf-8",
) -> bytes:
    counter = (
        "<xades:CounterSignature><ds:Signature/></xades:CounterSignature>" if gib_approved else ""
    )
    xml = f"""<?xml version="1.0" encoding="{encoding}"?>
<edefter:berat xmlns:edefter="http://www.edefter.gov.tr"
               xmlns:xbrli="http://www.xbrl.org/2003/instance"
               xmlns:gl-cor="http://www.xbrl.org/int/gl/cor/2006-10-25"
               xmlns:ds="http://www.w3.org/2000/09/xmldsig#"
               xmlns:xades="http://uri.etsi.org/01903/v1.3.2#">
  <xbrli:xbrl>
    <xbrli:context id="c1">
      <xbrli:entity>
        <xbrli:identifier scheme="http://www.gib.gov.tr">{vkn}</xbrli:identifier>
        <xbrli:segment>
          <gl-cor:uniqueID>{ettn}</gl-cor:uniqueID>
        </xbrli:segment>
      </xbrli:entity>
    </xbrli:context>
    <gl-cor:accountingEntries>
      <gl-cor:documentInfo>
        <gl-cor:entriesType>{entries_type}</gl-cor:entriesType>
        <gl-cor:uniqueID>{unique_id}</gl-cor:uniqueID>
        <gl-cor:creationDate>{creation_date}</gl-cor:creationDate>
        <gl-cor:entriesComment>GÜNEŞ A.Ş. Beratı</gl-cor:entriesComment>
        <gl-cor:periodCoveredStart>{period_start}</gl-cor:periodCoveredStart>
      </gl-cor:documentInfo>
    </gl-cor:accountingEntries>
  </xbrli:xbrl>
  <ds:Signature>
    <ds:Object><xades:QualifyingProperties><xades:UnsignedProperties>{counter}</xades:UnsignedProperties></xades:QualifyingProperties></ds:Object>
  </ds:Signature>
</edefter:berat>
"""
    return xml.encode(encoding)


def make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_decode_xml_bytes_turkish_encodings() -> None:
    sample = "<berat>ŞİRİNOĞLU İNŞAAT ĞÜÇ</berat>"
    assert "ŞİRİNOĞLU" in decode_xml_bytes(sample.encode("utf-8-sig"))
    assert "ŞİRİNOĞLU" in decode_xml_bytes(sample.encode("utf-8"))
    assert "€ ŞİRİNOĞLU" in decode_xml_bytes("€ ŞİRİNOĞLU".encode("cp1254"))
    assert "ŞİRİNOĞLU" in decode_xml_bytes(b"\x81 " + "ŞİRİNOĞLU".encode("iso-8859-9"))


def test_is_berat_filename_filtering() -> None:
    assert is_berat_filename("6340432747-202603-KB-000000.xml")
    assert is_berat_filename("GIB-6340432747-202603-YB-000000.xml")
    assert not is_berat_filename("6340432747-202603-K-000000.xml")
    assert not is_berat_filename("6340432747-202603-Y-000000.xml")
    assert not is_berat_filename("6340432747-202603-DR-000000.xml")


def test_discover_nested_zips_filters_berat_and_finds_embedded_xslt(tmp_path: Path) -> None:
    kb_bytes = make_gib_xml(entries_type="ledger", unique_id="KEB1")
    yb_bytes = make_gib_xml(entries_type="journal", unique_id="YEV1")
    y_bytes = b"<defter/>"
    xslt_bytes = b'<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"/>'

    inner_zip = make_zip_bytes(
        {
            "2025/GIB-123-202501-YB-000.xml": yb_bytes,
            "2025/123-202501-Y-000.xml": y_bytes,
            "__MACOSX/._123-202501-KB-000.xml": b"junk",
        }
    )
    outer_zip = make_zip_bytes(
        {
            "berat.xslt": xslt_bytes,
            "123-202501-KB-000.xml": kb_bytes,
            "123-202501-DR-000.xml": y_bytes,
            "nested/inner.zip": inner_zip,
        }
    )
    zip_path = tmp_path / "edefter_pack.zip"
    zip_path.write_bytes(outer_zip)

    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "sub-KB-1.xml").write_bytes(kb_bytes)

    sources, embedded_xslt, errs = discover_sources(tmp_path, recursive=False, all_xml=False)
    assert errs == []
    assert embedded_xslt == xslt_bytes
    assert [s.display_name for s in sources] == [
        "edefter_pack.zip::123-202501-KB-000.xml",
        "edefter_pack.zip::nested/inner.zip::2025/GIB-123-202501-YB-000.xml",
    ]
    assert read_xml_source_bytes(sources[1]) == yb_bytes

    all_sources, _, _ = discover_sources(tmp_path, recursive=True, all_xml=True)
    assert len(all_sources) == 5


def test_zip_bomb_protection(tmp_path: Path) -> None:
    zip_path = tmp_path / "bomb.zip"
    zip_path.write_bytes(make_zip_bytes({"123-202501-KB-0.xml": b"A" * 4096}))

    sources, _, _ = discover_sources(zip_path, max_decompressed_bytes=1024)
    with pytest.raises(ZipBombError):
        read_xml_source_bytes(sources[0], max_bytes=1024)


def test_parse_record_and_gib_dedup(tmp_path: Path) -> None:
    from berat2pdf.parser import XmlSource

    raw_unsigned = make_gib_xml(entries_type="ledger", gib_approved=False, encoding="cp1254")
    raw_signed = make_gib_xml(entries_type="ledger", gib_approved=True, encoding="utf-8")

    src_u = XmlSource(tmp_path / "edefter.zip", ("123-202501-KB-0.xml",))
    src_s = XmlSource(tmp_path / "edefter.zip", ("GIB-123-202501-KB-0.xml",))

    rec_u = parse_berat_record(src_u, decode_xml_bytes(raw_unsigned))
    rec_s = parse_berat_record(src_s, decode_xml_bytes(raw_signed))

    assert rec_s.book_and_period == "Kebir Defteri / 2025-Ocak"
    assert rec_s.creation_date_tr == "10.04.2025"
    assert rec_s.vkn == "6340432747"
    assert rec_s.source_zip == "edefter.zip"
    assert rec_u.is_gib_approved is False
    assert rec_s.is_gib_approved is True

    kept, dropped = deduplicate_gib_records([rec_u, rec_s], include_unsigned=False)
    assert dropped == 1
    assert len(kept) == 1 and kept[0].is_gib_approved is True

    kept_all, dropped_none = deduplicate_gib_records([rec_u, rec_s], include_unsigned=True)
    assert dropped_none == 0
    assert len(kept_all) == 2
