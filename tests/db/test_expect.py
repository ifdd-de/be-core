"""``expect``: write only if the document is still what the client has seen.

Code under test: ``put()``, ``patch()`` and ``_check_expected()`` in
``ifdd/be/core/writes.py``.

Before
    The last write won. Two people open the same document, both save, and the
    change of the first one is gone without a word to anybody.

After
    A client may send ``expect`` with the values it has seen. If one of them has
    changed, the answer is 412 with the name of the field and nothing is written.
    The comparison and the write are one step under one lock. Without ``expect``
    everything stays as it was.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from .test_context_access import BREAKER

BOTH_METHODS = pytest.mark.parametrize("method", ["PUT", "PATCH"])


@pytest.fixture
def breaker(api):
    api.put("b1", objName="Q1", vendor="ACME", hasPart=[api.node_id("x"), api.node_id("y")])
    return api


def write(api, method, fields, expect=None, uid="b1", context="product"):
    body = {
        "aspect": "product",
        "json": {"@context": api.context(context), "@id": api.node_id(uid), **fields},
    }
    if expect is not None:
        body["expect"] = expect
    return api.client.request(method, api.path(uid), json=body)


def stored_name(api):
    return api.get("b1").json()["product:objName"]


# --- new: the condition ---------------------------------------------------------------


@BOTH_METHODS
def test_the_change_of_somebody_else_is_not_overwritten(breaker, method):
    """The story behind it: two people open the document, both save."""
    seen_by_both = {"objName": "Q1"}

    first = write(breaker, method, {"objName": "renamed by Ada"}, expect=seen_by_both)
    second = write(breaker, method, {"objName": "renamed by Bob"}, expect=seen_by_both)

    assert first.status_code == 200
    assert second.status_code == 412
    assert second.json()["detail"] == "changed in the meantime: objName"
    assert stored_name(breaker) == "renamed by Ada"


@BOTH_METHODS
@pytest.mark.parametrize(
    ("expect", "field"),
    [({"objName": "other"}, "objName"), ({"vendor": None}, "vendor"), ({"description": "x"}, "description")],
    ids=["another value", "expected absent, is there", "expected there, is absent"],
)
def test_the_answer_names_the_field_and_nothing_is_written(breaker, method, expect, field):
    answer = write(breaker, method, {"objName": "Q2"}, expect=expect)

    assert answer.status_code == 412
    assert field in answer.json()["detail"]
    assert stored_name(breaker) == "Q1"
    assert len(breaker.rows("b1")) == 1


def test_two_people_may_change_different_fields(breaker):
    """Only the fields named count, not the document as a whole."""
    assert write(breaker, "PATCH", {"objName": "Q2"}, expect={"objName": "Q1"}).status_code == 200
    assert write(breaker, "PATCH", {"vendor": "Volt"}, expect={"vendor": "ACME"}).status_code == 200


def test_of_many_writers_at_once_exactly_one_wins(breaker):
    def take(number):
        fields = {"vendor": f"writer {number}"}
        return write(breaker, "PATCH", fields, expect={"vendor": "ACME"}).status_code

    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(take, range(24)))

    assert answers.count(200) == 1
    assert answers.count(412) == 23


def test_a_document_that_is_not_there_cannot_be_as_expected(api):
    assert write(api, "PUT", {"objName": "Q2"}, expect={"objName": "Q1"}).status_code == 412
    assert api.rows("b1") == []


# --- new: how values are compared -----------------------------------------------------


def test_lists_are_compared_as_a_whole(breaker):
    x, y, z = (breaker.node_id(name) for name in "xyz")
    assert write(breaker, "PATCH", {"hasPart": [x, z]}, expect={"hasPart": [x]}).status_code == 412
    assert write(breaker, "PATCH", {"hasPart": [x, y, z]}, expect={"hasPart": [x, y]}).status_code == 200


def test_a_list_of_one_equals_the_value_alone(api):
    """The backend stores ``[x]`` as ``x``; a client may expect either."""
    x = api.node_id("x")
    api.put("b1", objName="Q1", hasPart=[x])
    for expected in ([x], x):
        assert write(api, "PATCH", {"objName": "Q2"}, expect={"hasPart": expected}).status_code == 200
    assert write(api, "PATCH", {"objName": "Q3"}, expect={"hasPart": [x, x + "2"]}).status_code == 412


@pytest.mark.parametrize(
    "expect",
    [{"@id": "x"}, {"c_created": "2020-01-01T00:00:00Z"}, {"nonsense": "x"}],
    ids=["JSON-LD keyword", "metadata", "not in the context"],
)
def test_a_condition_that_makes_no_sense_is_refused(breaker, expect):
    assert write(breaker, "PATCH", {"objName": "Q2"}, expect=expect).status_code == 422
    assert stored_name(breaker) == "Q1"


# --- unchanged ------------------------------------------------------------------------


@BOTH_METHODS
def test_a_write_goes_through_when_nothing_has_changed(breaker, method):
    seen = {"objName": "Q1", "description": None}
    assert write(breaker, method, {"objName": "Q2"}, expect=seen).status_code == 200
    assert stored_name(breaker) == "Q2"


@BOTH_METHODS
def test_without_expect_the_last_write_wins_as_before(breaker, method):
    assert write(breaker, method, {"objName": "Q2"}).status_code == 200
    assert write(breaker, method, {"objName": "Q3"}).status_code == 200
    assert stored_name(breaker) == "Q3"


def test_a_change_in_another_context_does_not_count(breaker):
    assert write(breaker, "PUT", {"objName": "internal"}, context=BREAKER).status_code == 201
    assert write(breaker, "PATCH", {"objName": "Q2"}, expect={"objName": "Q1"}).status_code == 200


def test_patching_a_document_that_is_not_there_is_a_404(api):
    assert write(api, "PATCH", {"objName": "Q2"}, expect={"objName": "Q1"}).status_code == 404
