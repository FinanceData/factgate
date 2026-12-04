"""1단계(망 안): 문서를 블록(본문 문단 / 표)으로 읽는다.

지원 형식: TXT·MD, DOCX, PDF, XLSX, HWPX, HWP(5.x).
- 본문 문단은 'text'(비정형), 표·시트는 'table'(정형) 블록이 된다.
- MVP에서는 text 블록만 주장 추출 대상이다. table 블록의 정형 합성(SDV)은 P1(IN-11).
- HWP는 OLE 컨테이너의 BodyText 레코드에서 문단 텍스트를 직접 읽는다. 배포용(암호화) 문서는 읽지 못한다.
"""
from __future__ import annotations

import hashlib
import io
import re
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

SUPPORTED = {".txt", ".md", ".docx", ".pdf", ".xlsx", ".hwpx", ".hwp"}


class IngestError(ValueError):
    pass


@dataclass
class Block:
    kind: str  # "text" | "table"
    location: str
    text: str


@dataclass
class IngestedDoc:
    filename: str
    fmt: str
    sha256: str
    blocks: list[Block] = field(default_factory=list)

    @property
    def text_blocks(self) -> list[Block]:
        return [b for b in self.blocks if b.kind == "text"]

    @property
    def table_blocks(self) -> list[Block]:
        return [b for b in self.blocks if b.kind == "table"]


def _clean(s: str) -> str:
    return re.sub(r"[ \t ]+", " ", s).strip()


def _paragraphs(text: str, prefix: str) -> list[Block]:
    """빈 줄로 나뉜 문단. 빈 줄이 없으면 줄 단위."""
    text = text.replace("\r\n", "\n")
    parts = re.split(r"\n\s*\n", text) if re.search(r"\n\s*\n", text) else text.split("\n")
    out = []
    for p in parts:
        p = _clean(p.replace("\n", " "))
        if p:
            out.append(Block("text", f"{prefix}{len(out) + 1}", p))
    return out


# ---------------- 형식별 읽기 ----------------

def _read_txt(data: bytes) -> list[Block]:
    for enc in ("utf-8-sig", "cp949"):
        try:
            return _paragraphs(data.decode(enc), "p")
        except UnicodeDecodeError:
            continue
    raise IngestError("텍스트 인코딩을 알 수 없습니다 (UTF-8, CP949만 지원)")


def _read_docx(data: bytes) -> list[Block]:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(io.BytesIO(data))
    blocks: list[Block] = []
    np = nt = 0
    for child in d.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            t = _clean(Paragraph(child, d).text)
            if t:
                np += 1
                blocks.append(Block("text", f"p{np}", t))
        elif tag == "tbl":
            nt += 1
            rows = [" | ".join(_clean(c.text) for c in r.cells) for r in Table(child, d).rows]
            blocks.append(Block("table", f"table{nt}", "\n".join(rows)))
    return blocks


def _read_pdf(data: bytes) -> list[Block]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise IngestError("암호가 걸린 PDF는 읽을 수 없습니다")
        blocks: list[Block] = []
        for i, page in enumerate(reader.pages, 1):
            blocks += _paragraphs(page.extract_text() or "", f"page{i}:p")
    except IngestError:
        raise
    except Exception as e:  # noqa: BLE001
        raise IngestError(f"PDF를 읽지 못했습니다: {e}") from e
    if not blocks:
        raise IngestError("PDF에서 텍스트를 찾지 못했습니다 (스캔 이미지 PDF는 OCR 후 올려 주세요)")
    return blocks


def _read_xlsx(data: bytes) -> list[Block]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    blocks = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(values_only=True):
            cells = ["" if v is None else str(v) for v in row]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            blocks.append(Block("table", f"sheet:{ws.title}", "\n".join(rows)))
    return blocks


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _hwpx_text(el: ET.Element) -> str:
    return _clean("".join(t.text or "" for t in el.iter() if _local(t.tag) == "t"))


def _read_hwpx(data: bytes) -> list[Block]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise IngestError("HWPX 파일이 아닙니다") from e
    sections = sorted((n for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)),
                      key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[-1]).group()))
    if not sections:
        raise IngestError("HWPX 본문(Contents/section*.xml)이 없습니다")
    blocks: list[Block] = []
    np = nt = 0
    for si, name in enumerate(sections):
        root = ET.fromstring(z.read(name))
        for p in (c for c in root if _local(c.tag) == "p"):
            tables = [e for e in p.iter() if _local(e.tag) == "tbl"]
            if tables:
                for tbl in tables:
                    nt += 1
                    rows = [" | ".join(_hwpx_text(tc) for tc in tr if _local(tc.tag) == "tc")
                            for tr in tbl.iter() if _local(tr.tag) == "tr"]
                    blocks.append(Block("table", f"sec{si}:table{nt}", "\n".join(rows)))
            else:
                t = _hwpx_text(p)
                if t:
                    np += 1
                    blocks.append(Block("text", f"sec{si}:p{np}", t))
    return blocks


# HWP 5.x 레코드: 헤더 32비트 = tag(10) | level(10) | size(12), size가 0xFFF면 다음 4바이트가 크기
HWPTAG_PARA_TEXT = 67
_CHAR_CONTROLS = {0, 10, 13} | set(range(24, 32))  # 1 wchar 차지, 나머지 제어 문자(<32)는 8 wchar


def hwp_records(stream: bytes):
    pos = 0
    while pos + 4 <= len(stream):
        (header,) = struct.unpack_from("<I", stream, pos)
        pos += 4
        tag, level, size = header & 0x3FF, (header >> 10) & 0x3FF, (header >> 20) & 0xFFF
        if size == 0xFFF:
            (size,) = struct.unpack_from("<I", stream, pos)
            pos += 4
        yield tag, level, stream[pos:pos + size]
        pos += size


def hwp_para_text(payload: bytes) -> str:
    out, i, n = [], 0, len(payload) // 2
    while i < n:
        (code,) = struct.unpack_from("<H", payload, i * 2)
        if code >= 32:
            out.append(chr(code))
            i += 1
        elif code in _CHAR_CONTROLS:
            if code in (10, 13):
                out.append("\n")
            elif code in (30, 31):
                out.append(" ")
            i += 1
        else:
            i += 8  # 인라인·확장 제어(표, 그림, 각주 등)
    return "".join(out)


def _read_hwp(data: bytes) -> list[Block]:
    import olefile

    if not olefile.isOleFile(io.BytesIO(data)):
        raise IngestError("HWP(5.x) 파일이 아닙니다. 한/글에서 HWPX나 PDF로 저장해 올려 주세요")
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        header = ole.openstream("FileHeader").read()
        flags = struct.unpack_from("<I", header, 36)[0]
        compressed, encrypted, distribution = bool(flags & 1), bool(flags & 2), bool(flags & 4)
        if encrypted or distribution:
            raise IngestError("암호화·배포용 HWP는 읽을 수 없습니다. 원본을 HWPX나 PDF로 저장해 올려 주세요")
        sections = sorted((e for e in ole.listdir() if len(e) == 2 and e[0] == "BodyText" and e[1].startswith("Section")),
                          key=lambda e: int(e[1][7:]))
        blocks: list[Block] = []
        for si, entry in enumerate(sections):
            raw = ole.openstream(entry).read()
            body = zlib.decompress(raw, -15) if compressed else raw
            np = 0
            for tag, _level, payload in hwp_records(body):
                if tag == HWPTAG_PARA_TEXT:
                    t = _clean(hwp_para_text(payload).replace("\n", " "))
                    if t:
                        np += 1
                        blocks.append(Block("text", f"sec{si}:p{np}", t))
        return blocks
    except IngestError:
        raise
    except Exception as e:  # noqa: BLE001
        raise IngestError(f"HWP를 읽지 못했습니다({e}). HWPX나 PDF로 저장해 올려 주세요") from e
    finally:
        ole.close()


READERS = {".txt": _read_txt, ".md": _read_txt, ".docx": _read_docx, ".pdf": _read_pdf,
           ".xlsx": _read_xlsx, ".hwpx": _read_hwpx, ".hwp": _read_hwp}


def ingest_bytes(filename: str, data: bytes) -> IngestedDoc:
    ext = Path(filename).suffix.lower()
    if ext not in READERS:
        raise IngestError(f"지원하지 않는 형식입니다: {ext or '(확장자 없음)'}. 지원: {', '.join(sorted(SUPPORTED))}")
    blocks = READERS[ext](data)
    if not blocks:
        raise IngestError("문서에서 내용을 찾지 못했습니다")
    return IngestedDoc(Path(filename).name, ext.lstrip("."), hashlib.sha256(data).hexdigest(), blocks)


def ingest_file(path: str | Path) -> IngestedDoc:
    p = Path(path)
    return ingest_bytes(p.name, p.read_bytes())
