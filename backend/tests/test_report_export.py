from io import BytesIO
from zipfile import ZipFile

from backend.app.application.export import to_docx, to_pdf


def test_chinese_markdown_exports_as_pdf_and_docx():
    markdown = "# 小团队任务管理\n\n## MVP 建议\n\n- 使用任务看板\n"
    pdf = to_pdf(markdown)
    docx = to_docx(markdown)

    assert pdf.startswith(b"%PDF-")
    assert len(pdf) > 1000
    with ZipFile(BytesIO(docx)) as package:
        document_xml = package.read("word/document.xml").decode("utf-8")
    assert "小团队任务管理" in document_xml
    assert "使用任务看板" in document_xml
