"""An audit can tell who asked for what: requests reported through OpenTelemetry.

Code under test: ``telemetry_config()``, ``record_caller()`` and ``record_address()``
in ``ifdd/be/core/telemetry.py``; ``valid_access_token()`` in
``ifdd/be/core/auth/oidc.py``.

Before
    FastAPI can report requests itself (``FASTAPI_OTEL_AUTO_CONFIGURE=true``). These
    records did not name the person or the client. A client could keep its requests out
    of them with one header (``traceparent`` ending in ``-00``). They held the search
    words of the URL, and the logs sent along held the text of exceptions, which for a
    database error includes values of the document.

After
    ``IFDD_BE_OTEL_ENABLED`` is the only switch, off by default. Switched on, every
    request is one record with person, client and address, and without contents.

How it is tested
    The application sends to a small collector in this process, over HTTP as in real
    operation. The tests read what arrives there, not what the code intends to send.
"""

import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi import APIRouter, Depends
from opentelemetry import propagate
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from test_auth import _client, bearer, token

READER = ["ifdd_public", "ifdd_nodes_ro"]
PERSON, CLIENT = "user-1", "ifdd-ui"
#: A valid header of the W3C standard; the last two digits say "do not record".
NOT_SAMPLED = {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-00"}


class Collector:
    """Receives OTLP over HTTP and keeps the records."""

    def __init__(self):
        self.received = received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((self.path, body))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def records(self):
        """The attributes of every span, in the order of the requests."""
        spans = []
        for path, body in self.received:
            if path == "/v1/traces":
                for resource in ExportTraceServiceRequest.FromString(body).resource_spans:
                    for scope in resource.scope_spans:
                        spans += scope.spans
        found = []
        for span in sorted(spans, key=lambda s: s.start_time_unix_nano):
            values = {a.key: a.value.string_value or a.value.int_value for a in span.attributes}
            found.append({"trace": span.trace_id.hex(), "name": span.name, **values})
        return found


@pytest.fixture
def collector(monkeypatch):
    server = Collector()
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", server.url)
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    propagator = propagate.get_global_textmap()
    yield server
    propagate.set_global_textmap(propagator)
    server.close()


def own_routes():
    """Endpoints an instance may add: one with the token check alone, one that fails."""
    from ifdd.be.core.auth import valid_access_token

    router = APIRouter()

    @router.get("/own/checked")
    async def checked(claims: dict = Depends(valid_access_token)):
        return {}

    @router.get("/own/broken")
    async def broken():
        raise RuntimeError("value of a document")

    return [router]


@pytest.fixture
def ask(monkeypatch, collector):
    """Send requests to a backend that reports them; returns answers and records."""

    def send(*requests, **settings):
        client = _client(monkeypatch, own_routes(), **{"IFDD_BE_OTEL_ENABLED": True, **settings})
        client._transport.raise_server_exceptions = False
        with client:   # the records are sent when the application stops, at the latest
            answers = [client.request(method, url, headers=h) for method, url, h in requests]
        return [a.status_code for a in answers], collector.records()

    return send


def signed_in(roles=READER, **claims):
    return bearer(token(roles, azp=CLIENT, **claims))


# --- off unless switched on -------------------------------------------------------------


def test_nothing_is_sent_by_default(ask, collector):
    """Not even if the environment has a collector and FastAPI's own switch."""
    from ifdd.be.core.config import CoreSettings

    assert CoreSettings.model_fields["IFDD_BE_OTEL_ENABLED"].default is False
    status, _ = ask(("GET", "/prot_version", signed_in()), IFDD_BE_OTEL_ENABLED=False)
    assert status == [200]
    assert collector.received == []


# --- person and client ------------------------------------------------------------------


def test_every_request_names_person_and_client(ask):
    """The second request is answered from the token cache and must name them as well."""
    status, records = ask(*[("GET", "/prot_version", signed_in())] * 3)
    assert status == [200] * 3
    assert [(r.get("user.id"), r.get("ifdd.client")) for r in records] == [(PERSON, CLIENT)] * 3


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_a_refused_write_names_the_person(ask, method):
    status, [record] = ask((method, "/products/p1", signed_in()))
    assert status == [403]
    assert record["user.id"] == PERSON
    assert record["http.request.method"] == method
    assert record["url.path"] == "/products/p1"
    assert record["http.response.status_code"] == 403


@pytest.mark.parametrize(
    "headers",
    [{}, bearer("nonsense"), bearer(token(READER, typ="ID")), bearer(token(READER, aud="other"))],
    ids=["no token", "no JWT", "ID token", "token for another service"],
)
def test_an_unknown_caller_is_recorded_with_the_address_only(ask, headers):
    """What a token claims counts only after the check: no name from a refused one."""
    status, [record] = ask(("GET", "/products", headers))
    assert status == [401]
    assert record["client.address"] == "testclient"
    assert "user.id" not in record and "ifdd.client" not in record


def test_endpoints_of_an_instance_name_the_person_too(ask):
    """They may use the token check directly, without the role checks of the core."""
    _, records = ask(*[("GET", "/own/checked", signed_in())] * 2)
    assert [r.get("user.id") for r in records] == [PERSON] * 2


# --- no way around it -------------------------------------------------------------------


def test_a_client_cannot_keep_a_request_out(ask):
    status, records = ask(("GET", "/prot_version", {**signed_in(), **NOT_SAMPLED}))
    assert status == [200]
    assert [r.get("user.id") for r in records] == [PERSON]


def test_a_client_cannot_choose_the_trace(ask):
    """Otherwise it could hide in foreign traces, or be left out by sampling behind."""
    asked = {**signed_in(), "traceparent": NOT_SAMPLED["traceparent"][:-2] + "01"}
    _, records = ask(("GET", "/prot_version", asked), ("GET", "/prot_version", asked))
    traces = {r["trace"] for r in records}
    assert len(traces) == 2
    assert "0af7651916cd43dd8448eb211c80319c" not in traces


@pytest.mark.parametrize("value", ["", "none"])
def test_the_standard_setting_for_ignoring_headers_works(ask, monkeypatch, value):
    """With FastAPI alone ``none`` answers every request with 500."""
    from opentelemetry.propagators.composite import CompositePropagator

    monkeypatch.setenv("OTEL_PROPAGATORS", value)
    propagate.set_global_textmap(CompositePropagator([]))   # what the variable sets at start
    status, records = ask(("GET", "/prot_version", {**signed_in(), **NOT_SAMPLED}))
    assert status == [200]
    assert [r.get("user.id") for r in records] == [PERSON]


def test_the_operator_may_continue_the_traces_of_a_proxy(ask, monkeypatch):
    """Still recorded if the header says "not sampled"."""
    monkeypatch.setenv("OTEL_PROPAGATORS", "tracecontext")
    status, [record] = ask(("GET", "/prot_version", {**signed_in(), **NOT_SAMPLED}))
    assert status == [200]
    assert record["trace"] == "0af7651916cd43dd8448eb211c80319c"
    assert record["user.id"] == PERSON


@pytest.mark.parametrize("path", ["/version", "/no/such/path", "/openapi.json"])
def test_requests_without_a_token_check_are_recorded(ask, path):
    _, records = ask(("GET", path, {}))
    assert [r["url.path"] for r in records] == [path]


# --- no contents ------------------------------------------------------------------------


def test_search_words_are_not_sent(ask, collector):
    _, [record] = ask(("GET", "/products?query=confidential+words", signed_in()))
    assert record["url.query"] == "REDACTED"
    assert not any(b"confidential" in body for _, body in collector.received)


def test_the_token_is_not_sent(ask, collector):
    headers = signed_in()
    ask(("GET", "/prot_version", headers))
    secret = headers["Authorization"].removeprefix("Bearer ").encode()
    assert collector.received
    assert not any(secret in body for _, body in collector.received)


def test_an_error_is_recorded_without_its_text(ask, collector):
    status, [record] = ask(("GET", "/own/broken", {}))
    assert status == [500]
    assert record["error.type"] == "RuntimeError"
    assert not any(b"value of a document" in body for _, body in collector.received)


@pytest.mark.parametrize("signal", ["logs", "metrics", "operation_spans"])
def test_the_other_reports_of_fastapi_stay_off(collector, signal):
    """The logs would carry the text and the stack of every unexpected error."""
    from ifdd.be.core.telemetry import telemetry_config

    assert telemetry_config(True)[signal] is False


def test_one_record_per_request_and_nothing_else(ask, collector):
    _, records = ask(("GET", "/prot_version", signed_in()))
    assert [r["name"] for r in records] == ["GET /prot_version"]
    assert {path for path, _ in collector.received} == {"/v1/traces"}


# --- the collector is not needed for an answer ------------------------------------------


def test_requests_are_answered_while_the_collector_is_away(monkeypatch, collector):
    collector.close()
    with _client(monkeypatch, IFDD_BE_OTEL_ENABLED=True) as client:
        start = time.monotonic()
        answers = [client.get("/prot_version", headers=signed_in()) for _ in range(50)]
        needed = time.monotonic() - start
    assert {a.status_code for a in answers} == {200}
    assert needed < 5


def test_a_missing_address_of_the_collector_is_reported(monkeypatch, collector, caplog):
    from ifdd.be.core import telemetry

    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    monkeypatch.setattr(telemetry.logger, "propagate", True)
    with caplog.at_level(logging.WARNING):
        _client(monkeypatch, IFDD_BE_OTEL_ENABLED=True)
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in caplog.text
