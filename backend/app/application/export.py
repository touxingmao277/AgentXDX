from io import BytesIO
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Pt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer


def to_docx(markdown: str) -> bytes:
    document = Document()
    document.styles["Normal"].font.name = "Microsoft YaHei"
    document.styles["Normal"].font.size = Pt(10)
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("### "):
            document.add_heading(stripped[4:], level=2)
        elif stripped.startswith("## "):
            document.add_heading(stripped[3:], level=1)
        elif stripped.startswith("# "):
            document.add_heading(stripped[2:], level=0)
        elif stripped.startswith("- "):
            document.add_paragraph(stripped[2:], style="List Bullet")
        else:
            document.add_paragraph(stripped.replace("**", ""))
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def to_pdf(markdown: str) -> bytes:
    # 使用 ReportLab 内置简体中文 CID 字体，避免要求用户手动安装本地字体。
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "CJKBody",
        parent=styles["BodyText"],
        fontName="STSong-Light",
        fontSize=10,
        leading=16,
        textColor=colors.HexColor("#1d1d1f"),
        spaceAfter=8,
    )
    heading = ParagraphStyle(
        "CJKHeading",
        parent=body,
        fontSize=17,
        leading=23,
        spaceBefore=12,
        spaceAfter=8,
    )
    story = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped:
            story.append(Spacer(1, 4))
            continue
        level = len(stripped) - len(stripped.lstrip("#"))
        text = stripped[level:].strip() if level else stripped
        text = text.removeprefix("- ").replace("**", "")
        # 避免 Markdown/XML 符号破坏 PDF 段落，同时保持原始报告中的文字可读。
        story.append(Paragraph(escape(text), heading if level else body))
    output = BytesIO()
    SimpleDocTemplate(output, pagesize=A4, title="竞品调研报告").build(story)
    return output.getvalue()
