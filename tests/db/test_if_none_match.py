"""``If-None-Match: *`` on a PUT: create a document, never replace one.

Code under test: ``put_document()`` in ``ifdd/be/core/routers/nodes.py``; ``put()`` in
``ifdd/be/core/writes.py``.

Before
    A PUT creates or replaces, and the header was ignored. A client that chose an
    id for a new document could overwrite one that existed already.

After
    With ``If-None-Match: *`` (RFC 9110, section 13.1.2) the PUT writes only if
    the document has no version in this context yet; otherwise the answer is 412.
    A PUT without the header works as before.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from .test_context_access import BREAKER


@pytest.fixture
def breaker(api):
    api.put("b1", objName="Q1")
    return api


def put(api, uid, name, if_none_match="*", context="product"):
    document = {"@context": api.context(context), "@id": api.node_id(uid), "objName": name}
    headers = {"If-None-Match": if_none_match} if if_none_match else {}
    body = {"aspect": "product", "json": document}
    return api.client.put(api.path(uid), json=body, headers=headers)


def stored_name(api, uid="b1"):
    return api.get(uid).json()["product:objName"]


# --- new ------------------------------------------------------------------------------


def test_a_document_that_exists_is_not_replaced(breaker):
    answer = put(breaker, "b1", "Q2")

    assert answer.status_code == 412
    assert answer.json()["detail"] == "the document exists already"
    assert stored_name(breaker) == "Q1"
    assert len(breaker.rows("b1")) == 1


def test_of_many_clients_that_create_the_same_id_exactly_one_wins(api):
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda n: put(api, "b1", f"client {n}").status_code, range(24)))

    assert answers.count(201) == 1
    assert answers.count(412) == 23


def test_only_the_star_is_supported(breaker):
    """The backend has no ETags; to ignore one would promise a check that never ran."""
    assert put(breaker, "b1", "Q2", if_none_match='"abc"').status_code == 422
    assert stored_name(breaker) == "Q1"


# --- unchanged ------------------------------------------------------------------------


def test_a_new_document_is_created(breaker):
    assert put(breaker, "b2", "Q2").status_code == 201


def test_every_context_counts_on_its_own(breaker):
    assert put(breaker, "b1", "internal", context=BREAKER).status_code == 201


def test_without_the_header_a_put_replaces_as_before(breaker):
    assert put(breaker, "b1", "Q2", if_none_match=None).status_code == 200
    assert stored_name(breaker) == "Q2"
