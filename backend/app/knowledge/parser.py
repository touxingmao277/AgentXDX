"""保留来源边界，禁止跨页、跨标题拼接证据。"""

import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.table import Table
from pypdf import PdfReader

MAX_BYTES = 10 * 1024 * 1024


class InvalidDocument(ValueError):
    pass


@dataclass(frozen=True)
class Passage:
    page: int | None
    section: str
    text: str


def validate(title: str, raw: bytes):
    suffix = Path(title).suffix.lower()
    if not raw or len(raw) > MAX_BYTES or not 1 <= len(title) <= 240:
        raise InvalidDocument("文件不能为空，最大 10 MB，文件名最长 240 字符")
    if suffix == ".pdf" and raw.startswith(b"%PDF-"):
        return
    if suffix == ".docx":
        try:
            with ZipFile(BytesIO(raw)) as archive:
                if (
                    len(archive.filelist) > 2000
                    or sum(i.file_size for i in archive.filelist) > 50 * 1024 * 1024
                ):
                    raise InvalidDocument("DOCX 解压后超出限制")
                if "word/document.xml" in archive.namelist():
                    return
        except BadZipFile:
            pass
    if suffix == ".md" and not raw.startswith(b"%PDF-") and b"\0" not in raw:
        try:
            raw.decode("utf-8-sig")
            return
        except UnicodeError:
            pass
    raise InvalidDocument("仅支持文本型 PDF、DOCX 和 UTF-8 编码的 MD，请核对文件格式")


def _lines(suffix, raw):
    if suffix == ".docx":
        for block in Document(BytesIO(raw)).iter_inner_content():
            if isinstance(block, Table):
                for row in block.rows:
                    yield None, False, " | ".join(c.text for c in row.cells)
            else:
                yield None, bool(re.match(r"Heading|标题|Title", block.style.name)), block.text
    elif suffix == ".md":
        fenced = False
        for line in raw.decode("utf-8-sig").splitlines():
            if line.lstrip().startswith(("```", "~~~")):
                fenced = not fenced
            heading = not fenced and re.match(r"^ {0,3}#{1,6}\s+", line)
            yield None, bool(heading), line[heading.end() :] if heading else line
    else:
        pdf = PdfReader(BytesIO(raw))
        if pdf.is_encrypted or len(pdf.pages) > 300:
            raise InvalidDocument("请上传未加密且不超过 300 页的 PDF")
        for i, page in enumerate(pdf.pages, 1):
            for line in page.extract_text().splitlines():
                heading = len(line) < 65 and re.match(
                    r"^(?:第[一二三四五六七八九十\d]+[章节]|\d{1,3}(?:\.\d+)*[、.\s]+)\S",
                    line.strip(),
                )
                yield i, bool(heading), line


def parse(title, raw):
    validate(title, raw)
    passages = []
    page = None
    section = ""
    lines = []
    size = 0
    for number, heading, line in _lines(Path(title).suffix.lower(), raw):
        line = re.sub(r"[\x00-\x08\x0b-\x1f]", "", line).strip()
        if not line:
            continue
        size += len(line)
        if size > 500000:
            raise InvalidDocument("正文超过 50 万字符，请分卷上传")
        if heading or number != page:
            if lines:
                passages.append(Passage(page, section, "\n".join(lines)))
                lines = []
            page = number
        if heading:
            section = line[:240]
            if len(line) <= 240:
                continue
        lines.append(line)
    if lines:
        passages.append(Passage(page, section, "\n".join(lines)))
    if not passages:
        raise InvalidDocument("没有可提取的正文，暂不支持扫描件或纯图片")
    return passages


def split(passages, size, overlap):
    if not 0 <= overlap < size // 2:
        raise InvalidDocument("切分重叠长度应小于片段长度的一半")
    chunks = []
    for part in passages:
        start = 0
        while start < len(part.text):
            end = start + size
            if end < len(part.text):
                # 优先在后半段找自然段，再找句末，最后按字数截断。
                for marks in ("\n", "。！？；.!?"):
                    cut = max(part.text.rfind(m, start + size // 2, end) for m in marks)
                    if cut >= 0:
                        end = cut + 1
                        break
            chunks.append(Passage(part.page, part.section, part.text[start:end]))
            if len(chunks) > 2000:
                raise InvalidDocument("文档片段超过 2000 个，请分卷上传")
            if end >= len(part.text):
                break
            start = end - overlap
    return chunks
