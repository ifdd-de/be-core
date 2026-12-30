"""``filter=<field>=<value>``: lists by any field of the document.

Code under test: ``field_filters()`` in ``ifdd/be/core/routers/params.py``;
``has_value()`` in ``ifdd/be/core/repository.py``; ``collection_endpoint()`` in
``ifdd/be/core/routers/aspects.py``.

Before
    A list could be narrowed by ``type_id``, ``scope_id`` and the full-text
    ``query`` only. ``filter`` was an unknown parameter and silently ignored: the
    client got every document and had to sort out the rest itself.

After
    ``filter`` may name any field of the document, may be repeated, and goes
    together with the other parameters. The database does the work with the GIN
    index that exists already (see ``test_query_plans.py``).
"""

import pytest

from .test_context_access import BREAKER, put_in


@pytest.fixture
def grid(api):
    """Three products in two stations; B has A and C as its parts."""
    north, south = api.node_id("north", "location"), api.node_id("south", "location")
    api.put("a", objName="A", vendor="ACME", containedIn=north)
    api.put("b", objName="B", vendor="ACME", containedIn=south,
            hasPart=[api.node_id("a"), api.node_id("c")])
    api.put("c", objName="C", vendor="O'Neil = Söhne", containedIn=north)
    return api


def names(api, *filters, **params):
    """The names of the documents found; the total of the header must agree."""
    query = [("filter", text) for text in filters] + list(params.items())
    answer = api.client.get("/products", params=query)
    assert answer.status_code == 200, answer.text
    found = sorted(document["objName"] for document in answer.json())
    assert answer.headers["X-Total-Count"] == str(len(found))
    return found


# --- new: what a filter finds ---------------------------------------------------------


def test_a_text_field_must_match_exactly(grid):
    assert names(grid, "vendor=ACME") == ["A", "B"]
    assert names(grid, "vendor=acme") == []
    assert names(grid, "vendor=ACM") == []


def test_a_reference_is_found_by_the_id_it_points_to(grid):
    north = grid.node_id("north", "location")
    assert names(grid, f"containedIn={north}") == ["A", "C"]


def test_a_value_in_a_list_is_found_like_a_value_alone(grid):
    assert names(grid, f"hasPart={grid.node_id('c')}") == ["B"]


def test_text_in_the_address_finds_numbers_and_truth_values(api):
    """An address knows text only, a document has numbers and truth values as well."""
    for uid, value in {"text": "5", "number": 5, "list": [4, 5], "truth": True}.items():
        put_in(api, uid, BREAKER, objName=uid, serialNumber=value)
    context = api.context(BREAKER)

    assert names(api, "serialNumber=5", context=context) == ["list", "number", "text"]
    assert names(api, "serialNumber=true", context=context) == ["truth"]


# --- new: several filters and the other parameters ------------------------------------


def test_several_filters_must_all_match(grid):
    north = grid.node_id("north", "location")
    assert names(grid, f"containedIn={north}", "vendor=ACME") == ["A"]


def test_a_filter_goes_together_with_search_and_order(grid):
    north = grid.node_id("north", "location")
    assert names(grid, f"containedIn={north}", query="Neil", sort="objName", order="DESC") == ["C"]


def test_the_total_counts_all_pages_of_the_filtered_list(grid):
    answer = grid.client.get("/products", params={"filter": "vendor=ACME", "end": 1})
    assert len(answer.json()) == 1
    assert answer.headers["X-Total-Count"] == "2"


# --- new: values and names nobody can misuse ------------------------------------------


def test_the_value_is_data_and_never_part_of_the_query(grid):
    assert names(grid, "vendor=O'Neil = Söhne") == ["C"]
    assert names(grid, "vendor=' OR 1=1 --") == []
    assert names(grid, "vendor=%") == []


@pytest.mark.parametrize(
    "wrong",
    ["vendor", "=ACME", "a b=x", "x'y=1", "@id=x", "c_created=2020"],
    ids=["no value", "no field", "space", "quote", "JSON-LD keyword", "metadata"],
)
def test_what_is_no_filter_is_refused_instead_of_ignored(grid, wrong):
    answer = grid.client.get("/products", params={"filter": wrong})
    assert answer.status_code == 422
    assert "filter" in answer.json()["detail"]


# --- unchanged ------------------------------------------------------------------------


def test_a_list_without_a_filter_is_complete(grid):
    assert names(grid) == ["A", "B", "C"]
