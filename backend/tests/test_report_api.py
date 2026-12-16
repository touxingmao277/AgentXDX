from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app.domain.models import Report
from backend.app.infrastructure.database import get_session
from backend.app.main import app


def test_report_is_viewable_and_exportable_in_three_formats():
    task_id = uuid4()
    report_row = Report(
        task_id=task_id,
        structured_content={"idea": "小团队任务管理", "sources": []},
        markdown="# 小团队任务管理\n\n## MVP 建议\n\n- 使用任务看板\n",
    )

    class FakeDatabase:
        async def scalar(self, _statement):
            return report_row

        async def get(self, _model, _identifier):
            return None

    async def override_db():
        yield FakeDatabase()

    app.dependency_overrides[get_session] = override_db
    try:
        with TestClient(app) as client:
            report = client.get(f"/api/tasks/{task_id}/report")
            assert report.status_code == 200
            assert report.json()["content"]["idea"] == "小团队任务管理"
            assert "使用任务看板" in report.json()["markdown"]

            markdown = client.get(f"/api/tasks/{task_id}/export?format=md")
            pdf = client.get(f"/api/tasks/{task_id}/export?format=pdf")
            word = client.get(f"/api/tasks/{task_id}/export?format=docx")
            assert markdown.status_code == pdf.status_code == word.status_code == 200
            assert markdown.text.startswith("# 小团队任务管理")
            assert pdf.content.startswith(b"%PDF-")
            assert word.content.startswith(b"PK")
    finally:
        app.dependency_overrides.clear()
