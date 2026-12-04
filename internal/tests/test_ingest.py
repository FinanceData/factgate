"""문서 형식별 수집 테스트. 테스트 문서는 그 자리에서 만든다."""
import io
import struct
import zipfile
import zlib

import pytest

from factgate_internal.ingest import HWPTAG_PARA_TEXT, IngestError, hwp_para_text, hwp_records, ingest_bytes

S1 = "2026년 11월 한국은행은 기준금리를 연 3.25%로 올렸다."
S2 = "당행 김OO 팀장은 금리 영향이 제한적이라고 보고하였다."


def test_txt_paragraphs_and_cp949():
    d = ingest_bytes("a.txt", f"{S1}\n{S2}\n".encode("cp949"))
    assert [b.text for b in d.text_blocks] == [S1, S2]
    assert d.blocks[0].location == "p1"


def test_docx_keeps_order_and_splits_tables():
    import docx
    doc = docx.Document()
    doc.add_paragraph(S1)
    t = doc.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "구분", "연체율"
    t.cell(1, 0).text, t.cell(1, 1).text = "중소기업", "0.85%"
    doc.add_paragraph(S2)
    buf = io.BytesIO()
    doc.save(buf)
    d = ingest_bytes("r.docx", buf.getvalue())
    assert [b.kind for b in d.blocks] == ["text", "table", "text"]
    assert "중소기업 | 0.85%" in d.table_blocks[0].text


def test_xlsx_is_structured():
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "지표"
    ws.append(["구분", "값"])
    ws.append(["기준금리", 3.25])
    buf = io.BytesIO()
    wb.save(buf)
    d = ingest_bytes("m.xlsx", buf.getvalue())
    assert d.text_blocks == [] and d.table_blocks[0].location == "sheet:지표"
    assert "기준금리 | 3.25" in d.table_blocks[0].text


def _minimal_pdf(text: str) -> bytes:
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def test_pdf_text():
    d = ingest_bytes("p.pdf", _minimal_pdf("Base rate was raised to 3.25 percent."))
    assert d.text_blocks[0].text == "Base rate was raised to 3.25 percent."
    assert d.text_blocks[0].location == "page1:p1"


def test_pdf_without_text_is_rejected():
    with pytest.raises(IngestError):
        ingest_bytes("p.pdf", b"%PDF-1.4 garbage")


def test_hwpx_paragraphs_and_tables():
    ns = 'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"'
    xml = (f'<hs:sec {ns}>'
           f'<hp:p><hp:run><hp:t>{S1}</hp:t></hp:run></hp:p>'
           '<hp:p><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList><hp:p><hp:run><hp:t>구분</hp:t></hp:run></hp:p></hp:subList></hp:tc>'
           '<hp:tc><hp:subList><hp:p><hp:run><hp:t>값</hp:t></hp:run></hp:p></hp:subList></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>'
           f'<hp:p><hp:run><hp:t>{S2[:10]}</hp:t></hp:run><hp:run><hp:t>{S2[10:]}</hp:t></hp:run></hp:p>'
           '</hs:sec>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/section0.xml", xml)
    d = ingest_bytes("h.hwpx", buf.getvalue())
    assert [b.kind for b in d.blocks] == ["text", "table", "text"]
    assert d.blocks[2].text == S2
    assert d.table_blocks[0].text == "구분 | 값"


def _record(tag: int, payload: bytes, level: int = 0) -> bytes:
    size = len(payload)
    if size < 0xFFF:
        return struct.pack("<I", tag | (level << 10) | (size << 20)) + payload
    return struct.pack("<I", tag | (level << 10) | (0xFFF << 20)) + struct.pack("<I", size) + payload


def test_hwp_record_and_para_text_parsing():
    # 확장 제어(표, 코드 11)는 8 wchar를 차지하므로 건너뛴다
    ctrl = struct.pack("<H", 11) + b"\x00" * 14
    text = ctrl + S1.encode("utf-16-le") + struct.pack("<H", 13)
    long_text = ("가" * 3000).encode("utf-16-le")  # 크기 0xFFF 이상 → 확장 크기 필드
    stream = _record(66, b"\x00" * 22) + _record(HWPTAG_PARA_TEXT, text) + _record(HWPTAG_PARA_TEXT, long_text, 1)
    recs = list(hwp_records(zlib.decompress(zlib.compress(stream)[2:-4], -15) if False else stream))
    assert [r[0] for r in recs] == [66, HWPTAG_PARA_TEXT, HWPTAG_PARA_TEXT]
    assert hwp_para_text(recs[1][2]).strip() == S1
    assert len(hwp_para_text(recs[2][2])) == 3000


def test_non_ole_hwp_is_rejected_with_guidance():
    with pytest.raises(IngestError, match="HWPX나 PDF"):
        ingest_bytes("a.hwp", b"not an ole file")


def test_unsupported_extension():
    with pytest.raises(IngestError, match="지원하지 않는"):
        ingest_bytes("a.pptx", b"x")
