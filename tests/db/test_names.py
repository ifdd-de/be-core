"""``POST /names``: what objects are called, for the UI of another backend.

Code under test: ``names()`` in ``ifdd/be/core/routers/names.py``; ``names_of()`` in
``ifdd/be/core/repository.py``.

Before
    Backends may refer to each other's objects. The UI of one backend could show
    such a reference only as a bare address, or it needed a token that could read
    all documents of the other backend.

After
    ``POST /names`` answers ``@id`` and ``objName`` for ids the client already
    knows, and nothing else: no list, no search, no other field. It needs a role
    of its own that opens no other endpoint (see ``test_auth.py``).
"""

import pytest

from .test_context_access import BREAKER, put_in


def ask(api, *ids):
    return api.client.post("/names", json={"ids": list(ids)})


# --- the answer -----------------------------------------------------------------------


def test_it_has_id_and_name_and_no_other_field(api):
    api.put("p1", objName="Breaker Q1", vendor="ACME")

    answer = ask(api, api.node_id("p1"))

    assert answer.status_code == 200
    assert answer.json() == [{"@id": api.node_id("p1"), "objName": "Breaker Q1"}]


def test_one_request_may_ask_for_objects_of_several_aspects(api):
    breaker, station = api.node_id("p1"), api.node_id("l1", "location")
    api.put("p1", objName="Breaker Q1")
    api.put("l1", "location", objName="Station A")

    answer = ask(api, breaker, station).json()

    assert {entry["@id"]: entry["objName"] for entry in answer} == {
        breaker: "Breaker Q1",
        station: "Station A",
    }


def test_only_the_objects_asked_for_are_answered(api):
    api.put("p1", objName="Breaker Q1")
    api.put("p2", objName="Breaker Q2")
    assert [entry["objName"] for entry in ask(api, api.node_id("p1")).json()] == ["Breaker Q1"]


def test_the_current_name_counts(api):
    api.put("p1", objName="old name")
    api.put("p1", objName="new name")
    assert ask(api, api.node_id("p1")).json()[0]["objName"] == "new name"


def test_names_are_not_cached(api):
    assert ask(api, api.node_id("p1")).headers["cache-control"] == "no-store"


# --- what stays hidden ----------------------------------------------------------------


def test_unknown_deleted_and_nameless_objects_look_the_same(api):
    """The answer does not tell whether an object exists."""
    api.put("deleted", objName="gone")
    api.delete("deleted")
    api.put("nameless", vendor="ACME")

    ids = [api.node_id(uid) for uid in ("unknown", "deleted", "nameless")]

    answer = ask(api, *ids)
    assert (answer.status_code, answer.json()) == (200, [])


def test_a_name_in_a_domain_context_stays_there(api):
    """Not even a client that may read the domain gets it here."""
    api.put("p1", vendor="ACME")
    put_in(api, "p1", BREAKER, objName="internal name")
    assert ask(api, api.node_id("p1")).json() == []


# --- limits ---------------------------------------------------------------------------


@pytest.mark.parametrize(("count", "status"), [(0, 422), (1, 200), (500, 200), (501, 422)])
def test_one_to_500_ids_per_request(api, count, status):
    ids = [api.node_id(f"p{number}") for number in range(count)]
    assert ask(api, *ids).status_code == status
