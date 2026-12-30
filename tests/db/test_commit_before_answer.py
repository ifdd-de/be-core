"""The answer to a write leaves only after its transaction is committed.

Code under test: ``get_db()`` in ``ifdd/be/core/db/session.py``; ``put_document()``,
``patch_document()`` and ``delete_document()`` in ``ifdd/be/core/routers/nodes.py``.

Before
    FastAPI sent the answer first and committed afterwards. A client that read
    right after its write could get the old state, because the read runs on
    another connection and often in another worker. A commit that failed was
    reported as a success.

After
    The commit comes first. The client hears "done" only when it is done.

The race itself is rare and depends on timing. These tests therefore record the
order of the two events, which is the same in every run.
"""

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

UID = "0f5a9d3e-7d1b-4f53-9b54-2f2b1a3c4d5e"

WRITES = {
    "put": lambda api: api.put(UID, objName="Breaker Q2"),
    "patch": lambda api: api.patch(UID, objName="Breaker Q3"),
    "delete": lambda api: api.delete(UID),
}


@pytest.fixture
def events(api, monkeypatch):
    """What happens, in this order: "commit" and "answer <status>"."""
    recorded = []
    router_class = type(api.client.app.router)
    commit, handle = AsyncSession.commit, router_class.__call__

    async def recording_commit(self):
        await commit(self)
        recorded.append("commit")

    async def recording_handle(self, scope, receive, send):
        async def recording_send(message):
            if message["type"] == "http.response.start":
                recorded.append(f"answer {message['status']}")
            await send(message)

        await handle(self, scope, receive, recording_send)

    monkeypatch.setattr(AsyncSession, "commit", recording_commit)
    monkeypatch.setattr(router_class, "__call__", recording_handle)
    return recorded


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES)
def test_the_commit_comes_before_the_answer(api, events, write):
    assert api.put(UID, objName="Breaker Q1").status_code == 201
    events.clear()

    assert write(api).status_code == 200

    assert events == ["commit", "answer 200"]


def test_a_failed_commit_is_not_reported_as_a_success(api, events, monkeypatch):
    async def connection_lost(self):
        raise OperationalError("COMMIT", {}, Exception("connection lost"))

    monkeypatch.setattr(AsyncSession, "commit", connection_lost)

    # The test client raises what a server answers with 500.
    with pytest.raises(OperationalError):
        api.put(UID, objName="Breaker Q1")

    # Before the change "answer 201" had left already when the commit failed.
    assert events == []
    assert api.rows(UID) == []
