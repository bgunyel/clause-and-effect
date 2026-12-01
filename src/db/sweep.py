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
| refused: 401, 402, 429 | deferred | deferred | **ends** |
| failed: any other status — a 5xx, a 400, a 403 —, a 200 that is not a record, or no answer (any ``httpx.RequestError``) | deferred | ``UNREACHABLE`` if the endpoint answered a fetch after it, else deferred | goes on; **ends** when the endpoint fails the control too |

A **deferral** writes no stamp: it counts the look and sets the time the 60 s
floor reads, and the row stays pending (``defer_enrichment``). The give-up
bound is the attempt's **age** and is **unmeasured**
(``statements.GIVE_UP_AGE`` says why); the database judges it, as
``past_bound`` beside each row, so this module reads no clock. A row the pass
did not fetch is written nothing — never ``ABSENT``, which would assert the
endpoint answered.

**A refusal is about the key, never the row.** 401, 402 and 429 say so by
definition — no key, no credit, too fast — so no outcome may be stamped from
one, even past the bound, where ``UNREACHABLE`` would make a fixable key into a
permanent verdict; and every later fetch would be refused alike, so the pass
ends. Only these three: until #436's review round 2 (F2) *every* status but
200, 404 and 5xx ended the pass, so a 400 or a 403 that was about one
generation — a key since rotated is one plausible source — ended every pass on
the row that drew it.

**A failure may be the row's or the endpoint's, and one fetch cannot tell
which** (review round 2, F1). So a fetch after it is the control. If the
endpoint answers the next row — a record or a 404 — the failure was the row's,
and a row past the bound is stamped ``UNREACHABLE``. If the next row fails too,
the pass asks again for **the id it last saw answered**: answered, both
failures were their rows' own, are judged so, and the pass goes on; failed, it
is the endpoint's, both rows are deferred, and the pass ends, since every later
fetch would most likely fail alike and an exit should not wait out a timeout
per row. Until review round 3 (F8) the second failure ended the pass without
that control, so two rows that failed for good side by side — and a block of
them, rows written under a since-rotated key — were deferred together, kept
the same look and stayed side by side, and were never stamped: pending for
ever, two of them fetched each sweep. With no answered id yet in the pass, two
failures still end it unjudged; the order then puts them behind every
never-looked row, so a later pass has an answered id to ask. A failure with no
row after it gets one control fetch too, but only when a stamp hangs on it:
past the bound, with an answered id to ask. Before round 2 a 5xx past the bound was stamped on
sight and the pass went on, so an outage stamped every past-bound row of the
pass ``UNREACHABLE`` — a backlog of transients written as permanent verdicts,
which the standalone mop-up, run *because* of an outage, would have done a
hundred rows at a time; and *no answer* ended the pass but stamped its one row,
so every exit during an outage stamped one more.

**What the control costs, and what it does not see — the trade, taken
knowingly.** A failure costs one fetch more than it did: two timeouts, not one,
at an exit during an outage that times out from its first fetch, and three
when the pass had answered rows before the outage began. A failure with
nothing answered in its pass — the only rows, or every other row also failing
— is never stamped in that pass, and is fetched again at each sweep, behind
every other row (the working set's order); it reaches a verdict in the first
pass that also holds a row the endpoint answers. And a
**transient** failure of one row while the endpoint answers the next — a 502
on one fetch, a dropped connection — reads as the row's, and past the bound it
is stamped ``UNREACHABLE`` from that one observation. The control separates
the row from the endpoint, not a blip from a lasting fault; that would take
looking at the row again later, which is a try count, and #23 rejected a try
count for the give-up bound. It is bounded to rows already past the 24 h bound
and failing at the very fetch that looks at them. The *200 that is not a
record* used to be its own row of the table, deferred for ever: now it is a
failure like the rest, and reaches ``UNREACHABLE`` when the control says it is
the row's.

**A row's own condition holds up the rows behind it for one sweep at most.**
The working set is ordered least recently looked at first, so every row a pass
writes goes behind every row looked at before it; until round 2 it was oldest
first, and a row with a lasting condition of its own came first in every pass
and could end every pass. Now such a row is fetched after the rest, and judged
there by the control. And a row whose write the database refuses is set aside as a deferral, not allowed to roll back the
pass (``enrich_attempts``). A promoted column is still written only when it
has the column's type — ``latency`` when it is a number, ``routing_chain`` when
it is a list — because a string bound to a ``Float`` would have its row's write
set aside and lose the finding, while the whole record is archived either way
and wins any dispute with a promoted column (#18).

**One transaction per pass, all or nothing** (``enrich_attempts``). A pass
whose writes did not land ends the sweep: with every refusal of one row's
write set aside, what is left is the database itself, and the next pass would
fail alike. Interrupted — a Ctrl-C at exit — the open transaction is never
committed, and the sweep degrades to *run it again*, never to a biased sample:
the sweep is exhaustive, and a row it did not finish is one it did not touch.
The report's counts are of what was committed, so a pass that rolled back
counts no outcome.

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
shared — :func:`_read`, :class:`_Pass`, :func:`_after_pass` — so what is
duplicated is the iteration and the fetch, and nothing else.

**What it costs is unmeasured.** Fetches are sequential, one round trip each,
``PASS_LIMIT`` to a pass and a control fetch at most; the exit sweep runs
``EXIT_PASSES`` passes, so it adds up to that many round trips to an entry
point's exit. The fetches go through ``httpx``, so the socket patch sees them
and passes them through: an exit report's *passed through* counts them, and
``llm_run.seam_unmatched``, stamped before the sweep, does not. ``fetched``
counts every request, the control included.

Import cost: ``httpx`` and the statements' module (SQLAlchemy). The seam
imports this inside its exit hook only.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from src.db.models import EnrichmentOutcome
from src.db.repos.statements import EnrichmentLanded, EnrichmentWrite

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
# The statuses that are about the requester by definition — no key, no
# credit, too fast — and never about the generation asked for. Every other
# status but 200 and 404 is a failure the next fetch judges (module docstring).
REFUSED = frozenset({401, 402, 429})


@dataclass
class SweepReport:
    """
    What one sweep did, for its log line and for a caller that asks. The
    outcome counts are of writes committed; ``fetched`` counts every request.
    """

    passes: int = 0
    fetched: int = 0
    found: int = 0
    absent: int = 0
    unreachable: int = 0
    deferred: int = 0
    set_aside: int = 0
    written: int = 0
    stopped: str | None = None

    def line(self) -> str:
        plural = "" if self.passes == 1 else "es"
        line = (
            f"Enrichment sweep: {self.fetched} fetched in {self.passes} pass{plural} — "
            f"{self.found} found, {self.absent} absent, {self.unreachable} unreachable, "
            f"{self.deferred} deferred; {self.written} writes committed."
        )
        if self.set_aside:
            line += (
                f" {self.set_aside} set aside: the database refused the write, "
                f"and the row was deferred instead."
            )
        if self.stopped is not None:
            line += f" Stopped: {self.stopped}."
        return line


@dataclass(frozen=True)
class _Answer:
    """One fetch, read: the kind of answer, and the record when there is one."""

    kind: str  # "record" | "absent" | "refused" | "failed"
    record: dict | None = None
    detail: str = ""

    @property
    def answered(self) -> bool:
        """The endpoint answered about the generation: a record, or that there is none."""
        return self.kind in ("record", "absent")


class _SyncLog(Protocol):
    def pending_enrichment(self, llm_server: str, *, limit: int) -> list: ...
    def enrich_attempts(self, writes: list[EnrichmentWrite]) -> EnrichmentLanded: ...


def _read(response: httpx.Response | None, error: Exception | None) -> _Answer:
    """What the endpoint said, or that it said nothing."""
    if error is not None:
        return _Answer("failed", detail=type(error).__name__)
    assert response is not None
    status = response.status_code
    if status == 404:
        return _Answer("absent")
    if status in REFUSED:
        return _Answer("refused", detail=str(status))
    if status != 200:
        return _Answer("failed", detail=str(status))
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
        return _Answer("failed", detail="a 200 that is not a record")
    return _Answer("record", record=body)


def _number(value: Any) -> int | float | None:
    """A value for a ``Float`` column, or ``None``. ``bool`` is an ``int`` to Python."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _answered_write(attempt_id: Any, past_bound: bool, answer: _Answer) -> EnrichmentWrite:
    """The write for a row the endpoint answered: ``FOUND``, ``ABSENT``, or a deferral."""
    if answer.kind == "record":
        data = answer.record["data"]
        chain = data.get("provider_responses")
        return EnrichmentWrite(
            attempt_id,
            EnrichmentOutcome.FOUND,
            routing_chain=chain if isinstance(chain, list) else None,
            latency=_number(data.get("latency")),
            generation_record=answer.record,
        )
    return EnrichmentWrite(attempt_id, EnrichmentOutcome.ABSENT if past_bound else None)


class _Pass:
    """
    One pass's decisions: the module docstring's table, as the state the two
    loops drive — :meth:`take` each row's answer, fetch what :meth:`control`
    asks for and hand it to :meth:`judge_control`, and :meth:`close` at the
    end. Holds the failures still waiting for a verdict: one, or two before
    the control that judges them.
    """

    def __init__(self) -> None:
        self.writes: list[EnrichmentWrite] = []
        self.stop: str | None = None
        self._last_answered: str | None = None
        self._waiting: list[tuple[Any, str, bool, str]] = []

    def take(self, attempt_id: Any, generation_id: str, past_bound: bool, answer: _Answer) -> bool:
        """One row's answer; ``False`` when the pass ends here."""
        if answer.answered:
            self._judge(rows_own=True)
            self._last_answered = generation_id
            self.writes.append(_answered_write(attempt_id, past_bound, answer))
            return True
        if answer.kind == "refused":
            self._judge(rows_own=False)
            self.writes.append(EnrichmentWrite(attempt_id, None))
            self.stop = _refused(answer)
            return False
        self._waiting.append((attempt_id, generation_id, past_bound, answer.detail))
        if len(self._waiting) == 2 and self._last_answered is None:
            details = self._details()
            self._judge(rows_own=False)
            self.stop = (
                "the generation endpoint failed twice in a row, with nothing answered "
                f"in the pass to tell its fault from the rows' ({details})"
            )
            return False
        return True

    def control(self, *, last: bool = False) -> str | None:
        """
        The id to fetch again now, to judge the failures waiting, or ``None``.
        Mid-pass, after two failures in a row, so that the pass neither ends on
        two rows' own failures nor goes on into an outage (#436's review round
        3, F8). At the end of the rows, for a failure no row followed, and only
        when a stamp hangs on the verdict: the row is past the bound. Either
        way only when the pass has an answered id to ask.
        """
        if self._last_answered is None or not self._waiting:
            return None
        if len(self._waiting) >= 2:
            return self._last_answered
        if last and self._waiting[0][2]:
            return self._last_answered
        return None

    def judge_control(self, answer: _Answer) -> bool:
        """The control's answer judges every failure waiting; ``False`` when the pass ends."""
        if answer.answered:
            self._judge(rows_own=True)
            return True
        details = self._details()
        self._judge(rows_own=False)
        if answer.kind == "refused":
            self.stop = _refused(answer)
        else:
            self.stop = (
                "the generation endpoint failed a control fetch of an id it had "
                f"answered ({details}; then {answer.detail})"
            )
        return False

    def close(self) -> None:
        """A failure still waiting at the end is unproven: deferred."""
        self._judge(rows_own=False)

    def _details(self) -> str:
        return "; ".join(detail for *_, detail in self._waiting)

    def _judge(self, *, rows_own: bool) -> None:
        """
        The waiting failures' writes: ``UNREACHABLE`` for each past the bound
        when the failures were the rows' own, else a deferral.
        """
        for attempt_id, generation_id, past_bound, detail in self._waiting:
            if rows_own:
                logger.warning(
                    "Enrichment sweep: %s failed (%s) while the endpoint answered a "
                    "fetch after it; %s.", generation_id, detail,
                    "stamped UNREACHABLE" if past_bound else "the row stays pending",
                )
            outcome = EnrichmentOutcome.UNREACHABLE if rows_own and past_bound else None
            self.writes.append(EnrichmentWrite(attempt_id, outcome))
        self._waiting = []


def _refused(answer: _Answer) -> str:
    return f"the generation endpoint refused the sweep ({answer.detail})"


def _api_key() -> str:
    from src.config import get_settings

    return get_settings().OPENROUTER_API_KEY.get_secret_value()


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _finish(report: SweepReport) -> SweepReport:
    logger.info(report.line())
    return report


def _tally(writes: list[EnrichmentWrite], set_aside: frozenset, report: SweepReport) -> None:
    """Count a committed pass's writes, a set-aside one as the deferral it became."""
    for write in writes:
        if write.attempt_id in set_aside:
            report.set_aside += 1
            report.deferred += 1
            logger.warning(
                "Enrichment sweep: the database refused the %s write for attempt %s; "
                "it was deferred instead.",
                "deferral" if write.outcome is None else write.outcome.value, write.attempt_id,
            )
        elif write.outcome is None:
            report.deferred += 1
        elif write.outcome is EnrichmentOutcome.FOUND:
            report.found += 1
        elif write.outcome is EnrichmentOutcome.ABSENT:
            report.absent += 1
        else:
            report.unreachable += 1


def _after_pass(rows: list, done: _Pass, landed: EnrichmentLanded, report: SweepReport) -> bool:
    """Count the pass and say whether another may follow."""
    report.passes += 1
    report.written += landed.written
    if done.writes and landed.written == 0:
        report.stopped = "a pass's writes did not land and were rolled back"
        return False
    _tally(done.writes, landed.set_aside, report)
    if done.stop is not None:
        report.stopped = done.stop
        return False
    return len(rows) >= PASS_LIMIT


def _resolve_key(api_key: str | None) -> str | None:
    """The key to use, or ``None`` when there is none — then the sweep is skipped."""
    key = _api_key() if api_key is None else api_key
    return key or None


def _fetch_sync(client: httpx.Client, key: str, generation_id: str) -> _Answer:
    try:
        response = client.get(GENERATION_URL, params={"id": generation_id}, headers=_headers(key))
    except httpx.RequestError as exc:
        return _read(None, exc)
    return _read(response, None)


async def _fetch_async(client: httpx.AsyncClient, key: str, generation_id: str) -> _Answer:
    try:
        response = await client.get(
            GENERATION_URL, params={"id": generation_id}, headers=_headers(key)
        )
    except httpx.RequestError as exc:
        return _read(None, exc)
    return _read(response, None)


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
            this = _Pass()
            for attempt_id, generation_id, past_bound in rows:
                report.fetched += 1
                answer = _fetch_sync(client, key, generation_id)
                if not this.take(attempt_id, generation_id, past_bound, answer):
                    break
                control = this.control()
                if control is not None:
                    report.fetched += 1
                    if not this.judge_control(_fetch_sync(client, key, control)):
                        break
            else:
                control = this.control(last=True)
                if control is not None:
                    report.fetched += 1
                    this.judge_control(_fetch_sync(client, key, control))
            this.close()
            landed = log.enrich_attempts(this.writes)
            if not _after_pass(rows, this, landed, report):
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
            this = _Pass()
            for attempt_id, generation_id, past_bound in rows:
                report.fetched += 1
                answer = await _fetch_async(client, key, generation_id)
                if not this.take(attempt_id, generation_id, past_bound, answer):
                    break
                control = this.control()
                if control is not None:
                    report.fetched += 1
                    if not this.judge_control(await _fetch_async(client, key, control)):
                        break
            else:
                control = this.control(last=True)
                if control is not None:
                    report.fetched += 1
                    this.judge_control(await _fetch_async(client, key, control))
            this.close()
            landed = await log.enrich_attempts(this.writes)
            if not _after_pass(rows, this, landed, report):
                break
    finally:
        if owned:
            await client.aclose()
    return _finish(report)
