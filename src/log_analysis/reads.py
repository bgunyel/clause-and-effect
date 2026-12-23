"""
The descriptive acceptance reads: what the log says, with what each read left out.

These are #7's reads 2 to 6, as amended, and #23's two: attempts per logical
call, the bypass count, true cost per run, joint refusal, provider variance
within a run, generation-id agreement and the identity floor. The pin read and
failure rate against difficulty, #7's 1 and 7, are #430's, in
:mod:`src.log_analysis.pin_read`. These are written
against the post-migration schema (revision ``6c0e1d2a9b47``) before any row
exists, so the bar can be run before the first acquisition call (#427).

Each read is a **statement builder** and a **shaping function**. The builder
returns a Core ``Select`` that is never executed here. The shaping function is
pure, over the row tuples that statement returns. The executors on
:class:`~src.log_analysis.queries.AsyncLogAnalysis` and
:class:`~src.log_analysis.queries.SyncLogAnalysis` do nothing but join the two. So the
SQL is asserted as a compiled literal, and the result logic over literal tuples,
with no database (``tests/test_log_analysis_reads.py``).

**No filter is silent.** Every read returns its value together with the counts
it excluded. Where a read depends on a predicate, such as *header carried*,
*deadline declared* or *regime known*, its statement **groups by** the raw
column, or by a parameter-free expression such as ``cost IS NULL``, rather than
filtering on it in ``WHERE``. The shaping then sorts each
group into the read or into a named exclusion count. A ``WHERE`` would drop
rows that nothing could count afterwards. A row excluded on two grounds is
counted once, under the first ground in the order each result documents, so
what was read plus what was excluded is always what was there.

**Never a bare number.** A sum comes with how many values it summed and how many
were null (#7 read 4). An agreement comes with the n it was computed over (#23
§7). A group the read reports is reported whatever its size, never thresholded
(#7 §7).

The repository rules hold here as they do for writes. Core constructs are used,
and no ``text()``: nothing here needed #24's interval literal. Every enum is
written with ``.value``. Nothing is bound to a ``NUMERIC`` column, since these
are reads. A cost read *back* passes through
:func:`~src.call_log.repos.statements.to_money`, so a driver that hands over a float
cannot put representation error into a total.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from sqlalchemy import Select, and_, func, select

from src.call_log.models import LlmAttempt, LlmCall, LlmRun, MetadataHeader
from src.call_log.repos.statements import to_money


# *Header carried*: the request, as sent, asked for routing metadata (#34). A
# caller's other value, such as `disabled`, is `caller_other` and does not count.
# `absent` is reachable only if the capture and mutation predicates diverged.
HEADER_CARRIED = frozenset(
    {MetadataHeader.INJECTED.value, MetadataHeader.CALLER_ENABLED.value}
)


# --------------------------------------------------------------------------
# A caller's names, as the log's text columns hold them
# --------------------------------------------------------------------------


def canonical_name(value: Any, *, what: str) -> str:
    """
    A name a caller passed, as the log's text column holds it, or ``ValueError``.

    An enum member becomes its ``.value``, which is the rule the recorder writes
    by (``_enum_value``). ``ModelNames`` and ``LlmServers`` have no ``str``
    mixin, so a member never compares equal to the text it was written as. Left
    raw, ``LlmServers.OPENROUTER`` would read every call as another server's,
    and a ``ModelNames`` key would match no chain at all (#438 round 1, W2 and
    W3). Anything that is still not a ``str`` is refused, since it can match no
    row either.

    The value is **not** checked against the enum's current members. The log is
    historical and the enums are not, so a model retired from ``ModelNames``
    must stay readable. A misspelt name shows up as an exclusion count, either
    ``n_other_server`` or ``n_no_candidate_set``, and never as a silent zero.
    """
    if isinstance(value, Enum):
        value = value.value
    if not isinstance(value, str):
        raise ValueError(f"{what} is not a string or a member of a string enum: {value!r}")
    return value


# --------------------------------------------------------------------------
# The identity floor (#23 §7)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class IdentityFloor:
    """
    Attempts that got a response and carried no ``x-generation-id``, by status.

    *Every attempt except an auth failure is identifiable* is the claim this
    makes falsifiable. On #23's evidence it rested on one 400 and one 401. A
    status below the floor other than 401 is a finding.

    ``by_status`` holds only nonzero statuses. ``n_identified`` is the rest of
    the responses, the ones that carried the header id, so the floor is read
    against its n. ``n_no_response`` is excluded by the floor's own predicate,
    ``http_status IS NOT NULL``: an attempt with no response has no headers to
    lack.
    """

    by_status: dict[int, int]
    n_identified: int
    n_no_response: int


def identity_floor() -> Select:
    """
    Per ``http_status``, all attempts and those with no header id.

    Grouped by status, with the null status kept as its own group, so the
    no-response attempts reach the shaping as a count and not as an absence.
    """
    attempt = LlmAttempt.__table__.c
    return (
        select(
            attempt.http_status,
            func.count()
            .filter(attempt.generation_id_header.is_(None))
            .label("n_no_header_id"),
            func.count().label("n"),
        )
        .group_by(attempt.http_status)
        .order_by(attempt.http_status)
    )


def shape_identity_floor(rows: Iterable[tuple[Any, ...]]) -> IdentityFloor:
    by_status: dict[int, int] = {}
    n_identified = 0
    n_no_response = 0
    for http_status, n_no_header_id, n in rows:
        if http_status is None:
            n_no_response += n
            continue
        if n_no_header_id:
            by_status[http_status] = n_no_header_id
        n_identified += n - n_no_header_id
    return IdentityFloor(
        by_status=by_status, n_identified=n_identified, n_no_response=n_no_response
    )


# --------------------------------------------------------------------------
# Generation-id agreement (#23 §7)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class IdAgreement:
    """
    The body ``id`` against the ``x-generation-id`` header, with its n.

    ``n_disagree`` is counted over ``n``, the attempts carrying both ids, and is
    expected to be 0. It stood at 0 of 7 on #23's evidence, so it was not worth a
    ``_source`` column. The three remaining counts are the attempts the
    comparison could not reach. A 400 carries only the header id, a 401
    neither, and a successful response that lost its header would be
    ``n_body_only``.
    """

    n: int
    n_disagree: int
    n_body_only: int
    n_header_only: int
    n_neither: int


def generation_id_agreement() -> Select:
    """One row: the comparison's n, its disagreements, and the three remainders."""
    attempt = LlmAttempt.__table__.c
    body = attempt.generation_id
    header = attempt.generation_id_header
    both = body.is_not(None) & header.is_not(None)
    return select(
        func.count().filter(both).label("n"),
        func.count().filter(both & (body != header)).label("n_disagree"),
        func.count().filter(body.is_not(None) & header.is_(None)).label("n_body_only"),
        func.count().filter(body.is_(None) & header.is_not(None)).label("n_header_only"),
        func.count().filter(body.is_(None) & header.is_(None)).label("n_neither"),
    )


def shape_generation_id_agreement(rows: Iterable[tuple[Any, ...]]) -> IdAgreement:
    """An aggregate with no ``GROUP BY`` returns exactly one row, even on no rows."""
    ((n, n_disagree, n_body_only, n_header_only, n_neither),) = rows
    return IdAgreement(
        n=n,
        n_disagree=n_disagree,
        n_body_only=n_body_only,
        n_header_only=n_header_only,
        n_neither=n_neither,
    )


# --------------------------------------------------------------------------
# True cost per run (#7 read 4)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class CostTotal:
    """
    A sum of costs, with how many values it summed and how many were null.

    **Never a bare sum.** A ``SUM`` skips nulls without saying so. Null means
    the provider did not report a cost, so a bare sum reports an undercount as a
    total, and that undercount is the defect being measured. ``sum`` is
    ``None`` when nothing was priced, never ``Decimal(0)``. Nothing priced is
    not the same as free.
    """

    sum: Decimal | None
    n_priced: int
    n_null: int


@dataclass(frozen=True)
class RunCost:
    """
    One run's cost at both levels, kept apart.

    ``attempts`` is ``SUM(llm_attempt.cost)``, which is what the run cost.
    ``calls`` is ``SUM(llm_call.cost)``, which is what each caller believed:
    the last attempt's metadata. The gap between the two is the undercount this
    project has been publishing. Merging the two would hide it.
    """

    attempts: CostTotal
    calls: CostTotal


def true_cost_per_run() -> tuple[Select, Select]:
    """
    Two statements, the attempt level first, each grouped by run and by
    whether the cost is null.

    The null group is its own row, so ``n_null`` is counted by the database and
    not inferred as ``count(*) - count(cost)`` by a caller that might forget.
    ``attempt.run_id`` is the run's own column (departure 6), so an attempt
    outside any call is still charged to its run.
    """
    return _cost_by_run(LlmAttempt.__table__.c), _cost_by_run(LlmCall.__table__.c)


def _cost_by_run(table_columns: Any) -> Select:
    unpriced = table_columns.cost.is_(None)
    return select(
        table_columns.run_id,
        unpriced.label("unpriced"),
        func.sum(table_columns.cost).label("sum"),
        func.count().label("n"),
    ).group_by(table_columns.run_id, unpriced)


def shape_true_cost(
    attempt_rows: Iterable[tuple[Any, ...]], call_rows: Iterable[tuple[Any, ...]]
) -> dict[uuid.UUID, RunCost]:
    """
    Every run either level has a row for. A run missing from one level gets
    an empty total there, ``(None, 0, 0)``.
    """
    attempts = _fold_costs(attempt_rows)
    calls = _fold_costs(call_rows)
    empty = CostTotal(sum=None, n_priced=0, n_null=0)
    return {
        run_id: RunCost(attempts=attempts.get(run_id, empty), calls=calls.get(run_id, empty))
        for run_id in {**attempts, **calls}
    }


def _fold_costs(rows: Iterable[tuple[Any, ...]]) -> dict[uuid.UUID, CostTotal]:
    totals: dict[uuid.UUID, CostTotal] = {}
    for run_id, unpriced, total, n in rows:
        so_far = totals.get(run_id, CostTotal(sum=None, n_priced=0, n_null=0))
        if unpriced:
            # The group's own sum is NULL by construction, so it is not read.
            totals[run_id] = CostTotal(
                sum=so_far.sum, n_priced=so_far.n_priced, n_null=so_far.n_null + n
            )
            continue
        amount = to_money(total)
        totals[run_id] = CostTotal(
            sum=amount if so_far.sum is None else so_far.sum + amount,
            n_priced=so_far.n_priced + n,
            n_null=so_far.n_null,
        )
    return totals


# --------------------------------------------------------------------------
# Attempts per logical call (#7 read 2)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class AttemptsPerCall:
    """
    How many upstream attempts each logical call made, as a distribution.

    It makes visible whether retries fire at all. ``by_deadline`` maps the
    declared outer deadline in seconds, with ``None`` for *declared none*, to a
    distribution ``{attempts: calls}``. A deadline truncates exactly the retry
    storms this counts, so two deadlines are two conditions and are never
    pooled (R-g).

    Excluded, each call once, under the first ground in this order:

    - ``n_other_server``: a call bought from another server. The socket
      captures OpenRouter alone, so such a call has no attempts to count.
    - ``n_headerless``: ``seam_matched = 0``. The seam never saw the call, so
      its attempt count says nothing about retries (#34).
    - ``n_write_gap``: ``seam_matched`` greater than the call's attempt rows
      (#34). Some attempts the seam saw did not land, so the row count is a
      lower bound. Left in, storage loss would read as fewer retries.
    - ``n_undeclared_deadline``: ``outer_deadline_declared`` is false. A
      forgotten declaration must not read as *no deadline* (#385).
    """

    by_deadline: dict[float | None, dict[int, int]]
    n_other_server: int
    n_headerless: int
    n_write_gap: int
    n_undeclared_deadline: int


def attempts_per_call() -> Select:
    """
    The calls, grouped by their attempt count and by every predicate the
    shaping excludes on.

    The inner query counts each call's attempts through a left outer join, so a
    call with none is a ``0``. ``count(attempt_id)`` counts only real children,
    where ``count(*)`` would count the outer join's row of nulls as 1. Grouping
    by ``call_id`` alone is enough because it is the key, and Postgres lets the
    call's other columns follow from it.

    **``seam_matched`` is grouped raw, and ``> 0`` is the shaping's.** As an
    expression, ``seam_matched > 0`` puts a bind parameter in both the select
    list and ``GROUP BY``. A driver that numbers its parameters positionally
    can send those as two parameters, and Postgres then refuses the select list
    as not grouped. The raw column has no parameter to number.
    """
    call = LlmCall.__table__.c
    attempt = LlmAttempt.__table__.c
    per_call = (
        select(
            call.call_id,
            call.llm_server,
            call.seam_matched,
            call.outer_deadline_declared,
            call.outer_deadline_seconds,
            func.count(attempt.attempt_id).label("n_attempts"),
        )
        .select_from(
            LlmCall.__table__.outerjoin(
                LlmAttempt.__table__, attempt.call_id == call.call_id
            )
        )
        .group_by(call.call_id)
        .subquery("per_call")
    )
    return (
        select(
            per_call.c.llm_server,
            per_call.c.seam_matched,
            per_call.c.outer_deadline_declared,
            per_call.c.outer_deadline_seconds,
            per_call.c.n_attempts,
            func.count().label("n_calls"),
        )
        .group_by(
            per_call.c.llm_server,
            per_call.c.seam_matched,
            per_call.c.outer_deadline_declared,
            per_call.c.outer_deadline_seconds,
            per_call.c.n_attempts,
        )
        .order_by(per_call.c.outer_deadline_seconds, per_call.c.n_attempts)
    )


def shape_attempts_per_call(
    rows: Iterable[tuple[Any, ...]], *, llm_server: Any
) -> AttemptsPerCall:
    """
    ``llm_server`` is the server the socket captures, as an ``LlmServers``
    member or its value (:func:`canonical_name`).
    """
    llm_server = canonical_name(llm_server, what="llm_server")
    by_deadline: dict[float | None, dict[int, int]] = {}
    n_other_server = n_headerless = n_write_gap = n_undeclared_deadline = 0
    for server, seam_matched, declared, deadline, n_attempts, n_calls in rows:
        if server != llm_server:
            n_other_server += n_calls
        elif seam_matched == 0:
            n_headerless += n_calls
        elif seam_matched > n_attempts:
            n_write_gap += n_calls
        elif not declared:
            n_undeclared_deadline += n_calls
        else:
            distribution = by_deadline.setdefault(deadline, {})
            distribution[n_attempts] = distribution.get(n_attempts, 0) + n_calls
    return AttemptsPerCall(
        by_deadline=by_deadline,
        n_other_server=n_other_server,
        n_headerless=n_headerless,
        n_write_gap=n_write_gap,
        n_undeclared_deadline=n_undeclared_deadline,
    )


# --------------------------------------------------------------------------
# The bypass count (#7 read 3)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Bypass:
    """
    Attempts that name no call (a null ``call_id``), grouped by
    ``(entry_point, model)``, with the attempts that had a call and the orphans
    counted beside them.

    The gate on every other read: a bypassed call is real but invisible to the
    pin read, so a number taken while this is unexplained is a number over an
    unknown denominator. **Every nonzero group needs a named cause.** That is
    explanation, not a threshold, because a threshold is exactly where a
    systematic bypass hides (#7 §7). So every group is reported, whatever its
    size.

    **There are two causes, and the rows cannot tell them apart.** Either the
    request was made outside any wrapper's context, which a plain thread started
    inside a wrapper is too, or it was made inside one whose own
    set-up failed, which makes the call unlogged (#491, :mod:`src.call_log.call`).
    The second logs one warning per call, *setting up a model call's row
    failed*, so look for it in the run's output before looking for a caller
    that skipped the wrapper.

    - The **model** is ``llm_attempt.requested_slug``, the slug off the request
      body, and not ``llm_call.model``. A bypassed attempt has no call row, so
      the slug is the only model it can name. ``None`` is a request body the
      socket could not parse.
    - The **entry point** is ``None`` when the attempt's run has no ``llm_run``
      row. The socket patch opens the run before its first attempt row (#432),
      as the recorder does before its first call row, so a process that only
      bypassed, such as ``main_dev.py``'s smoke call, has one; ``None`` is a
      run whose open failed — counted in ``LEDGER`` under ``run``.

    ``n_attributed`` is the attempts that did have a call. It is what tells
    *nothing bypassed* apart from *nothing was watching*.

    ``n_orphaned`` is the attempts that name a call with no row: ``call_id``
    set and no ``llm_call`` row to match it (departure 3a, #474). Such an
    attempt is not a bypass, since it names a call, so it is in no group; nor
    did it have a call, so it is not in ``n_attributed``. Each is counted in
    exactly one of the three.

    The trade the pin read records under ``orphan_clean`` holds here too, and
    wider. The socket writes an attempt while its request is in flight and the
    wrapper writes the call only after it returns (``call_log.py``), so the
    attempts of a call in flight when this is read are counted here, though
    its row is still to land: ``n_orphaned`` holds the call writes that failed
    and the ones not yet made, and the rows cannot tell them apart. This read
    takes no run scope, so that is a call in flight in any process writing the
    log, not only the caller's. It gates nothing, so it counts the attempt
    rather than block on it; read it when nothing is running.
    """

    groups: dict[tuple[str | None, str | None], int]
    n_attributed: int
    n_orphaned: int


def bypass_by_entry_point() -> Select:
    """
    All attempts, grouped by whether they bypassed, whether they are orphans,
    and by ``(entry_point, requested_slug)``.

    The run is reached through ``llm_attempt.run_id`` (departure 6). The path
    through ``call_id`` is broken for exactly the rows this read is about. The
    call is joined only to tell an orphan, a ``call_id`` that matches no call
    row, from an attributed attempt (#474); the join is outer and on the call's
    primary key, so it drops no attempt and multiplies none.
    """
    attempt = LlmAttempt.__table__.c
    call = LlmCall.__table__.c
    run = LlmRun.__table__.c
    bypassed = attempt.call_id.is_(None)
    orphaned = and_(attempt.call_id.is_not(None), call.call_id.is_(None))
    return (
        select(
            bypassed.label("bypassed"),
            orphaned.label("orphaned"),
            run.entry_point,
            attempt.requested_slug,
            func.count().label("n"),
        )
        .select_from(
            LlmAttempt.__table__.outerjoin(
                LlmRun.__table__, run.run_id == attempt.run_id
            ).outerjoin(LlmCall.__table__, call.call_id == attempt.call_id)
        )
        .group_by(bypassed, orphaned, run.entry_point, attempt.requested_slug)
        .order_by(run.entry_point, attempt.requested_slug)
    )


def shape_bypass(rows: Iterable[tuple[Any, ...]]) -> Bypass:
    groups: dict[tuple[str | None, str | None], int] = {}
    n_attributed = n_orphaned = 0
    for bypassed, orphaned, entry_point, requested_slug, n in rows:
        if bypassed:
            groups[(entry_point, requested_slug)] = n
        elif orphaned:
            n_orphaned += n
        else:
            n_attributed += n
    return Bypass(groups=groups, n_attributed=n_attributed, n_orphaned=n_orphaned)


# --------------------------------------------------------------------------
# Provider variance within a run (#7 read 6)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class VarianceGroup:
    """
    The distinct served providers of one ``(run_id, model, routing, only)``
    group.

    ``k`` is the number of distinct providers ``only`` named, or ``None`` when
    no ``only`` was in force: the calls sent none, or sent one to a server
    that does not apply it (:func:`_group_key`). With no ``k`` there is no pin to verify, so
    ``within_k`` and ``subset_of_only`` are ``None`` and not ``True``.

    ``subset_of_only`` compares **verbatim** strings. ``served_provider`` is
    never tidied (decision 16). So the verdict holds only when the pin spelled
    its providers the way ``served_provider`` records them, which is OpenRouter's
    display name. A pin sent as slugs reads as outside its own ``only``. That
    namespace gap is reported on #429, and nothing here folds case or maps
    names to hide it.
    """

    served_providers: tuple[str, ...]
    n_attempts: int
    k: int | None
    within_k: bool | None
    subset_of_only: bool | None


@dataclass(frozen=True)
class ProviderVariance:
    """
    ``COUNT(DISTINCT served_provider)`` per ``(run_id, model)``, partitioned by
    the routing the calls asked for, so that a pin in force is verified and not
    merely configured (#7 §5).

    The key is ``(run_id, model, routing, only)``. ``model`` is
    ``llm_call.model``, the ``ModelNames`` value, as an acceptance cell reads
    it. ``routing`` is :func:`_routing`'s class, ``"forced"``, ``"organic"`` or
    ``"other"``, the one every regime read takes (#473, ADR 0009). So a forced
    pin and a one-provider ``only`` that allows fallbacks are two groups, and
    so are organic and another routing with no ``only``, a NULL request among
    it. ``only`` is the sorted distinct providers the calls sent, or ``None``
    for routing with no ``only``: on its **contents**, not on whether the key
    is present, since production sends ``only`` too once a pin ships (#7 §3).
    Within *other*, every shape with the same ``only`` shares a group: NULL,
    ``{}``, a call on another server. The class keeps them out of organic and
    forced, which is what a verdict here is read against; their spread is
    reported, never a pin's verification.

    Excluded, each attempt once, under the first ground in this order:

    - ``n_unattributed``: no call row to reach the model through. That is a
      bypass, which the bypass read reports, or a call write that has not
      landed.
    - ``n_unknown_regime``: an OpenRouter call whose ``requested_provider``
      holds no readable ``only`` (see ``_only_of``), so what it asked for is
      not known. A null request is not one: it is another routing, in a group
      of its own (ADR 0009). An empty ``only`` is one, because what OpenRouter
      does with it has not been observed (#439).
    - ``n_headerless``: the request did not carry the header. Under it,
      ``served_provider`` may be read from the body alone, a different
      observation state, so the two conditions are not pooled.
    - ``n_no_served_provider``: nothing names who served it, such as a
      no-response attempt or an error body.
    """

    groups: dict[tuple[Any, str, str, tuple[str, ...] | None], VarianceGroup]
    n_unattributed: int
    n_unknown_regime: int
    n_headerless: int
    n_no_served_provider: int


def provider_variance() -> Select:
    """
    Attempts grouped by run, call model, server, routing request, header
    condition and served provider, all raw. The server is selected because the
    regime is read off it as well as the request (ADR 0009).

    *Header carried* and ``only``'s contents are left to the shaping, because
    each is an expression with a bind parameter. A parameter in both the
    select list and ``GROUP BY`` is the hazard :func:`attempts_per_call`
    documents. The run is the attempt's own ``run_id`` (departure 6).
    """
    attempt = LlmAttempt.__table__.c
    call = LlmCall.__table__.c
    unattributed = call.call_id.is_(None)
    return (
        select(
            attempt.run_id,
            unattributed.label("unattributed"),
            call.model,
            call.llm_server,
            call.requested_provider,
            attempt.metadata_header,
            attempt.served_provider,
            func.count().label("n"),
        )
        .select_from(
            LlmAttempt.__table__.outerjoin(LlmCall.__table__, call.call_id == attempt.call_id)
        )
        .group_by(
            attempt.run_id,
            unattributed,
            call.model,
            call.llm_server,
            call.requested_provider,
            attempt.metadata_header,
            attempt.served_provider,
        )
    )


# Returned by `_only_of` for a routing request it cannot read, which is then
# an unknown regime. A sentinel and not `None`, which is a readable answer:
# routing with no `only`, a SQL NULL request among it.
_UNREADABLE = object()

# The `llm_server` an OpenRouter call is recorded under: `LlmServers.OPENROUTER`'s
# value, which the recorder writes, spelt as the column holds it. A literal, as
# `sweep.LLM_SERVER` is, so the repository layer takes no import of `ai_common`.
OPENROUTER = "openrouter"

# The sole key of the one request organic routing is, `{"require_parameters":
# true}`, what every config sends today (`llm_config.py`, `model_args`).
# `_routing` compares its value with `is True`, because
# `{"require_parameters": 1} == {"require_parameters": True}` in Python.
_REQUIRE_PARAMETERS = "require_parameters"


def _only_of(requested_provider: Any) -> Any:
    """
    ``only``'s contents as a sorted tuple of distinct names, ``None`` when the
    request sent no ``only``, or ``_UNREADABLE``.

    Every read takes ``only`` from this function and from nothing else, and
    takes the regime from :func:`_routing`, which reads ``only`` here, so no
    two reads can disagree on an unreadable, a null or an empty ``only``
    (#439), nor on the regime as a whole (#473, ADR 0009).

    ``None`` is not organic. It says only that the request named no ``only``:
    SQL NULL, ``{}`` and ``{"require_parameters": true}`` all return it, and
    :func:`_routing` tells them apart. The recorder is the column's only
    writer and copies ``model_args["provider"]`` as the config holds it, so a
    NULL request is a call that sent no ``provider`` object, and with it no
    ``require_parameters``. ``scripts/probe_wire_params.py`` observed that
    step on the wire: 8 of 8 panelists' bodies carried ``"provider":
    {"require_parameters": true}``, and its control, with ``provider``
    removed from ``model_args``, sent none
    (``docs/dev-log/devlog_2026-08-25_session-1.md``, item 2).

    Unreadable is a request that is neither NULL nor an object, an ``only``
    that is not a list of strings, and an **empty** ``only``.
    ``set("Baidu")`` is five one-letter providers, so a string is refused here
    rather than iterated. An empty ``only`` is refused because what OpenRouter
    does with ``only: []`` has not been observed: read as a pin it would be a
    pin of zero providers that every served attempt violates, and read as
    organic it would be a guess. **That is a trade.** It refuses rather than
    guesses, and an observed probe of OpenRouter could relax it; none is filed
    (#439, decision 2). The pin read counts an unknown regime across the
    cell's whole family, the model on that channel (R-e), so one such call
    makes every pin read of that family inadmissible, not only its own
    cell's. It withholds the positive control's verdict too (#477, ADR 0010).
    """
    if requested_provider is None:
        return None
    if not isinstance(requested_provider, dict):
        return _UNREADABLE
    only = requested_provider.get("only")
    if only is None:
        return None
    if not isinstance(only, list) or not only or not all(isinstance(name, str) for name in only):
        return _UNREADABLE
    return tuple(sorted(set(only)))


class _Routing(Enum):
    """
    The four routings a call can have asked for. Every regime read classifies
    through :func:`_routing` and nothing else (#473, ADR 0009).
    """

    FORCED = "forced"
    ORGANIC = "organic"
    OTHER = "other"
    UNKNOWN = "unknown"


def _routing(llm_server: Any, requested_provider: Any) -> tuple[_Routing, str | None]:
    """
    The routing a call asked for, and for a measurement pin the provider pinned.

    Read off the server and the **whole** request, not off ``only`` alone
    (#473, ADR 0009), in this order:

    - **another routing** for any server but OpenRouter, whatever the request
      holds, an unreadable one included: no other server applies the
      ``provider`` object, so what it says was never in force.
    - **unknown regime** for a request ``_only_of`` cannot read, an empty
      ``only`` among them (#439).
    - **forced** for ``only`` naming exactly one provider with
      ``allow_fallbacks`` false, as §6 plants it (unchanged by #473).
    - **organic** for the request every config sends,
      ``{"require_parameters": true}``, and nothing else: an object whose sole
      key is ``require_parameters``, holding JSON ``true``. A closed shape, not
      "no ``only``, ``order`` or ``ignore``", because OpenRouter's ``provider``
      object has other keys that narrow the pool (``quantizations``,
      ``data_collection``, ``max_price``, ``zdr``), and an open rule would pool
      each of them into organic.
    - **another routing** for everything else: SQL NULL, ``{}``, any request
      without ``require_parameters`` true, ``order``, ``ignore`` or any other
      key beside it, a config pin of two or more providers, and a
      one-provider ``only`` that allows fallbacks.

    **The trade, and a reversal.** #439 and #471 read a NULL request as
    organic. It is another routing now: a call that sent no ``provider``
    object did not send ``require_parameters``, so OpenRouter could route it
    to a provider that ignores ``response_format``, whose prose reply is a
    ``STRUCTURE_PROBLEM``, the rate the acceptance reads measure. Pooled into
    organic it would be a second condition in one rate. It is counted as
    another routing, never refused as an unknown regime, so it blocks only
    the pin reads it touches: served, the cell of the provider that served
    it; not served, every cell of its family, since nothing places it
    (ADR 0009). No recorded row should be NULL or another shape
    today: every config is OpenRouter and sends the organic request, and the
    recorder is the column's only writer. That is derived from the code and
    its history, not counted in the table.
    """
    if llm_server != OPENROUTER:
        return _Routing.OTHER, None
    only = _only_of(requested_provider)
    if only is _UNREADABLE:
        return _Routing.UNKNOWN, None
    if only is not None:
        if len(only) == 1 and requested_provider.get("allow_fallbacks") is False:
            return _Routing.FORCED, only[0]
        return _Routing.OTHER, None
    if (
        isinstance(requested_provider, dict)
        and requested_provider.keys() == {_REQUIRE_PARAMETERS}
        and requested_provider[_REQUIRE_PARAMETERS] is True
    ):
        return _Routing.ORGANIC, None
    return _Routing.OTHER, None


def _group_key(llm_server: Any, requested_provider: Any) -> tuple[str, tuple[str, ...] | None] | None:
    """
    The ``(routing, only)`` a call's attempts are grouped by, or ``None`` for
    an unknown regime.

    ``routing`` is :func:`_routing`'s class. ``only`` is the ``only`` in
    force: read off an OpenRouter request, and ``None`` for a call to any
    other server, since no other server applies the ``provider`` object and a
    pin sent to one was never in force. Provider variance and joint refusal
    key their groups on this, and the pin read asks it whether another
    routing's ``only`` names the cell, so no two of them disagree on which
    ``only`` a call ran under.
    """
    kind, _ = _routing(llm_server, requested_provider)
    if kind is _Routing.UNKNOWN:
        return None
    if kind is _Routing.OTHER and llm_server != OPENROUTER:
        return kind.value, None
    return kind.value, _only_of(requested_provider)


def shape_provider_variance(rows: Iterable[tuple[Any, ...]]) -> ProviderVariance:
    served: dict[tuple[Any, str, str, tuple[str, ...] | None], dict[str, int]] = {}
    n_unattributed = n_unknown_regime = n_headerless = n_no_served_provider = 0
    for run_id, unattributed, model, llm_server, requested_provider, header, provider, n in rows:
        if unattributed:
            n_unattributed += n
        elif (routing := _group_key(llm_server, requested_provider)) is None:
            n_unknown_regime += n
        elif header not in HEADER_CARRIED:
            n_headerless += n
        elif provider is None:
            n_no_served_provider += n
        else:
            key = (run_id, model, *routing)
            counts = served.setdefault(key, {})
            counts[provider] = counts.get(provider, 0) + n
    groups = {}
    for key, counts in served.items():
        only = key[3]
        providers = tuple(sorted(counts))
        k = None if only is None else len(only)
        groups[key] = VarianceGroup(
            served_providers=providers,
            n_attempts=sum(counts.values()),
            k=k,
            within_k=None if k is None else len(providers) <= k,
            subset_of_only=None if only is None else set(providers) <= set(only),
        )
    return ProviderVariance(
        groups=groups,
        n_unattributed=n_unattributed,
        n_unknown_regime=n_unknown_regime,
        n_headerless=n_headerless,
        n_no_served_provider=n_no_served_provider,
    )


# --------------------------------------------------------------------------
# Joint refusal per candidate set (#7 read 5)
# --------------------------------------------------------------------------

# A refusal is a rate limit. A 5xx inside a chain is a failure to serve, but not
# the refusal whose correlation across providers sizes the acceptable set.
REFUSAL_STATUS = 429


@dataclass(frozen=True)
class RefusalCount:
    """
    For one candidate set: the chains that tried every member, and of those the
    ones in which every member refused.

    ``n_not_covering`` is the chains in the same partition that did not try
    every member. They say nothing about the set and are counted beside it.

    **The rate is conditional, and is printed, not corrected.** Organic routing
    stops at the first provider that serves. So a chain reaches a second member
    mostly when the first has already failed, and ``n_joint_refusal /
    n_covering`` is the joint refusal *among instants at which routing reached
    every member*. That is not the marginal P(all refuse). How to size a set
    from it is the acquisition's question, not this read's.
    """

    n_covering: int
    n_joint_refusal: int
    n_not_covering: int


@dataclass(frozen=True)
class JointRefusal:
    """
    Joint refusal per candidate set, read off ``routing_chain``'s
    ``provider_responses[]``.

    It is joint and not a product of marginals, because 429s are correlated
    across providers (#7 §5). One chain is one instant: ``Parasail:429 ->
    Venice:200`` is one moment at which Parasail refused and Venice did not.
    A 429 inside a chain is an **upstream try within one of our attempts**,
    never a retry we made, so this counts chains, which are attempts, and never
    calls.

    The key is ``(model, routing, only, candidate_set)``. ``model`` is
    ``llm_call.model``. ``routing`` and ``only`` are
    :class:`ProviderVariance`'s, read through the one classifier, so forced,
    organic and another routing never pool, and a forced pin never pools with
    a one-provider ``only`` that allows fallbacks (#473, ADR 0009). The
    candidate set is sorted. Provider names are compared verbatim, and the
    chain's ``provider_name`` is the same display name ``served_provider``
    records.

    Excluded, each attempt once, under the first ground in this order:
    ``n_unattributed`` (no call row), ``n_unknown_regime`` (no readable
    ``only``, an empty one included, as in :class:`ProviderVariance`; a null
    ``requested_provider`` is another routing, read in a group of its own,
    and is not counted here), ``n_unswept``
    (``enriched_at`` null, since the chain is phase 2), ``n_no_chain`` (swept
    and no chain, or an empty one), ``n_unreadable_chain`` (not a list of
    objects each with a string ``provider_name`` and an integer ``status``),
    and ``n_no_candidate_set`` (a readable chain of a model the caller named no
    set for). This read is entirely a function of parsing the chain correctly,
    so a chain that cannot be read is counted and never guessed at.

    ``n_read`` is the attempts whose chain was read against the model's sets.
    One attempt counts in every set its model names, so the groups do not sum
    to the attempts. ``n_read`` does, with the six exclusions, to every attempt
    there was. Without ``n_no_candidate_set`` a model missing from the sets,
    or keyed by a name that matches no row, gave an empty read with every
    exclusion at 0 (#438 round 1, W2).
    """

    groups: dict[tuple[str, str, tuple[str, ...] | None, tuple[str, ...]], RefusalCount]
    n_read: int
    n_unattributed: int
    n_unknown_regime: int
    n_unswept: int
    n_no_chain: int
    n_unreadable_chain: int
    n_no_candidate_set: int


def joint_refusal() -> Select:
    """
    Attempts grouped by call model, server, routing request, swept state and
    chain.

    Identical chains collapse into one row with its count, and every other
    column is raw for the reason :func:`provider_variance` gives.
    """
    attempt = LlmAttempt.__table__.c
    call = LlmCall.__table__.c
    unattributed = call.call_id.is_(None)
    unswept = attempt.enriched_at.is_(None)
    return (
        select(
            unattributed.label("unattributed"),
            call.model,
            call.llm_server,
            call.requested_provider,
            unswept.label("unswept"),
            attempt.routing_chain,
            func.count().label("n"),
        )
        .select_from(
            LlmAttempt.__table__.outerjoin(LlmCall.__table__, call.call_id == attempt.call_id)
        )
        .group_by(
            unattributed,
            call.model,
            call.llm_server,
            call.requested_provider,
            unswept,
            attempt.routing_chain,
        )
    )


def _read_chain(chain: Any) -> dict[str, bool] | None:
    """
    Each provider the chain tried, mapped to whether it refused every time.

    ``None`` when the chain is not in ``provider_responses[]``'s grammar.
    ``bool`` is excluded from the status check on purpose, since Python
    counts it as an ``int``.
    """
    if not isinstance(chain, list):
        return None
    refused: dict[str, bool] = {}
    for try_ in chain:
        if not isinstance(try_, dict):
            return None
        provider = try_.get("provider_name")
        status = try_.get("status")
        if not isinstance(provider, str) or not isinstance(status, int) or isinstance(status, bool):
            return None
        refused[provider] = refused.get(provider, True) and status == REFUSAL_STATUS
    return refused


def validate_candidate_sets(
    candidate_sets: Mapping[Any, Iterable[Collection[str]]],
) -> dict[str, list[tuple[str, ...]]]:
    """
    The sets as sorted tuples keyed by model name, or ``ValueError``.

    The repository calls this before it reaches the database and hands the
    shaping what it returns. So a caller's bug raises to the caller and is not
    absorbed as a failed read, and a generator is read once and not used up.
    Every refusal below is a set that would otherwise read as something it is
    not:

    - **An empty set.** ``all([])`` is ``True``, so it would read as covered
      and jointly refused by every chain. A model with no sets at all is
      refused too, since it asks for nothing.
    - **A string where a set belongs.** A string is a collection of its
      letters, so ``"Venice"`` would be six providers.
    - **A name that is not a ``str``.** The model key and each member go
      through :func:`canonical_name`, so a ``ModelNames`` key becomes its
      value, and a member such as ``3`` is refused instead of never matching.
      A set that is not iterable at all is refused, not left to raise
      ``TypeError``.
    - **A set or a model named twice.** ``{P, V}`` and ``[V, P]`` are one set,
      and each chain would be counted in it twice, doubling its n. A
      ``ModelNames`` key and its value are one model.
    """
    if not isinstance(candidate_sets, Mapping):
        raise ValueError(f"candidate_sets is not a mapping: {candidate_sets!r}")
    named: dict[str, list[tuple[str, ...]]] = {}
    for key, sets in candidate_sets.items():
        model = canonical_name(key, what="candidate_sets model")
        if model in named:
            raise ValueError(f"model {model!r} is named twice in candidate_sets")
        if isinstance(sets, (str, bytes)) or not isinstance(sets, Iterable):
            raise ValueError(f"candidate sets for {model!r} are not a collection of sets: {sets!r}")
        named[model] = []
        for members in sets:
            if isinstance(members, (str, bytes)):
                raise ValueError(
                    f"candidate set for {model!r} is a str or bytes, not a set of providers: {members!r}"
                )
            if not isinstance(members, Iterable):
                raise ValueError(f"candidate set for {model!r} is not a collection: {members!r}")
            normalised = tuple(
                sorted({canonical_name(m, what=f"provider in a set for {model!r}") for m in members})
            )
            if not normalised:
                raise ValueError(f"empty candidate set for {model!r}")
            if normalised in named[model]:
                raise ValueError(f"candidate set {normalised!r} is named twice for {model!r}")
            named[model].append(normalised)
        if not named[model]:
            raise ValueError(f"no candidate sets for {model!r}")
    return named


def shape_joint_refusal(
    rows: Iterable[tuple[Any, ...]],
    *,
    candidate_sets: Mapping[Any, Iterable[Collection[str]]],
) -> JointRefusal:
    """
    ``candidate_sets`` maps a model, a ``ModelNames`` member or the value
    ``llm_call.model`` holds, to the candidate sets to read for it. A model with
    no sets named yields no group, and its readable chains are counted in
    ``n_no_candidate_set``.
    """
    named = validate_candidate_sets(candidate_sets)
    counts: dict[tuple[str, str, tuple[str, ...] | None, tuple[str, ...]], list[int]] = {}
    n_unattributed = n_unknown_regime = n_unswept = n_no_chain = n_unreadable = 0
    n_no_candidate_set = n_read = 0
    for unattributed, model, llm_server, requested_provider, unswept, chain, n in rows:
        if unattributed:
            n_unattributed += n
            continue
        routing = _group_key(llm_server, requested_provider)
        if routing is None:
            n_unknown_regime += n
            continue
        if unswept:
            n_unswept += n
            continue
        if chain is None or chain == []:
            n_no_chain += n
            continue
        refused = _read_chain(chain)
        if refused is None:
            n_unreadable += n
            continue
        if model not in named:
            n_no_candidate_set += n
            continue
        n_read += n
        for members in named[model]:
            tally = counts.setdefault((model, *routing, members), [0, 0, 0])
            if all(member in refused for member in members):
                tally[0] += n
                if all(refused[member] for member in members):
                    tally[1] += n
            else:
                tally[2] += n
    return JointRefusal(
        groups={
            key: RefusalCount(n_covering=c, n_joint_refusal=j, n_not_covering=x)
            for key, (c, j, x) in counts.items()
        },
        n_read=n_read,
        n_unattributed=n_unattributed,
        n_unknown_regime=n_unknown_regime,
        n_unswept=n_unswept,
        n_no_chain=n_no_chain,
        n_unreadable_chain=n_unreadable,
        n_no_candidate_set=n_no_candidate_set,
    )
