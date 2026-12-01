"""
The enrichment sweep: phase 2 of every OpenRouter attempt row (#436).

The socket writes an attempt row while the request is in flight, with
everything the wire carried. What it cannot carry — the routing chain, the
endpoint's latency, the whole generation record — is at
``GET /api/v1/generation?id=…``, and **not immediately**: five observations
put the first 200 between 6.84 s and 13.84 s after the response (design §*The
generation record is not readable immediately*). So the sweep
completes rows afterwards, and **never finds new ones**: it reads the working
set the socket left (:func:`~src.db.repos.statements.pending_enrichment`) and
asks for each id. A generation whose id was not captured at call time is
unreachable by any API.

**Run at every entry point's exit**, by the seam (:mod:`src.call_log_run`),
**and as a standalone command** (``python -m src.scripts.enrichment_sweep``),
which mops up rows that were inside the lag when their process exited
(decision 18). The working set is **global**, not per run (#23), so any exit
sweeps any process's pending rows.

What each answer is written as (#23), per row, as an
:class:`~src.db.repos.statements.EnrichmentWrite`:

| answer | inside the give-up bound | past it | the pass |
|---|---|---|---|
| 200, a record | ``FOUND`` | ``FOUND`` | goes on |
| 404 | deferred | ``ABSENT`` | goes on |
| 5xx | deferred | ``UNREACHABLE`` | goes on |
| no answer: any ``httpx.RequestError`` — a transport failure, a timeout, a decoding failure, a redirect loop | deferred | ``UNREACHABLE`` | **ends** |
| refused: any other status — 401, 403, 429 | deferred | deferred | **ends** |
| 200 that is not a record | deferred | deferred | goes on |

A **deferral** writes no stamp: it counts the look and sets the time the 60 s
floor reads, and the row stays pending (``defer_enrichment``). The give-up
bound is the attempt's **age** and is **unmeasured**
(``statements.GIVE_UP_AGE`` says why); the database judges it, as
``past_bound`` beside each row, so this module reads no clock.

**Why the rows the table does not take from #23 are what they are.** A
*refusal* says nothing about the generation — a wrong key, a rate limit — so no
terminal outcome may be stamped from it, even past the bound, where
``UNREACHABLE`` would make a fixable key into a permanent verdict; and every
later fetch in the pass would be refused the same way, so the pass ends. *No
answer* ends the pass for a different reason: every later fetch would wait out
the same timeout, at an entry point's exit. A row the pass did not fetch is
written nothing — never ``ABSENT``, which would assert the endpoint answered.
A *200 that is not a record* goes on, because the working set is oldest first:
ending the pass on one row would end every pass on it. **The trade, taken
knowingly:** such a row never reaches a terminal state — no outcome describes
an endpoint that answered with something other than a record — so it is
fetched again once a minute for as long as anything sweeps, which is the
re-fetch trap 4 exists to prevent, bounded here by the floor and by being one
row. Each fetch logs a warning, so the row cannot go unnoticed; none has been
seen. Its promoted columns
follow the same logic one level down: ``latency`` is written only when it is a
number and ``routing_chain`` only when it is a list, because a string bound to
a ``Float`` fails the pass's transaction and then every later pass's, while the
whole record is archived either way and wins any dispute with a promoted
column (#18).

**One transaction per pass, all or nothing** (``enrich_attempts``). A pass
whose writes rolled back ends the sweep: its rows are still pending and still
oldest, so the next pass would fetch them again and fail the same way.
Interrupted — a Ctrl-C at exit — the open transaction is never committed, and
the sweep degrades to *run it again*, never to a biased sample: the sweep is
exhaustive, and a row it did not finish is one it did not touch.

**The phase-2 provider reading** — the successful entry's ``provider_name``
inside the chain — is archived in ``routing_chain`` and ``generation_record``
and nowhere else: never used as a cross-check, never written over
``served_provider_alt`` (#436). The statement builder's SET list is the test.

**What the record holds, checked live on 2026-12-01** (#436's build-time
check, recorded on the ticket): no prompt or completion text — the prompt is
deliberately not stored (design §*What is deliberately not stored*), and the
archive keeps that true at n=1, short prompt; and **no** ``user_id``. The
record carries ``workspace_id``, which identifies the account: harmless in the
database, a leak if a record is pasted into a public document.

**The sync and async loops are written out twice**, for the repositories'
reason (:mod:`src.db.repos.call_log`): they differ only by ``await``, and a
shared body would hide which path a reader is on. Everything that decides is
shared — :func:`_read`, :func:`_decide`, :func:`_after_pass` — so what is
duplicated is the iteration and nothing else.

**What it costs is unmeasured.** Fetches are sequential, one round trip each,
``PASS_LIMIT`` to a pass; the exit sweep runs ``EXIT_PASSES`` passes, so it
adds up to that many round trips to an entry point's exit. The fetches go
through ``httpx``, so the socket patch sees them and passes them through: an
exit report's *passed through* counts them, and ``llm_run.seam_unmatched``,
stamped before the sweep, does not.

Import cost: ``httpx`` and the statements' module (SQLAlchemy). The seam
imports this inside its exit hook only.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from src.db.models import EnrichmentOutcome
from src.db.repos.statements import EnrichmentWrite

logger = logging.getLogger(__name__)

GENERATION_URL = "https://openrouter.ai/api/v1/generation"
# The `llm_server` the socket captures OpenRouter completions as
# (`socket_patch.CAPTURE`); the working set filters on it.
LLM_SERVER = "openrouter"
# Rows per pass, and so per transaction. A bound on work, a property of the
# operator: it says nothing about any row.
PASS_LIMIT = 100
# Passes at an entry point's exit. One: an exit is not where a backlog is
# cleared, and the standalone command is.
EXIT_PASSES = 1
# Per fetch, in seconds. Unmeasured: no round trip to this endpoint has been
# timed, and the value only bounds how long one stalled fetch holds an exit.
FETCH_TIMEOUT = 10.0


@dataclass
class SweepReport:
    """What one sweep did, for its log line and for a caller that asks."""

    passes: int = 0
    fetched: int = 0
    found: int = 0
    absent: int = 0
    unreachable: int = 0
    deferred: int = 0
    written: int = 0
    stopped: str | None = None

    def line(self) -> str:
        plural = "" if self.passes == 1 else "es"
        line = (
            f"Enrichment sweep: {self.fetched} fetched in {self.passes} pass{plural} — "
            f"{self.found} found, {self.absent} absent, {self.unreachable} unreachable, "
            f"{self.deferred} deferred; {self.written} writes committed."
        )
        if self.stopped is not None:
            line += f" Stopped: {self.stopped}."
        return line


@dataclass(frozen=True)
class _Answer:
    """One fetch, read: the kind of answer, and the record when there is one."""

    kind: str  # "record" | "absent" | "server_error" | "no_answer" | "refused" | "unreadable"
    record: dict | None = None
    detail: str = ""


class _SyncLog(Protocol):
    def pending_enrichment(self, llm_server: str, *, limit: int) -> list: ...
    def enrich_attempts(self, writes: list[EnrichmentWrite]) -> int: ...


def _read(response: httpx.Response | None, error: Exception | None) -> _Answer:
    """What the endpoint said, or that it said nothing."""
    if error is not None:
        return _Answer("no_answer", detail=type(error).__name__)
    assert response is not None
    status = response.status_code
    if status == 404:
        return _Answer("absent")
    if status >= 500:
        return _Answer("server_error", detail=str(status))
    if status != 200:
        return _Answer("refused", detail=str(status))
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
        return _Answer("unreadable")
    return _Answer("record", record=body)


def _number(value: Any) -> int | float | None:
    """A value for a ``Float`` column, or ``None``. ``bool`` is an ``int`` to Python."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _decide(
    attempt_id: Any, generation_id: str, past_bound: bool, answer: _Answer, report: SweepReport
) -> tuple[EnrichmentWrite, str | None]:
    """
    The write for one row, and why the pass must end, or ``None``. The module
    docstring's table, as code; counts into ``report``.
    """
    if answer.kind == "record":
        data = answer.record["data"]
        chain = data.get("provider_responses")
        report.found += 1
        return EnrichmentWrite(
            attempt_id,
            EnrichmentOutcome.FOUND,
            routing_chain=chain if isinstance(chain, list) else None,
            latency=_number(data.get("latency")),
            generation_record=answer.record,
        ), None

    stop = None
    terminal = None
    if answer.kind == "absent":
        terminal = EnrichmentOutcome.ABSENT
    elif answer.kind in ("server_error", "no_answer"):
        terminal = EnrichmentOutcome.UNREACHABLE
        if answer.kind == "no_answer":
            stop = f"the generation endpoint was not reached ({answer.detail})"
    elif answer.kind == "refused":
        stop = f"the generation endpoint refused the sweep ({answer.detail})"
    else:
        logger.warning(
            "Enrichment sweep: the 200 for %s is not a generation record; "
            "the row stays pending.", generation_id,
        )

    if terminal is not None and past_bound:
        if terminal is EnrichmentOutcome.ABSENT:
            report.absent += 1
        else:
            report.unreachable += 1
        return EnrichmentWrite(attempt_id, terminal), stop
    report.deferred += 1
    return EnrichmentWrite(attempt_id, None), stop


def _api_key() -> str:
    from src.config import get_settings

    return get_settings().OPENROUTER_API_KEY.get_secret_value()


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _finish(report: SweepReport) -> SweepReport:
    logger.info(report.line())
    return report


def _after_pass(rows: list, writes: list, landed: int, report: SweepReport, stop: str | None) -> bool:
    """Count the pass and say whether another may follow."""
    report.passes += 1
    report.written += landed
    if writes and landed == 0:
        report.stopped = "a pass's writes did not land and were rolled back"
        return False
    if stop is not None:
        report.stopped = stop
        return False
    return len(rows) >= PASS_LIMIT


def _resolve_key(api_key: str | None) -> str | None:
    """The key to use, or ``None`` when there is none — then the sweep is skipped."""
    key = _api_key() if api_key is None else api_key
    return key or None


def sweep_sync(
    log: _SyncLog,
    *,
    passes: int,
    client: httpx.Client | None = None,
    api_key: str | None = None,
) -> SweepReport:
    """
    Up to ``passes`` passes through ``log``'s working set, on a sync client.
    ``client`` and ``api_key`` default to a fresh client and the configured
    key; tests pass both. Raises nothing the repository or ``httpx`` does not.
    """
    report = SweepReport()
    key = _resolve_key(api_key)
    if key is None:
        report.stopped = "no OPENROUTER_API_KEY"
        logger.info("Enrichment sweep skipped: no OPENROUTER_API_KEY.")
        return report
    owned = client is None
    client = client or httpx.Client(timeout=FETCH_TIMEOUT)
    try:
        for _ in range(passes):
            rows = log.pending_enrichment(LLM_SERVER, limit=PASS_LIMIT)
            if not rows:
                break
            writes, stop = [], None
            for attempt_id, generation_id, past_bound in rows:
                response = error = None
                try:
                    response = client.get(
                        GENERATION_URL, params={"id": generation_id}, headers=_headers(key)
                    )
                except httpx.RequestError as exc:
                    error = exc
                report.fetched += 1
                write, stop = _decide(
                    attempt_id, generation_id, past_bound, _read(response, error), report
                )
                writes.append(write)
                if stop is not None:
                    break
            landed = log.enrich_attempts(writes)
            if not _after_pass(rows, writes, landed, report, stop):
                break
    finally:
        if owned:
            client.close()
    return _finish(report)


async def sweep_async(
    log: Any,
    *,
    passes: int,
    client: httpx.AsyncClient | None = None,
    api_key: str | None = None,
) -> SweepReport:
    """:func:`sweep_sync`, on an async client and an async repository."""
    report = SweepReport()
    key = _resolve_key(api_key)
    if key is None:
        report.stopped = "no OPENROUTER_API_KEY"
        logger.info("Enrichment sweep skipped: no OPENROUTER_API_KEY.")
        return report
    owned = client is None
    client = client or httpx.AsyncClient(timeout=FETCH_TIMEOUT)
    try:
        for _ in range(passes):
            rows = await log.pending_enrichment(LLM_SERVER, limit=PASS_LIMIT)
            if not rows:
                break
            writes, stop = [], None
            for attempt_id, generation_id, past_bound in rows:
                response = error = None
                try:
                    response = await client.get(
                        GENERATION_URL, params={"id": generation_id}, headers=_headers(key)
                    )
                except httpx.RequestError as exc:
                    error = exc
                report.fetched += 1
                write, stop = _decide(
                    attempt_id, generation_id, past_bound, _read(response, error), report
                )
                writes.append(write)
                if stop is not None:
                    break
            landed = await log.enrich_attempts(writes)
            if not _after_pass(rows, writes, landed, report, stop):
                break
    finally:
        if owned:
            await client.aclose()
    return _finish(report)
