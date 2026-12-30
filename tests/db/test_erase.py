"""``DELETE /{segment}/{id}/versions``: remove a document with its history.

Code under test: ``erase_document()`` in ``ifdd/be/core/routers/nodes.py``;
``erase()`` in ``ifdd/be/core/writes.py``; ``erase_versions()`` and
``stored_keys_at_path()`` in ``ifdd/be/core/repository.py``.

Before
    ``DELETE /{segment}/{id}`` ends the validity of a document and keeps every
    version. That is right for the daily work, but there was no way to remove
    data that must not be kept, for example values stored by mistake or after their
    retention period. Only SQL on the server could do it.

After
    The new endpoint removes every version in every context. It needs a role of
    its own (see ``test_auth.py``), so nobody who may write today can do it.
"""

import pytest

from .conftest import sql
from .test_context_access import BREAKER, GRID_ONLY, NO_DOMAIN, put_in


@pytest.fixture
def breaker(api):
    """A document with a past: two vendors, and a domain context that has ended."""
    api.put("q1", objName="Breaker Q1", vendor="old vendor")
    api.put("q1", objName="Breaker Q1", vendor="new vendor")
    put_in(api, "q1", BREAKER, serialNumber="secret")
    api.client.delete(api.path("q1"), params={"context": api.context(BREAKER)})
    api.put("q2", objName="Breaker Q2")
    return api


def everything_stored() -> str:
    """The whole table as text, retired versions included."""
    return str(sql("SELECT json, expanded FROM nodes"))


def erase(api, uid):
    return api.client.delete(f"{api.path(uid)}/versions")


# --- new: erasing ---------------------------------------------------------------------


def test_nothing_of_the_document_is_left(breaker):
    versions = len(breaker.rows("q1"))

    answer = erase(breaker, "q1")

    assert answer.status_code == 200
    assert answer.json() == {"message": "Erased", "versions": versions}
    for trace in ("Breaker Q1", "vendor", "secret"):
        assert trace not in everything_stored()


def test_a_document_that_was_deleted_before_can_be_erased(breaker):
    breaker.delete("q1")
    assert breaker.get("q1").status_code == 404

    assert erase(breaker, "q1").status_code == 200
    assert breaker.rows("q1") == []


def test_other_documents_stay(breaker):
    erase(breaker, "q1")
    assert breaker.get("q2").json()["product:objName"] == "Breaker Q2"


def test_the_id_is_free_again_and_starts_without_a_past(breaker):
    erase(breaker, "q1")
    assert breaker.put("q1", objName="new").status_code == 201
    assert len(breaker.rows("q1")) == 1


def test_an_unknown_document_is_a_404(breaker):
    answer = erase(breaker, "unknown")
    assert (answer.status_code, answer.json()["detail"]) == (404, "Node not found")


def test_an_unknown_aspect_is_a_404(breaker):
    answer = breaker.client.delete("/nothing/q1/versions")
    assert (answer.status_code, answer.json()["detail"]) == (404, "Unknown aspect")


def test_it_works_without_versioning_too(make_api):
    with make_api(IFDD_VERSIONING=False) as api:
        api.put("q1", objName="a")
        assert erase(api, "q1").json()["versions"] == 1


# --- new: all or nothing --------------------------------------------------------------


def test_a_context_the_client_may_not_use_stops_it_and_nothing_goes_in_part(breaker, make_api):
    """The breaker context has ended; its history still counts."""
    before = len(breaker.rows("q1"))

    with make_api(**NO_DOMAIN) as stranger:
        assert erase(stranger, "q1").status_code == 403
    assert len(breaker.rows("q1")) == before

    with make_api(**GRID_ONLY) as entitled:
        assert erase(entitled, "q1").status_code == 200


def test_the_log_names_the_document_but_not_its_content(breaker, caplog):
    """The log must not become the next copy of what was erased."""
    with caplog.at_level("INFO"):
        erase(breaker, "q1")

    [line] = [r.getMessage() for r in caplog.records if "Erased" in r.getMessage()]
    assert "/products/q1" in line
    assert "Breaker Q1" not in line


# --- unchanged: DELETE keeps the history ----------------------------------------------


def test_delete_still_keeps_every_version(breaker):
    assert breaker.delete("q1").status_code == 200
    assert breaker.get("q1").status_code == 404
    assert "old vendor" in everything_stored()
    assert "secret" in everything_stored()
