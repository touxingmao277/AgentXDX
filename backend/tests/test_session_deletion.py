from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from backend.app.api.sessions import delete_session


async def test_running_research_cannot_be_deleted():
    class Rows:
        def scalar_one_or_none(self):
            return object()

        def scalars(self):
            return self

        def all(self):
            return [SimpleNamespace(status="running")]

    class Database:
        async def execute(self, statement):
            return Rows()

    with pytest.raises(HTTPException) as error:
        await delete_session(uuid4(), Database())
    assert error.value.status_code == 409
    assert "正在进行" in error.value.detail
