"""
The enrichment sweep (#436), over ``httpx.MockTransport`` serving the
generation endpoint and a repository that records. Nothing here connects to
anything.

The sweep's decisions are asserted as the :class:`EnrichmentWrite` values it
hands the repository — literals, never built the way the sweep builds them. The
statements those become are compiled-SQL literals in ``test_db_repos.py``, and
the one transaction a pass runs in is tested there too, against a fake engine.

The record served as ``FOUND`` is the shape of the live record the build-time
check read on 2026-12-01 (#436's ticket), trimmed to the keys the sweep reads
plus two it must carry through untouched.
"""
import asyncio
import logging
import uuid

import httpx
import pytest

from src.db import sweep
from src.db.models import EnrichmentOutcome
from src.db.repos.statements import EnrichmentWrite

KEY = "sk-or-test-key"
OLD_FOUND = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
YOUNG_404 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002")
OLD_404 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000003")

CHAIN = [
    {"provider_name": "Parasail", "status": 429, "latency": 120},
    {"provider_name": "Wafer", "status": 200, "latency": 656},
]
RECORD = {
    "data": {
        "id": "gen-found",
        "latency": 656,
        "provider_name": "Wafer",
        "provider_responses": CHAIN,
        "total_cost": 1.0405e-05,
        "workspace_id": "<redacted>",
    }
}


class Endpoint:
    """
    The generation endpoint: a status and body per id, or an exception to raise.
    Records every request, so a test can say which ids were never asked.
    """

    def __init__(self, answers: dict):
        self.answers = answers
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers[request.url.params["id"]]
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body)
        return httpx.Response(status, content=body)

    @property
    def asked(self) -> list[str]:
        return [r.url.params["id"] for r in self.requests]


class RecordingLog:
    """
    The repository, as the sweep sees it: a working set served pass by pass,
    and every pass's writes recorded. ``lands`` false makes every pass roll
    back, as :meth:`enrich_attempts` reports a failed transaction: 0.
    """

    def __init__(self, *passes: list, lands: bool = True):
        self.passes = list(passes)
        self.lands = lands
        self.written: list[list[EnrichmentWrite]] = []
        self.asked: list[tuple[str, int]] = []

    def pending_enrichment(self, llm_server, *, limit):
        self.asked.append((llm_server, limit))
        return self.passes.pop(0) if self.passes else []

    def enrich_attempts(self, writes):
        self.written.append(list(writes))
        return len(writes) if self.lands else 0


class AsyncRecordingLog(RecordingLog):
    async def pending_enrichment(self, llm_server, *, limit):
        return RecordingLog.pending_enrichment(self, llm_server, limit=limit)

    async def enrich_attempts(self, writes):
        return RecordingLog.enrich_attempts(self, writes)


def run_sweep(flavour: str, log_rows, endpoint: Endpoint, *, passes=1, lands=True):
    """One sweep through the flavour under test, over the endpoint given."""
    transport = httpx.MockTransport(endpoint)
    if flavour == "sync":
        log = RecordingLog(*log_rows, lands=lands)
        with httpx.Client(transport=transport) as client:
            report = sweep.sweep_sync(log, passes=passes, client=client, api_key=KEY)
        return log, report

    log = AsyncRecordingLog(*log_rows, lands=lands)

    async def go():
        async with httpx.AsyncClient(transport=transport) as client:
            return await sweep.sweep_async(log, passes=passes, client=client, api_key=KEY)

    return log, asyncio.run(go())


@pytest.fixture(params=["sync", "async"])
def flavour(request):
    """
    Both, every time. The loops are written out twice, for the repositories'
    reason, and the judge path is the async one.
    """
    return request.param


# --------------------------------------------------------------------------
# The fetch
# --------------------------------------------------------------------------


def test_the_fetch_asks_the_generation_endpoint_by_query_id_with_the_key(flavour):
    """
    ``GET /api/v1/generation?id=…`` — the query form. The path form,
    ``/generation/{id}``, answered 404 for an id the query form found, live,
    2026-12-01 (#436's build-time check).
    """
    endpoint = Endpoint({"gen-found": (200, RECORD)})

    run_sweep(flavour, [[(OLD_FOUND, "gen-found", False)]], endpoint)

    (request,) = endpoint.requests
    assert request.method == "GET"
    assert str(request.url) == "https://openrouter.ai/api/v1/generation?id=gen-found"
    assert request.headers["authorization"] == "Bearer sk-or-test-key"


def test_the_working_set_is_asked_for_openrouter_rows_a_pass_at_a_time(flavour):
    log, _ = run_sweep(flavour, [], Endpoint({}))

    assert log.asked == [("openrouter", 100)]


def test_the_server_name_is_the_one_the_socket_captures_as():
    """The working set filters on ``llm_server``, which the socket wrote."""
    from src.db.capture import socket_patch

    assert sweep.LLM_SERVER == "openrouter"
    assert socket_patch.CAPTURE[("openrouter.ai", "/api/v1/chat/completions")] == "openrouter"


# --------------------------------------------------------------------------
# What each answer is written as
# --------------------------------------------------------------------------


def test_a_found_record_is_stamped_found_with_its_chain_latency_and_whole_body(flavour):
    """
    ``routing_chain`` is ``provider_responses[]`` verbatim, ``latency`` the
    record's, and ``generation_record`` the whole body. The successful entry's
    ``provider_name`` stays inside the chain: archived, and never a write of
    its own (#436). Found at any age — this row is young.
    """
    endpoint = Endpoint({"gen-found": (200, RECORD)})

    log, report = run_sweep(flavour, [[(OLD_FOUND, "gen-found", False)]], endpoint)

    assert log.written == [[
        EnrichmentWrite(
            OLD_FOUND,
            EnrichmentOutcome.FOUND,
            routing_chain=[
                {"provider_name": "Parasail", "status": 429, "latency": 120},
                {"provider_name": "Wafer", "status": 200, "latency": 656},
            ],
            latency=656,
            generation_record={
                "data": {
                    "id": "gen-found",
                    "latency": 656,
                    "provider_name": "Wafer",
                    "provider_responses": [
                        {"provider_name": "Parasail", "status": 429, "latency": 120},
                        {"provider_name": "Wafer", "status": 200, "latency": 656},
                    ],
                    "total_cost": 1.0405e-05,
                    "workspace_id": "<redacted>",
                }
            },
        )
    ]]
    assert (report.found, report.written) == (1, 1)


def test_a_young_404_writes_no_stamp_only_the_look(flavour):
    """
    The record is not readable immediately — five observations, 6.84 s to
    13.84 s — so a 404 inside the give-up bound is a deferral, never a stamp
    (#23).
    """
    endpoint = Endpoint({"gen-young": (404, {"error": {"code": 404}})})

    log, report = run_sweep(flavour, [[(YOUNG_404, "gen-young", False)]], endpoint)

    assert log.written == [[EnrichmentWrite(YOUNG_404, None)]]
    assert report.deferred == 1


def test_an_old_404_is_stamped_absent(flavour):
    endpoint = Endpoint({"gen-old": (404, {"error": {"code": 404}})})

    log, report = run_sweep(flavour, [[(OLD_404, "gen-old", True)]], endpoint)

    assert log.written == [[EnrichmentWrite(OLD_404, EnrichmentOutcome.ABSENT)]]
    assert report.absent == 1


@pytest.mark.parametrize(
    "past_bound, expected",
    [(True, EnrichmentOutcome.UNREACHABLE), (False, None)],
    ids=["old-stamped-unreachable", "young-deferred"],
)
def test_an_unreachable_endpoint_stamps_only_where_a_terminal_stamp_is_due(
    flavour, past_bound, expected
):
    """
    #23: a pass that cannot reach the endpoint writes ``UNREACHABLE`` only past
    the bound, and otherwise stamps nothing. **It ends the pass**: every later
    fetch would wait out the same timeout at an entry point's exit, and a row
    that was not fetched is written nothing — never ``ABSENT``, which would
    assert the endpoint answered.
    """
    endpoint = Endpoint({
        "gen-1": httpx.ConnectError("connection refused"),
        "gen-2": (200, RECORD),
    })
    rows = [(OLD_404, "gen-1", past_bound), (OLD_FOUND, "gen-2", True)]

    log, report = run_sweep(flavour, [rows], endpoint, passes=3)

    assert endpoint.asked == ["gen-1"]
    assert log.written == [[EnrichmentWrite(OLD_404, expected)]]
    assert report.stopped == "the generation endpoint was not reached (ConnectError)"


@pytest.mark.parametrize(
    "error",
    [httpx.ReadTimeout("timed out"), httpx.DecodingError("bad gzip"),
     httpx.TooManyRedirects("loop")],
    ids=["timeout", "decoding", "redirects"],
)
def test_any_request_failure_is_unreachable_and_never_escapes_the_pass(flavour, error):
    """
    Every ``httpx.RequestError``, not only ``TransportError``: a decoding
    failure or a redirect loop is still no answer to read. Before review round 1
    those two escaped the pass, its writes were lost, and the seam logged the
    raise as *finishing the run* failing.
    """
    endpoint = Endpoint({"gen-1": error})

    log, report = run_sweep(flavour, [[(OLD_404, "gen-1", True)]], endpoint)

    assert log.written == [[EnrichmentWrite(OLD_404, EnrichmentOutcome.UNREACHABLE)]]
    assert report.stopped == f"the generation endpoint was not reached ({type(error).__name__})"


def test_a_5xx_is_unreachable_for_its_row_and_the_pass_goes_on(flavour):
    """A server error is the endpoint failing one id; the next may answer."""
    endpoint = Endpoint({"gen-1": (502, b"bad gateway"), "gen-2": (200, RECORD)})
    rows = [(OLD_404, "gen-1", True), (YOUNG_404, "gen-2", False)]

    log, report = run_sweep(flavour, [rows], endpoint)

    assert endpoint.asked == ["gen-1", "gen-2"]
    assert [(w.attempt_id, w.outcome) for w in log.written[0]] == [
        (OLD_404, EnrichmentOutcome.UNREACHABLE),
        (YOUNG_404, EnrichmentOutcome.FOUND),
    ]
    assert report.unreachable == 1
    assert report.stopped is None


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_refusal_is_a_look_and_ends_the_pass_never_a_terminal_stamp(flavour, status):
    """
    A wrong key or a rate limit says nothing about the generation, so no
    outcome may be stamped from it — not even past the bound, where
    ``UNREACHABLE`` would make a key we can fix into a permanent verdict. Every
    later fetch would be refused the same way, so the pass ends.
    """
    endpoint = Endpoint({"gen-1": (status, {"error": {}}), "gen-2": (200, RECORD)})
    rows = [(OLD_404, "gen-1", True), (OLD_FOUND, "gen-2", True)]

    log, report = run_sweep(flavour, [rows], endpoint)

    assert endpoint.asked == ["gen-1"]
    assert log.written == [[EnrichmentWrite(OLD_404, None)]]
    assert report.stopped == f"the generation endpoint refused the sweep ({status})"


@pytest.mark.parametrize(
    "body",
    [b"<html>not json</html>", {"error": "no data key"}, {"data": "not an object"}, [1, 2]],
    ids=["not-json", "no-data", "data-not-object", "a-list"],
)
def test_an_unreadable_200_is_a_look_and_not_a_finding(flavour, body, caplog):
    """
    ``FOUND`` means a record in hand. A 200 the sweep cannot read as one is
    deferred and said, and the pass goes on: the working set is oldest first,
    so ending the pass on one row would end every pass on it.
    """
    endpoint = Endpoint({"gen-1": (200, body), "gen-2": (404, {})})
    rows = [(OLD_404, "gen-1", True), (YOUNG_404, "gen-2", False)]

    with caplog.at_level(logging.WARNING):
        log, _ = run_sweep(flavour, [rows], endpoint)

    assert log.written == [[EnrichmentWrite(OLD_404, None), EnrichmentWrite(YOUNG_404, None)]]
    assert "not a generation record" in caplog.text


@pytest.mark.parametrize(
    "data, chain, latency",
    [
        ({"latency": "656", "provider_responses": "Wafer"}, None, None),
        ({"latency": True, "provider_responses": None}, None, None),
        ({"latency": 656.5}, None, 656.5),
    ],
    ids=["strings", "a-bool-and-a-null", "no-chain"],
)
def test_a_promoted_column_takes_only_a_value_of_its_type_the_record_keeps_all(
    flavour, data, chain, latency
):
    """
    A string bound to the ``latency`` column would fail the whole pass's
    transaction, and fail it again on every later pass, since the row stays
    oldest. So a promoted column is written only when it has the column's
    type; the whole record is archived either way, and the record wins any
    dispute with a promoted column (#18).
    """
    endpoint = Endpoint({"gen-1": (200, {"data": data})})

    log, _ = run_sweep(flavour, [[(OLD_FOUND, "gen-1", False)]], endpoint)

    assert log.written == [[EnrichmentWrite(
        OLD_FOUND, EnrichmentOutcome.FOUND,
        routing_chain=chain, latency=latency, generation_record={"data": data},
    )]]


# --------------------------------------------------------------------------
# Passes
# --------------------------------------------------------------------------


def full_pass(prefix: str, n: int = 100) -> list:
    return [(uuid.uuid4(), f"{prefix}-{i}", False) for i in range(n)]


def test_a_full_pass_is_followed_by_another_up_to_the_cap(flavour):
    first, second, third = full_pass("a"), full_pass("b"), full_pass("c")
    endpoint = Endpoint({gid: (404, {}) for _, gid, _ in first + second + third})

    log, report = run_sweep(flavour, [first, second, third], endpoint, passes=2)

    assert len(log.written) == 2
    assert report.fetched == 200


def test_an_empty_working_set_is_no_pass_at_all(flavour):
    """Nothing to fetch is not a pass: no write is attempted and none counted."""
    log, report = run_sweep(flavour, [], Endpoint({}), passes=3)

    assert log.written == []
    assert report.passes == 0
    assert report.line() == (
        "Enrichment sweep: 0 fetched in 0 passes — 0 found, 0 absent, "
        "0 unreachable, 0 deferred; 0 writes committed."
    )


def test_a_short_pass_is_the_last(flavour):
    """Fewer rows than the limit means the working set is exhausted."""
    rows = [(OLD_404, "gen-1", False)]
    endpoint = Endpoint({"gen-1": (404, {})})

    log, _ = run_sweep(flavour, [rows, full_pass("never")], endpoint, passes=5)

    assert len(log.written) == 1


def test_a_pass_that_rolled_back_ends_the_sweep(flavour, caplog):
    """
    Its rows are still pending and still oldest, so the next pass would fetch
    them again and fail the same way; the sweep stops and says so.
    """
    first = full_pass("a")
    endpoint = Endpoint({gid: (404, {}) for _, gid, _ in first})

    with caplog.at_level(logging.INFO):
        log, report = run_sweep(flavour, [first, full_pass("b")], endpoint, passes=5, lands=False)

    assert len(log.written) == 1
    assert report.written == 0
    assert report.stopped == "a pass's writes did not land and were rolled back"
    assert "rolled back" in caplog.text


def test_no_key_skips_the_sweep_and_says_so(flavour, caplog, monkeypatch):
    """No fetch can succeed without the key; the sweep reads no rows."""
    monkeypatch.setattr(sweep, "_api_key", lambda: "")
    log = RecordingLog([(OLD_404, "gen-1", True)])

    with caplog.at_level(logging.INFO):
        report = sweep.sweep_sync(log, passes=1, client=None)

    assert log.asked == []
    assert report.stopped == "no OPENROUTER_API_KEY"
    assert "Enrichment sweep skipped: no OPENROUTER_API_KEY" in caplog.text


def test_the_sweep_reports_one_line(flavour, caplog):
    endpoint = Endpoint({
        "gen-found": (200, RECORD), "gen-young": (404, {}), "gen-old": (404, {}),
    })
    rows = [
        (OLD_FOUND, "gen-found", True), (YOUNG_404, "gen-young", False),
        (OLD_404, "gen-old", True),
    ]

    with caplog.at_level(logging.INFO, logger="src.db.sweep"):
        run_sweep(flavour, [rows], endpoint)

    assert caplog.messages == [
        "Enrichment sweep: 3 fetched in 1 pass — 1 found, 1 absent, 0 unreachable, "
        "1 deferred; 3 writes committed."
    ]


# --------------------------------------------------------------------------
# Idempotence
# --------------------------------------------------------------------------


class Store:
    """
    The pending rows, kept the way the database keeps them for the sweep: a
    stamp takes a row out of the working set, and a look puts it behind the
    60 s floor, which this whole test runs inside. Applies what the statements
    say; that the statements say it is ``test_db_repos.py``'s.
    """

    def __init__(self, rows):
        self.rows = {
            attempt_id: {"generation_id": gid, "past_bound": old, "outcome": None,
                         "stamped": False, "looks": 0, "record": None}
            for attempt_id, gid, old in rows
        }

    def pending_enrichment(self, llm_server, *, limit):
        return [
            (attempt_id, row["generation_id"], row["past_bound"])
            for attempt_id, row in self.rows.items()
            if not row["stamped"] and row["looks"] == 0
        ][:limit]

    def enrich_attempts(self, writes):
        for write in writes:
            row = self.rows[write.attempt_id]
            if row["stamped"]:
                continue
            row["looks"] += 1
            if write.outcome is not None:
                row.update(stamped=True, outcome=write.outcome, record=write.generation_record)
        return len(writes)


def test_a_second_sweep_over_the_same_fixtures_changes_nothing():
    """
    The acceptance criterion as stated: run twice, and the second run fetches
    nothing and writes nothing. Stamped rows have left the working set and the
    deferred one is behind the floor.
    """
    rows = [(OLD_FOUND, "gen-found", False), (YOUNG_404, "gen-young", False),
            (OLD_404, "gen-old", True)]
    endpoint = Endpoint({
        "gen-found": (200, RECORD), "gen-young": (404, {}), "gen-old": (404, {}),
    })
    store = Store(rows)

    with httpx.Client(transport=httpx.MockTransport(endpoint)) as client:
        sweep.sweep_sync(store, passes=5, client=client, api_key=KEY)
        after_first = {k: dict(v) for k, v in store.rows.items()}
        second = sweep.sweep_sync(store, passes=5, client=client, api_key=KEY)

    assert len(endpoint.requests) == 3
    assert store.rows == after_first
    assert (second.fetched, second.written) == (0, 0)
    assert {k: (v["outcome"], v["looks"]) for k, v in store.rows.items()} == {
        OLD_FOUND: (EnrichmentOutcome.FOUND, 1),
        YOUNG_404: (None, 1),
        OLD_404: (EnrichmentOutcome.ABSENT, 1),
    }


# --------------------------------------------------------------------------
# The standalone command
# --------------------------------------------------------------------------


@pytest.fixture
def command(monkeypatch):
    from src.scripts import enrichment_sweep

    calls = []
    state = {"stopped": None}

    def sweep_sync(log, *, passes):
        calls.append((type(log).__name__, passes))
        return sweep.SweepReport(stopped=state["stopped"])

    monkeypatch.setattr(sweep, "sweep_sync", sweep_sync)
    return enrichment_sweep, calls, state


def test_the_command_sweeps_twenty_passes_through_the_sync_repository(command):
    module, calls, _ = command

    assert module.main([]) == 0
    assert calls == [("SyncCallLog", 20)]


def test_the_command_takes_a_pass_count(command):
    module, calls, _ = command

    module.main(["--passes", "3"])

    assert calls == [("SyncCallLog", 3)]


def test_a_sweep_that_stopped_early_exits_1(command):
    module, _, state = command
    state["stopped"] = "the generation endpoint refused the sweep (401)"

    assert module.main([]) == 1


def test_a_command_with_no_log_connected_sweeps_nothing_and_exits_1(command, caplog):
    module, calls, _ = command

    with caplog.at_level(logging.INFO):
        assert module.main([], connected=False) == 1

    assert calls == []
    assert "the call log is not connected" in caplog.text


@pytest.mark.parametrize("passes", ["0", "-1"])
def test_a_pass_count_below_one_is_refused(command, passes):
    module, calls, _ = command

    with pytest.raises(SystemExit):
        module.main(["--passes", passes])
    assert calls == []
