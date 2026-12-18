"""Shared test helpers for e-Defter Berat XML and ZIP fixtures."""

from __future__ import annotations

import io
import zipfile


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
