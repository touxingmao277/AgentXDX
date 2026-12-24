from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from backend.app.api.sessions import delete_session


async def test_running_research_cannot_be_deleted():
    class Database:
        async def get(self, model, session_id, *, with_for_update):
            assert with_for_update is True
            return object()

        async def scalars(self, statement):
            return SimpleNamespace(all=lambda: [SimpleNamespace(status="running")])

    with pytest.raises(HTTPException) as error:
        await delete_session(uuid4(), Database())
    assert error.value.status_code == 409
    assert "正在进行" in error.value.detail
