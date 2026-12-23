"""
The descriptive acceptance reads (#429). Nothing here connects to anything.

Each read is two halves, tested separately, and that split is the pre-agreed
seam 2 of #427. **The statement** is compiled against the Postgres dialect and
asserted as literal SQL. **The shaping** is a pure function over the row tuples
that statement returns, and runs over literal tuples. Between them sits only
``conn.execute``, which is the part that genuinely needs a database.

Expected values are **literals**: SQL text written out, and dataclasses whose
every field is written as a number. No expectation is built the way the code
builds it.

**Most exclusions are decided in the shaping, not in the ``WHERE``.** A filter
in SQL drops rows nobody can count afterwards. So a statement groups by the
predicate's flags, and the shaping sorts each group into the read or into a
named exclusion count. That is why most tests here are over tuples, and why
several of them assert that what was read plus what was excluded equals what
was there.
"""
import asyncio
import inspect
import logging
import threading
import uuid
from decimal import Decimal
from enum import Enum
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy.dialects import postgresql

from src.call_log import engine as engine_module
from src.call_log.repos import LEDGER, reset_ledger
from src.log_analysis import reads
from src.log_analysis.queries import AsyncLogAnalysis, SyncLogAnalysis


def sql(statement) -> str:
    """The statement as Postgres will receive it, parameters left as binds."""
    return str(statement.compile(dialect=postgresql.dialect()))


RUN_A = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
RUN_B = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


# --------------------------------------------------------------------------
# The identity floor (#23 §7)
# --------------------------------------------------------------------------


def test_the_identity_floor_counts_headerless_responses_by_status():
    compiled = sql(reads.identity_floor())

    assert compiled == (
        "SELECT llm_attempt.http_status, "
        "count(*) FILTER (WHERE llm_attempt.generation_id_header IS NULL) AS n_no_header_id, "
        "count(*) AS n \n"
        "FROM llm_attempt GROUP BY llm_attempt.http_status "
        "ORDER BY llm_attempt.http_status"
    )


def test_the_identity_floor_reports_every_status_below_it_and_what_it_excluded():
    """
    *Every attempt except an auth failure is identifiable* (#23), made
    falsifiable: a 401 below the floor is expected, a 200 below it is a finding.
    The null-status row is the no-response attempts, which the floor's own
    predicate (``http_status IS NOT NULL``) excludes, so they are counted beside
    it rather than dropped.
    """
    rows = [
        (200, 1, 40),
        (400, 0, 3),
        (401, 2, 2),
        (None, 5, 5),
    ]

    floor = reads.shape_identity_floor(rows)

    assert floor == reads.IdentityFloor(
        by_status={200: 1, 401: 2},
        n_identified=42,
        n_no_response=5,
    )


def test_an_empty_log_has_an_empty_floor_and_nothing_excluded():
    assert reads.shape_identity_floor([]) == reads.IdentityFloor(
        by_status={}, n_identified=0, n_no_response=0
    )


# --------------------------------------------------------------------------
# Generation-id agreement (#23 §7)
# --------------------------------------------------------------------------


def test_the_agreement_read_counts_disagreement_only_where_both_ids_exist():
    compiled = sql(reads.generation_id_agreement())

    assert compiled == (
        "SELECT "
        "count(*) FILTER (WHERE llm_attempt.generation_id IS NOT NULL "
        "AND llm_attempt.generation_id_header IS NOT NULL) AS n, "
        "count(*) FILTER (WHERE llm_attempt.generation_id IS NOT NULL "
        "AND llm_attempt.generation_id_header IS NOT NULL "
        "AND llm_attempt.generation_id != llm_attempt.generation_id_header) AS n_disagree, "
        "count(*) FILTER (WHERE llm_attempt.generation_id IS NOT NULL "
        "AND llm_attempt.generation_id_header IS NULL) AS n_body_only, "
        "count(*) FILTER (WHERE llm_attempt.generation_id IS NULL "
        "AND llm_attempt.generation_id_header IS NOT NULL) AS n_header_only, "
        "count(*) FILTER (WHERE llm_attempt.generation_id IS NULL "
        "AND llm_attempt.generation_id_header IS NULL) AS n_neither \n"
        "FROM llm_attempt"
    )


def test_the_agreement_is_reported_with_its_n_and_the_rows_it_could_not_compare():
    """
    Zero disagreements across 7 rows and across 7,000 are different claims
    (#23 §7), so the n travels with the count. A 400 has only the header id and
    a 401 has neither, and those are counted beside the comparison, not in it.
    """
    agreement = reads.shape_generation_id_agreement([(7, 0, 1, 2, 3)])

    assert agreement == reads.IdAgreement(
        n=7, n_disagree=0, n_body_only=1, n_header_only=2, n_neither=3
    )


# --------------------------------------------------------------------------
# True cost per run (#7 read 4)
# --------------------------------------------------------------------------


def test_attempt_cost_is_summed_per_run_with_the_unpriced_kept_apart():
    attempt_level, call_level = reads.true_cost_per_run()

    assert sql(attempt_level) == (
        "SELECT llm_attempt.run_id, llm_attempt.cost IS NULL AS unpriced, "
        "sum(llm_attempt.cost) AS sum, count(*) AS n \n"
        "FROM llm_attempt GROUP BY llm_attempt.run_id, llm_attempt.cost IS NULL"
    )
    assert sql(call_level) == (
        "SELECT llm_call.run_id, llm_call.cost IS NULL AS unpriced, "
        "sum(llm_call.cost) AS sum, count(*) AS n \n"
        "FROM llm_call GROUP BY llm_call.run_id, llm_call.cost IS NULL"
    )


def test_no_null_cost_is_ever_coalesced_to_zero_in_sql():
    """A ``coalesce(sum(cost), 0)`` would report an unpriced run as free."""
    for statement in reads.true_cost_per_run():
        assert "coalesce" not in sql(statement).lower()


def test_a_null_cost_increments_n_null_and_leaves_the_sum_unchanged():
    """
    The criterion's fixture, read as a pair. The same run with and without one
    unpriced attempt: the sum is the same Decimal, and only ``n_null`` moves.
    """
    priced = [(RUN_A, False, Decimal("0.003"), 2)]
    with_a_null = priced + [(RUN_A, True, None, 1)]

    without = reads.shape_true_cost(priced, [])[RUN_A].attempts
    with_null = reads.shape_true_cost(with_a_null, [])[RUN_A].attempts

    assert without == reads.CostTotal(sum=Decimal("0.003"), n_priced=2, n_null=0)
    assert with_null == reads.CostTotal(sum=Decimal("0.003"), n_priced=2, n_null=1)


def test_a_run_with_nothing_priced_has_no_sum_rather_than_a_zero_one():
    totals = reads.shape_true_cost([(RUN_A, True, None, 3)], [])

    assert totals[RUN_A].attempts == reads.CostTotal(sum=None, n_priced=0, n_null=3)
    assert totals[RUN_A].attempts.sum is None


def test_the_two_levels_are_kept_separate_and_a_missing_level_reads_as_empty():
    """
    ``SUM(llm_attempt.cost)`` and ``SUM(llm_call.cost)`` side by side, never
    merged: the gap between them is the undercount being measured. A run with
    calls and no attempt rows (every run before the socket) gets an empty
    attempt level, which says *nothing there* and not *free*.
    """
    attempt_rows = [(RUN_A, False, Decimal("0.0090"), 3)]
    call_rows = [
        (RUN_A, False, Decimal("0.0030"), 1),
        (RUN_B, False, Decimal("0.0010"), 1),
        (RUN_B, True, None, 1),
    ]

    totals = reads.shape_true_cost(attempt_rows, call_rows)

    assert totals == {
        RUN_A: reads.RunCost(
            attempts=reads.CostTotal(sum=Decimal("0.0090"), n_priced=3, n_null=0),
            calls=reads.CostTotal(sum=Decimal("0.0030"), n_priced=1, n_null=0),
        ),
        RUN_B: reads.RunCost(
            attempts=reads.CostTotal(sum=None, n_priced=0, n_null=0),
            calls=reads.CostTotal(sum=Decimal("0.0010"), n_priced=1, n_null=1),
        ),
    }


def test_a_float_read_back_is_made_exact_before_it_is_returned():
    """A driver handing back a float must not put its error into a total."""
    totals = reads.shape_true_cost([(RUN_A, False, 0.1, 1)], [])

    assert totals[RUN_A].attempts.sum == Decimal("0.1")
    assert isinstance(totals[RUN_A].attempts.sum, Decimal)


# --------------------------------------------------------------------------
# Attempts per logical call (#7 read 2)
# --------------------------------------------------------------------------


def test_attempts_are_counted_per_call_including_calls_with_none():
    """
    A left outer join, so a call with no attempt rows is a 0 and not an
    absence. ``count(attempt_id)``, not ``count(*)``, since the outer join gives
    such a call one row of nulls and ``count(*)`` would read it as 1.
    """
    compiled = sql(reads.attempts_per_call())

    assert compiled == (
        "SELECT per_call.llm_server, per_call.seam_matched, "
        "per_call.outer_deadline_declared, per_call.outer_deadline_seconds, "
        "per_call.n_attempts, count(*) AS n_calls \n"
        "FROM (SELECT llm_call.call_id AS call_id, llm_call.llm_server AS llm_server, "
        "llm_call.seam_matched AS seam_matched, "
        "llm_call.outer_deadline_declared AS outer_deadline_declared, "
        "llm_call.outer_deadline_seconds AS outer_deadline_seconds, "
        "count(llm_attempt.attempt_id) AS n_attempts \n"
        "FROM llm_call LEFT OUTER JOIN llm_attempt ON llm_attempt.call_id = llm_call.call_id "
        "GROUP BY llm_call.call_id) AS per_call "
        "GROUP BY per_call.llm_server, per_call.seam_matched, "
        "per_call.outer_deadline_declared, per_call.outer_deadline_seconds, per_call.n_attempts "
        "ORDER BY per_call.outer_deadline_seconds, per_call.n_attempts"
    )


def test_no_bind_parameter_reaches_the_attempts_group_by():
    """
    A parameter in both the select list and ``GROUP BY`` can be numbered as two
    by a positional driver, and Postgres then refuses the query. So the
    statement carries no parameter at all.
    """
    assert reads.attempts_per_call().compile(dialect=postgresql.dialect()).params == {}


def test_the_distribution_is_split_by_declared_deadline_and_never_pooled():
    """
    A deadline truncates exactly the retry storms whose count this is, so two
    deadlines are two conditions (R-g). ``None`` as a key is *declared none*,
    which is a condition of its own and not a missing one.
    """
    rows = [
        ("openrouter", 1, True, 120.0, 1, 30),
        ("openrouter", 2, True, 120.0, 2, 4),
        ("openrouter", 1, True, None, 1, 9),
        ("openrouter", 3, True, None, 3, 1),
    ]

    read = reads.shape_attempts_per_call(rows, llm_server="openrouter")

    assert read.by_deadline == {120.0: {1: 30, 2: 4}, None: {1: 9, 3: 1}}


def test_a_call_with_fewer_attempt_rows_than_matches_is_a_write_gap_not_fewer_retries():
    """
    #34: ``seam_matched > attempts`` is a write gap. Left in the distribution,
    a call that matched three requests and kept two rows would read as a call
    that retried once, so storage loss would pass for fewer retries.
    """
    rows = [
        ("openrouter", 1, True, None, 0, 2),
        ("openrouter", 3, True, None, 2, 1),
        ("openrouter", 2, True, None, 2, 5),
    ]

    read = reads.shape_attempts_per_call(rows, llm_server="openrouter")

    assert read.by_deadline == {None: {2: 5}}
    assert read.n_write_gap == 3


def test_every_excluded_call_is_counted_once_under_its_first_ground():
    """
    Four grounds, in order: another server, headerless, write gap, undeclared
    deadline. Each excluded row also meets every later ground it can, so moving
    any ground ahead of an earlier one misfiles a row. Headerless and write gap
    cannot overlap, since ``seam_matched = 0`` is never above a count. Each
    count is a distinct power of two, so read plus excluded is every call
    there was, 1 + 2 + 4 + 8 + 16 + 32, and no misfiling can cancel out.
    """
    rows = [
        ("openrouter", 1, True, 60.0, 1, 1),
        ("groq", 0, False, None, 0, 2),
        ("groq", 2, False, None, 1, 4),
        ("openrouter", 0, False, None, 0, 8),
        ("openrouter", 2, False, None, 1, 16),
        ("openrouter", 1, False, None, 1, 32),
    ]

    read = reads.shape_attempts_per_call(rows, llm_server="openrouter")

    assert read == reads.AttemptsPerCall(
        by_deadline={60.0: {1: 1}},
        n_other_server=6,
        n_headerless=8,
        n_write_gap=16,
        n_undeclared_deadline=32,
    )


class _Servers(Enum):
    """Stands in for ``LlmServers``: an ``Enum`` with no ``str`` mixin."""

    OPENROUTER = "openrouter"


def test_a_server_given_as_an_enum_member_is_read_as_its_value():
    """
    The recorder writes ``member.value``. Compared raw, a member never equals
    that text, and every call would be another server's (#438 round 1, W3).
    """
    rows = [("openrouter", 1, True, None, 1, 9)]

    read = reads.shape_attempts_per_call(rows, llm_server=_Servers.OPENROUTER)

    assert read.by_deadline == {None: {1: 9}}
    assert read.n_other_server == 0


@pytest.mark.parametrize("llm_server", [None, 3, b"openrouter"])
def test_a_server_that_is_not_a_name_is_refused(llm_server):
    with pytest.raises(ValueError, match="llm_server is not a string"):
        reads.shape_attempts_per_call([], llm_server=llm_server)


# --------------------------------------------------------------------------
# The bypass count (#7 read 3)
# --------------------------------------------------------------------------


def test_the_bypass_read_reaches_the_run_through_the_attempts_own_run_id():
    """
    Through ``llm_attempt.run_id``, never through ``call_id``: the bypasses
    this read is about have a null ``call_id`` (#7 §7), and an orphan's
    ``call_id`` names a call row that is not there (#474). A
    left outer join, because opening the run is a write that can fail, and an
    attempt whose run never landed must still be counted (#432). A left outer
    join to ``llm_call`` too, only to tell an orphan, a ``call_id`` that
    matches no call row, from an attributed attempt (#474).
    """
    compiled = sql(reads.bypass_by_entry_point())

    assert compiled == (
        "SELECT llm_attempt.call_id IS NULL AS bypassed, "
        "llm_attempt.call_id IS NOT NULL AND llm_call.call_id IS NULL AS orphaned, "
        "llm_run.entry_point, llm_attempt.requested_slug, count(*) AS n \n"
        "FROM llm_attempt LEFT OUTER JOIN llm_run ON llm_run.run_id = llm_attempt.run_id "
        "LEFT OUTER JOIN llm_call ON llm_call.call_id = llm_attempt.call_id "
        "GROUP BY llm_attempt.call_id IS NULL, "
        "llm_attempt.call_id IS NOT NULL AND llm_call.call_id IS NULL, "
        "llm_run.entry_point, llm_attempt.requested_slug "
        "ORDER BY llm_run.entry_point, llm_attempt.requested_slug"
    )


def test_every_nonzero_bypass_group_is_reported_however_small():
    """
    Explanation, not magnitude (#7 §7): a single bypassed attempt is a group
    that needs a named cause, so nothing is thresholded away. ``None`` as an
    entry point is a run with no run row, and is a group like any other.
    """
    rows = [
        (True, False, "main_dev.py", "deepseek/deepseek-v4-flash-0731", 1),
        (True, False, None, "minimax/minimax-m3", 2),
        (True, False, "probe_a2_panel.py", None, 1),
        (False, False, "probe_a2_panel.py", "minimax/minimax-m3", 40),
        (False, False, "main_dev.py", "deepseek/deepseek-v4-flash-0731", 3),
    ]

    bypass = reads.shape_bypass(rows)

    assert bypass == reads.Bypass(
        groups={
            ("main_dev.py", "deepseek/deepseek-v4-flash-0731"): 1,
            (None, "minimax/minimax-m3"): 2,
            ("probe_a2_panel.py", None): 1,
        },
        n_attributed=43,
        n_orphaned=0,
    )


def test_an_orphaned_attempt_is_counted_apart_from_the_attributed_and_the_bypassed():
    """
    An orphan names a call with no row (departure 3a, #474): a call write that
    failed, or one not yet made for a call in flight, which the rows cannot
    tell apart. It is not a bypass, since it names a call, so it is no group;
    and it did not have a call, so ``n_attributed`` does not count it. It is
    summed over entry point and slug, which the statement groups it by on the
    way.
    """
    rows = [
        (True, False, "main_dev.py", "minimax/minimax-m3", 1),
        (False, True, "probe_a2_panel.py", "minimax/minimax-m3", 4),
        (False, True, None, None, 2),
        (False, False, "probe_a2_panel.py", "minimax/minimax-m3", 40),
    ]

    assert reads.shape_bypass(rows) == reads.Bypass(
        groups={("main_dev.py", "minimax/minimax-m3"): 1},
        n_attributed=40,
        n_orphaned=6,
    )


def test_no_bypass_over_no_attempts_is_told_apart_from_no_bypass_over_some():
    """
    Zero is ambiguous between *nothing bypassed* and *nothing was watching*
    (#7 §7). ``n_attributed`` is what tells them apart.
    """
    assert reads.shape_bypass([]) == reads.Bypass(groups={}, n_attributed=0, n_orphaned=0)
    assert reads.shape_bypass([(False, False, "x.py", "m", 5)]) == reads.Bypass(
        groups={}, n_attributed=5, n_orphaned=0
    )


# --------------------------------------------------------------------------
# The routing a call asked for: one classifier for every regime read (ADR 0009)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "llm_server, requested_provider, expected",
    [
        # Organic is one closed shape, on OpenRouter, and nothing else (ADR 0009).
        ("openrouter", {"require_parameters": True}, ("organic", None)),
        ("openrouter", {}, ("other", None)),
        ("openrouter", {"sort": "price"}, ("other", None)),
        ("openrouter", {"allow_fallbacks": True}, ("other", None)),
        ("openrouter", None, ("other", None)),
        ("openrouter", {"require_parameters": False}, ("other", None)),
        ("openrouter", {"require_parameters": 1}, ("other", None)),
        ("openrouter", {"require_parameters": True, "order": ["Venice"]}, ("other", None)),
        ("openrouter", {"require_parameters": True, "quantizations": ["fp8"]}, ("other", None)),
        ("openrouter", {"require_parameters": True, "only": None}, ("other", None)),
        ("openrouter", {"order": ["Venice"], "allow_fallbacks": False}, ("other", None)),
        ("openrouter", {"ignore": ["Venice"]}, ("other", None)),
        # A pin: forced only with exactly one provider and no fallbacks.
        ("openrouter", {"only": ["Venice"], "allow_fallbacks": False}, ("forced", "Venice")),
        ("openrouter", {"only": ["Venice"]}, ("other", None)),
        ("openrouter", {"only": ["Venice"], "allow_fallbacks": True}, ("other", None)),
        ("openrouter", {"only": ["Venice", "Baidu"], "allow_fallbacks": False}, ("other", None)),
        # Unknown: an unreadable request, or an empty `only` (#439).
        ("openrouter", {"only": []}, ("unknown", None)),
        ("openrouter", {"only": "Venice"}, ("unknown", None)),
        ("openrouter", "only Venice", ("unknown", None)),
        # No other server applies the `provider` object, whatever it holds.
        ("groq", {"require_parameters": True}, ("other", None)),
        ("groq", {"only": ["Venice"], "allow_fallbacks": False}, ("other", None)),
        ("groq", None, ("other", None)),
        ("groq", "only Venice", ("other", None)),
    ],
)
def test_one_classifier_reads_the_routing_off_the_server_and_the_whole_request(
    llm_server, requested_provider, expected
):
    kind, pinned = reads._routing(llm_server, requested_provider)

    assert (kind.value, pinned) == expected


# --------------------------------------------------------------------------
# Provider variance within a run (#7 read 6)
# --------------------------------------------------------------------------


def test_variance_groups_attempts_by_run_model_routing_and_served_provider():
    """
    Grouped by the **raw** columns, and classified in the shaping. *Header
    carried* and ``only``'s contents are both expressions with a bind parameter,
    and a parameter in ``GROUP BY`` is the hazard the attempts read avoids too.
    """
    statement = reads.provider_variance()

    assert sql(statement) == (
        "SELECT llm_attempt.run_id, llm_call.call_id IS NULL AS unattributed, "
        "llm_call.model, llm_call.llm_server, llm_call.requested_provider, "
        "llm_attempt.metadata_header, llm_attempt.served_provider, count(*) AS n \n"
        "FROM llm_attempt LEFT OUTER JOIN llm_call ON llm_call.call_id = llm_attempt.call_id "
        "GROUP BY llm_attempt.run_id, llm_call.call_id IS NULL, llm_call.model, "
        "llm_call.llm_server, llm_call.requested_provider, llm_attempt.metadata_header, "
        "llm_attempt.served_provider"
    )
    assert statement.compile(dialect=postgresql.dialect()).params == {}


PIN_AB = {"only": ["Baidu", "Relace"], "allow_fallbacks": True}


def test_a_pin_in_force_is_verified_against_k_and_against_only():
    """
    ``COUNT(DISTINCT served_provider) <= k``, and the set a subset of ``only``
    (#7 §5). ``only``'s order and its other keys do not split a group within
    one routing class: the partition is on the class and ``only``'s contents
    (#7 §3, ADR 0009).
    """
    rows = [
        (RUN_A, False, "deepseek-v4-flash-0731", "openrouter", PIN_AB, "injected", "Baidu", 6),
        (RUN_A, False, "deepseek-v4-flash-0731", "openrouter", {"only": ["Relace", "Baidu"]}, "caller_enabled", "Relace", 2),
    ]

    variance = reads.shape_provider_variance(rows)

    assert variance.groups == {
        (RUN_A, "deepseek-v4-flash-0731", "other", ("Baidu", "Relace")): reads.VarianceGroup(
            served_providers=("Baidu", "Relace"),
            n_attempts=8,
            k=2,
            within_k=True,
            subset_of_only=True,
        )
    }


def test_a_provider_outside_the_pin_fails_the_subset_check_verbatim():
    """
    Verbatim on both sides, as ``served_provider`` is never tidied: a ``baidu``
    in ``only`` does not admit a served ``Baidu``. That is the namespace gap
    reported on #429, made loud rather than folded away.
    """
    rows = [
        (RUN_A, False, "m", "openrouter", {"only": ["baidu"]}, "injected", "Baidu", 1),
        (RUN_A, False, "m", "openrouter", {"only": ["baidu"]}, "injected", "Venice", 1),
    ]

    group = reads.shape_provider_variance(rows).groups[(RUN_A, "m", "other", ("baidu",))]

    assert group == reads.VarianceGroup(
        served_providers=("Baidu", "Venice"),
        n_attempts=2,
        k=1,
        within_k=False,
        subset_of_only=False,
    )


def test_unconstrained_routing_reports_its_spread_with_no_k_to_hold_it_to():
    rows = [
        (RUN_B, False, "m", "openrouter", {"require_parameters": True}, "injected", "Baidu", 3),
        (RUN_B, False, "m", "openrouter", {"require_parameters": True}, "injected", "Relace", 1),
    ]

    group = reads.shape_provider_variance(rows).groups[(RUN_B, "m", "organic", None)]

    assert group == reads.VarianceGroup(
        served_providers=("Baidu", "Relace"),
        n_attempts=4,
        k=None,
        within_k=None,
        subset_of_only=None,
    )


def test_a_call_that_sent_no_provider_object_is_another_routing_not_organic():
    """
    SQL NULL is a call that sent no ``provider`` object, and so no
    ``require_parameters``. #439 read it as organic; ADR 0009 reverses that
    (#473). It is its own group, beside organic and never in it, and it is
    not an unknown regime.
    """
    rows = [
        (RUN_A, False, "m", "openrouter", None, "injected", "Baidu", 3),
        (RUN_A, False, "m", "openrouter", {"require_parameters": True}, "injected", "Baidu", 5),
    ]

    variance = reads.shape_provider_variance(rows)

    assert variance.groups == {
        (RUN_A, "m", "other", None): reads.VarianceGroup(
            served_providers=("Baidu",),
            n_attempts=3,
            k=None,
            within_k=None,
            subset_of_only=None,
        ),
        (RUN_A, "m", "organic", None): reads.VarianceGroup(
            served_providers=("Baidu",),
            n_attempts=5,
            k=None,
            within_k=None,
            subset_of_only=None,
        ),
    }
    assert variance.n_unknown_regime == 0


def test_a_forced_pin_and_a_one_provider_pin_with_fallbacks_are_two_groups():
    """
    ``only`` alone put both in one ``("Venice",)`` group of 5, measured at
    ``03ae850``; the pin read kept them apart as forced and other (ADR 0009, #473 (f)).
    """
    rows = [
        (RUN_A, False, "m", "openrouter", {"only": ["Venice"], "allow_fallbacks": False},
         "injected", "Venice", 2),
        (RUN_A, False, "m", "openrouter", {"only": ["Venice"]}, "injected", "Venice", 3),
    ]

    variance = reads.shape_provider_variance(rows)

    assert variance.groups == {
        (RUN_A, "m", "forced", ("Venice",)): reads.VarianceGroup(
            served_providers=("Venice",),
            n_attempts=2,
            k=1,
            within_k=True,
            subset_of_only=True,
        ),
        (RUN_A, "m", "other", ("Venice",)): reads.VarianceGroup(
            served_providers=("Venice",),
            n_attempts=3,
            k=1,
            within_k=True,
            subset_of_only=True,
        ),
    }


def test_the_organic_request_on_another_server_is_not_organic():
    """No server but OpenRouter applies the ``provider`` object (ADR 0009, #473 (c))."""
    rows = [
        (RUN_A, False, "m", "groq", {"require_parameters": True}, "injected", "Baidu", 4),
        (RUN_A, False, "m", "groq", {"only": ["Baidu"], "allow_fallbacks": False}, "injected", "Baidu", 2),
    ]

    variance = reads.shape_provider_variance(rows)

    # A pin sent to a server that ignores it was never in force: no `only`, no k.
    assert variance.groups == {
        (RUN_A, "m", "other", None): reads.VarianceGroup(
            served_providers=("Baidu",),
            n_attempts=6,
            k=None,
            within_k=None,
            subset_of_only=None,
        ),
    }


def test_an_empty_only_is_an_unknown_regime_until_openrouter_is_observed():
    """
    What OpenRouter does with ``only: []`` has not been observed, so the read
    refuses to classify it rather than report a pin of zero providers that
    nothing violated (``k=0``). The trade: an observed probe could relax this
    to organic routing or to a refusal; none is filed (#439, decision 2).
    """
    rows = [(RUN_A, False, "m", "openrouter", {"only": []}, "injected", "Baidu", 2)]

    variance = reads.shape_provider_variance(rows)

    assert variance.groups == {}
    assert variance.n_unknown_regime == 2


def test_a_headerless_null_request_falls_through_to_headerless():
    """
    The first-ground test below says a null request would fall through to
    *headerless*; this row makes that a driven claim (#471 round 5, M14).
    """
    rows = [(RUN_A, False, "m", "openrouter", None, "absent", None, 4)]

    variance = reads.shape_provider_variance(rows)

    assert (variance.n_unknown_regime, variance.n_headerless) == (0, 4)
    assert variance.groups == {}


def test_every_excluded_attempt_is_counted_once_under_its_first_ground():
    """
    Four grounds, in order: no call to reach the model through, unknown regime,
    headerless, no served provider. Each excluded row also meets every later
    ground, so moving any ground ahead of an earlier one misfiles a row. One
    attempt is read, and the other 2 + 4 + 8 + 16 + 32 are all accounted for.

    The unknown-regime row is a request that is not an object. A null one
    would be another routing and fall through to *headerless* (ADR 0009).
    """
    rows = [
        (RUN_A, False, "m", "openrouter", PIN_AB, "injected", "Baidu", 1),
        (RUN_A, True, None, None, None, "absent", None, 2),
        (RUN_A, False, "m", "openrouter", "Baidu", "absent", None, 4),
        (RUN_A, False, "m", "openrouter", PIN_AB, "absent", None, 8),
        (RUN_A, False, "m", "openrouter", PIN_AB, "caller_other", "Baidu", 16),
        (RUN_A, False, "m", "openrouter", PIN_AB, "injected", None, 32),
    ]

    variance = reads.shape_provider_variance(rows)

    assert variance.n_unattributed == 2
    assert variance.n_unknown_regime == 4
    assert variance.n_headerless == 24
    assert variance.n_no_served_provider == 32
    assert sum(g.n_attempts for g in variance.groups.values()) == 1


def test_an_unreadable_only_is_an_unknown_regime_and_never_split_into_letters():
    """
    ``set("Baidu")`` is five one-letter providers. A routing request whose
    ``only`` is not a list of strings, or which is not an object at all, does
    not say what the call asked for, so it is an unknown regime.
    """
    rows = [
        (RUN_A, False, "m", "openrouter", {"only": "Baidu"}, "injected", "Baidu", 1),
        (RUN_A, False, "m", "openrouter", {"only": [3]}, "injected", "Baidu", 2),
        (RUN_A, False, "m", "openrouter", ["only"], "injected", "Baidu", 4),
    ]

    variance = reads.shape_provider_variance(rows)

    assert variance.groups == {}
    assert variance.n_unknown_regime == 7


def test_header_carried_is_injected_or_caller_enabled_and_nothing_else():
    """Written as literals: a caller's ``disabled`` is ``caller_other`` (#34)."""
    assert reads.HEADER_CARRIED == frozenset({"injected", "caller_enabled"})


# --------------------------------------------------------------------------
# Joint refusal per candidate set (#7 read 5)
# --------------------------------------------------------------------------


def test_joint_refusal_reads_each_attempts_chain_with_its_calls_routing():
    statement = reads.joint_refusal()

    assert sql(statement) == (
        "SELECT llm_call.call_id IS NULL AS unattributed, llm_call.model, "
        "llm_call.llm_server, llm_call.requested_provider, "
        "llm_attempt.enriched_at IS NULL AS unswept, "
        "llm_attempt.routing_chain, count(*) AS n \n"
        "FROM llm_attempt LEFT OUTER JOIN llm_call ON llm_call.call_id = llm_attempt.call_id "
        "GROUP BY llm_call.call_id IS NULL, llm_call.model, llm_call.llm_server, "
        "llm_call.requested_provider, "
        "llm_attempt.enriched_at IS NULL, llm_attempt.routing_chain"
    )
    assert statement.compile(dialect=postgresql.dialect()).params == {}


def entry(provider: str, status: int) -> dict:
    """One `provider_responses[]` element, in the shape the endpoint returns."""
    return {
        "endpoint_id": "223c54e7-4db1-4098-980f-47741e7637ab",
        "id": "as-3fb7j3masu",
        "is_byok": False,
        "latency": 718,
        "model_permaslug": "minimax/minimax-m3-20260801",
        "provider_name": provider,
        "status": status,
    }


ORGANIC = {"require_parameters": True}
MINIMAX = "minimax-m3"


def test_a_429_inside_one_attempts_chain_is_a_refusal_at_one_instant():
    """
    ``Parasail:429 -> Venice:200`` is one instant at which Parasail refused
    and Venice did not (#7 §5). It is an upstream try within one of our
    attempts, not a retry we made. A chain that never tried a member says
    nothing about the set, and is counted as not covering it.
    """
    rows = [
        (False, MINIMAX, "openrouter", ORGANIC, False, [entry("Parasail", 429), entry("Venice", 200)], 3),
        (False, MINIMAX, "openrouter", ORGANIC, False,
         [entry("Parasail", 429), entry("Venice", 429), entry("CoreWeave", 200)], 2),
        (False, MINIMAX, "openrouter", ORGANIC, False, [entry("CoreWeave", 200)], 5),
    ]

    read = reads.shape_joint_refusal(
        rows, candidate_sets={MINIMAX: [{"Parasail", "Venice"}, {"Parasail"}]}
    )

    assert read.groups == {
        (MINIMAX, "organic", None, ("Parasail", "Venice")): reads.RefusalCount(
            n_covering=5, n_joint_refusal=2, n_not_covering=5
        ),
        (MINIMAX, "organic", None, ("Parasail",)): reads.RefusalCount(
            n_covering=5, n_joint_refusal=5, n_not_covering=5
        ),
    }


def test_a_provider_that_also_answered_in_the_same_chain_did_not_refuse():
    """Refused means every one of its tries in the chain was a 429."""
    rows = [
        (False, MINIMAX, "openrouter", ORGANIC, False, [entry("Venice", 429), entry("Venice", 200)], 1),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups[(MINIMAX, "organic", None, ("Venice",))] == reads.RefusalCount(
        n_covering=1, n_joint_refusal=0, n_not_covering=0
    )


def test_a_provider_refused_only_if_every_one_of_its_tries_was_a_429():
    """
    Not the last try's status: a 503 then a 429 from one provider is a provider
    that failed once without refusing, so it did not refuse every time.
    """
    rows = [
        (False, MINIMAX, "openrouter", ORGANIC, False,
         [entry("Venice", 503), entry("Venice", 429), entry("Baidu", 200)], 1),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups[(MINIMAX, "organic", None, ("Venice",))] == reads.RefusalCount(
        n_covering=1, n_joint_refusal=0, n_not_covering=0
    )


def test_a_5xx_is_not_a_refusal():
    rows = [(False, MINIMAX, "openrouter", ORGANIC, False, [entry("Venice", 503), entry("Baidu", 200)], 1)]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups[(MINIMAX, "organic", None, ("Venice",))].n_joint_refusal == 0


def test_forced_and_organic_chains_are_never_pooled():
    """Partitioned on the routing class and ``only``'s contents, as the variance read is."""
    forced = {"only": ["Venice"], "allow_fallbacks": False, "require_parameters": True}
    rows = [
        (False, MINIMAX, "openrouter", ORGANIC, False, [entry("Venice", 429), entry("Baidu", 200)], 1),
        (False, MINIMAX, "openrouter", forced, False, [entry("Venice", 200)], 4),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups == {
        (MINIMAX, "organic", None, ("Venice",)): reads.RefusalCount(
            n_covering=1, n_joint_refusal=1, n_not_covering=0
        ),
        (MINIMAX, "forced", ("Venice",), ("Venice",)): reads.RefusalCount(
            n_covering=4, n_joint_refusal=0, n_not_covering=0
        ),
    }


def test_every_attempt_without_a_readable_chain_is_counted_once_under_its_first_ground():
    """
    Six grounds, in order: no call, unknown regime, not yet swept, swept with
    no chain, a chain whose grammar is not ``provider_responses[]``'s, and a
    model with no candidate set named. The joint-refusal number is entirely a
    function of reading the chain correctly (#7 §5), so a chain that cannot be
    read is counted, never guessed at.

    Each excluded row also meets every later ground it can, so moving any
    ground ahead of an earlier one misfiles a row. *No chain* and *unreadable
    chain* cannot overlap, so each earlier ground has one row of each. Counts
    are distinct powers of two, and read plus excluded is all 8191 attempts.

    The unknown-regime rows carry a request that is not an object. A null one
    would be another routing and fall through to *unswept* (ADR 0009).
    """
    unreadable = "Parasail:429 -> Venice:200"
    rows = [
        (True, None, None, None, True, None, 1),
        (True, None, None, None, True, unreadable, 2),
        (False, "other", "openrouter", "Venice", True, None, 4),
        (False, "other", "openrouter", "Venice", True, unreadable, 8),
        (False, "other", "openrouter", ORGANIC, True, None, 16),
        (False, "other", "openrouter", ORGANIC, True, unreadable, 32),
        (False, "other", "openrouter", ORGANIC, False, None, 64),
        (False, "other", "openrouter", ORGANIC, False, [], 128),
        (False, "other", "openrouter", ORGANIC, False, unreadable, 256),
        (False, "other", "openrouter", ORGANIC, False, [{"provider_name": "Venice"}], 512),
        (False, "other", "openrouter", ORGANIC, False, [{"provider_name": "Venice", "status": True}], 1024),
        (False, "other", "openrouter", ORGANIC, False, [entry("Venice", 429)], 2048),
        (False, MINIMAX, "openrouter", ORGANIC, False, [entry("Venice", 429)], 4096),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read == reads.JointRefusal(
        groups={
            (MINIMAX, "organic", None, ("Venice",)): reads.RefusalCount(
                n_covering=4096, n_joint_refusal=4096, n_not_covering=0
            )
        },
        n_read=4096,
        n_unattributed=3,
        n_unknown_regime=12,
        n_unswept=48,
        n_no_chain=192,
        n_unreadable_chain=1792,
        n_no_candidate_set=2048,
    )


def test_a_boolean_status_is_an_unreadable_chain_and_not_a_try_that_served():
    """
    ``isinstance(True, int)`` holds in Python. Read as an int, a JSON ``true``
    status is a try that did not refuse, which is the permitting direction.
    """
    rows = [(False, MINIMAX, "openrouter", ORGANIC, False, [{"provider_name": "Venice", "status": True}], 1)]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups == {}
    assert read.n_unreadable_chain == 1


def test_a_chain_of_a_call_that_sent_no_provider_object_is_another_routing():
    """
    SQL NULL is a call that sent no ``provider`` object, and so no
    ``require_parameters``: another routing, not organic (ADR 0009, which
    reverses #439's reading). Its chains are their own group.
    """
    rows = [
        (False, "m", "openrouter", None, False, [entry("Parasail", 429), entry("Venice", 429)], 3),
        (False, "m", "openrouter", ORGANIC, False, [entry("Venice", 200)], 2),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={"m": [{"Venice"}]})

    assert read.groups == {
        ("m", "other", None, ("Venice",)): reads.RefusalCount(
            n_covering=3, n_joint_refusal=3, n_not_covering=0
        ),
        ("m", "organic", None, ("Venice",)): reads.RefusalCount(
            n_covering=2, n_joint_refusal=0, n_not_covering=0
        ),
    }
    assert read.n_unknown_regime == 0


def test_a_forced_pin_and_a_one_provider_pin_with_fallbacks_never_pool_their_chains():
    """``only`` alone keyed both ``("Venice",)``; the class splits them (ADR 0009, #473 (f))."""
    rows = [
        (False, "m", "openrouter", {"only": ["Venice"], "allow_fallbacks": False}, False,
         [entry("Venice", 429)], 2),
        (False, "m", "openrouter", {"only": ["Venice"]}, False, [entry("Venice", 200)], 3),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={"m": [{"Venice"}]})

    assert read.groups == {
        ("m", "forced", ("Venice",), ("Venice",)): reads.RefusalCount(
            n_covering=2, n_joint_refusal=2, n_not_covering=0
        ),
        ("m", "other", ("Venice",), ("Venice",)): reads.RefusalCount(
            n_covering=3, n_joint_refusal=0, n_not_covering=0
        ),
    }


def test_a_chain_of_the_organic_request_on_another_server_is_not_organic():
    """No server but OpenRouter applies the ``provider`` object (ADR 0009, #473 (c))."""
    rows = [(False, "m", "groq", ORGANIC, False, [entry("Venice", 429)], 4)]

    read = reads.shape_joint_refusal(rows, candidate_sets={"m": [{"Venice"}]})

    assert read.groups == {
        ("m", "other", None, ("Venice",)): reads.RefusalCount(
            n_covering=4, n_joint_refusal=4, n_not_covering=0
        ),
    }


def test_an_unswept_null_request_falls_through_to_unswept():
    """
    The first-ground test above says a null request would fall through to
    *unswept*; this row makes that a driven claim (#471 round 5, M15).
    """
    rows = [(False, MINIMAX, "openrouter", None, True, None, 2)]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert (read.n_unknown_regime, read.n_unswept) == (0, 2)
    assert read.groups == {}


def test_a_chain_under_an_empty_only_is_an_unknown_regime_until_observed():
    """
    What OpenRouter does with ``only: []`` is not observed, so the chain is
    not classified. A probe could relax this; none is filed (#439).
    """
    rows = [(False, MINIMAX, "openrouter", {"only": []}, False, [entry("Venice", 429)], 1)]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups == {}
    assert read.n_unknown_regime == 1


def test_a_chain_under_an_unreadable_only_is_an_unknown_regime():
    rows = [(False, MINIMAX, "openrouter", {"only": "Venice"}, False, [entry("Venice", 429)], 1)]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups == {}
    assert read.n_unknown_regime == 1


def test_a_model_with_no_candidate_set_named_yields_no_group_and_is_counted():
    """
    A readable chain nothing was asked of is still an attempt that was there.
    Uncounted, a log full of chains read as an empty result with every
    exclusion at 0 (#438 round 1, W2b).
    """
    rows = [(False, MINIMAX, "openrouter", ORGANIC, False, [entry("Venice", 429)], 7)]

    read = reads.shape_joint_refusal(rows, candidate_sets={"other-model": [{"Venice"}]})

    assert read.groups == {}
    assert read.n_read == 0
    assert read.n_no_candidate_set == 7


class _Models(Enum):
    """Stands in for ``ModelNames``: an ``Enum`` with no ``str`` mixin."""

    MINIMAX = "minimax-m3"


def test_a_model_given_as_an_enum_member_is_read_as_its_value():
    """
    ``llm_call.model`` holds ``member.value``. Keyed by the member itself, no
    chain matched, and the read was empty (#438 round 1, W2).
    """
    rows = [(False, MINIMAX, "openrouter", ORGANIC, False, [entry("Parasail", 429), entry("Venice", 429)], 5)]

    read = reads.shape_joint_refusal(
        rows, candidate_sets={_Models.MINIMAX: [{"Parasail", "Venice"}]}
    )

    assert read.groups == {
        (MINIMAX, "organic", None, ("Parasail", "Venice")): reads.RefusalCount(
            n_covering=5, n_joint_refusal=5, n_not_covering=0
        )
    }
    assert read.n_no_candidate_set == 0


def test_one_set_named_twice_is_refused_rather_than_doubling_its_n():
    """``{P, V}`` and ``[V, P]`` are one set; each chain counted twice (W1)."""
    with pytest.raises(ValueError, match="named twice for"):
        reads.shape_joint_refusal(
            [], candidate_sets={MINIMAX: [{"Parasail", "Venice"}, ["Venice", "Parasail"]]}
        )


def test_one_model_named_twice_is_refused():
    """A member and its value name one model, so its sets would be split."""
    with pytest.raises(ValueError, match="named twice in candidate_sets"):
        reads.shape_joint_refusal(
            [], candidate_sets={_Models.MINIMAX: [{"Venice"}], MINIMAX: [{"Parasail"}]}
        )


@pytest.mark.parametrize(
    "candidate_sets, message",
    [
        ({MINIMAX: [5]}, "is not a collection"),
        ({MINIMAX: [{3}]}, "provider in a set for 'minimax-m3' is not a string"),
        ({3: [{"Venice"}]}, "candidate_sets model is not a string"),
        ({MINIMAX: []}, "no candidate sets for"),
        ({MINIMAX: 5}, "are not a collection of sets"),
        ({MINIMAX: "Venice"}, "are not a collection of sets"),
        ([(MINIMAX, [{"Venice"}])], "candidate_sets is not a mapping"),
        ({MINIMAX: {"Venice": 1}}, "is a str or bytes, not a set of providers"),
    ],
    ids=["set-not-iterable", "member-not-str", "model-not-str", "no-sets", "sets-not-iterable",
         "sets-a-string", "not-a-mapping", "sets-a-dict"],
)
def test_a_malformed_candidate_set_raises_value_error_and_nothing_else(candidate_sets, message):
    """
    Each would otherwise raise ``TypeError`` or read as a set that matches no
    chain (W4a, W4b). The docstrings promise ``ValueError``, and only that.
    """
    with pytest.raises(ValueError, match=message):
        reads.shape_joint_refusal([], candidate_sets=candidate_sets)


def test_an_empty_candidate_set_is_refused_rather_than_vacuously_refusing():
    """
    ``all([])`` is ``True``, so an empty set would read as covered and jointly
    refused by every chain. That is the vacuous truth #7 §1 found in
    ``CaseJudgement.unanimous``.
    """
    with pytest.raises(ValueError, match="empty candidate set"):
        reads.shape_joint_refusal([], candidate_sets={MINIMAX: [set()]})


def test_a_bare_string_is_refused_as_a_candidate_set():
    """``"Venice"`` would otherwise be read as the six providers V, e, n, i, c, e."""
    with pytest.raises(ValueError, match="is a str or bytes, not a set of providers"):
        reads.shape_joint_refusal([], candidate_sets={MINIMAX: ["Venice"]})


# --------------------------------------------------------------------------
# The repository methods: execute, shape, and never raise
# --------------------------------------------------------------------------

FAKE_URL = "postgresql://postgres.abcdefghijkl:hunter2@aws-0-eu-central-2.pooler.supabase.com:5432/postgres"

READ_METHODS = [
    ("attempts_per_call", {"llm_server": "openrouter"}),
    ("bypass_by_entry_point", {}),
    ("true_cost_per_run", {}),
    ("joint_refusal", {"candidate_sets": {MINIMAX: [{"Venice"}]}}),
    ("provider_variance", {}),
    ("generation_id_agreement", {}),
    ("identity_floor", {}),
]

# Each read's name in its failure warning, written out (#478's review round 1,
# F2): a read that passed another read's name, or none, would say so here.
READ_LABELS = {
    "attempts_per_call": "attempts per call",
    "bypass_by_entry_point": "bypass count",
    "true_cost_per_run": "true cost per run",
    "joint_refusal": "joint refusal",
    "provider_variance": "provider variance",
    "generation_id_agreement": "generation-id agreement",
    "identity_floor": "identity floor",
}


@pytest.fixture(autouse=True)
def _clean_ledger():
    reset_ledger()
    yield
    reset_ledger()


def resolve(result):
    """Await only what needs awaiting, so every test runs on both flavours."""
    if inspect.isawaitable(result):
        return asyncio.run(result)
    return result


@pytest.fixture(params=[SyncLogAnalysis, AsyncLogAnalysis], ids=["sync", "async"])
def flavour(request):
    return request.param


@pytest.fixture
def enabled(monkeypatch):
    """The gate forced open; each test replaces the engines it would reach."""
    monkeypatch.setattr(
        engine_module, "get_settings", lambda: SimpleNamespace(DB_URL=SecretStr(FAKE_URL))
    )
    monkeypatch.setattr(engine_module, "_under_pytest", lambda: False)


class _Rows:
    """A connection that answers each execute with the next literal row set."""

    def __init__(self, answers: list[list[tuple]]):
        self.answers = list(answers)
        self.executed: list = []
        self.options: list = []

    def execution_options(self, **options):
        """
        Refuses an isolation change once a statement has run, as SQLAlchemy's
        ``Connection`` does after autobegin. Measured on 2.1.4, 2026-11-30:
        ``InvalidRequestError``, raised in ``Connection`` and not in a dialect.
        """
        if self.executed and "isolation_level" in options:
            raise RuntimeError("isolation_level may not be altered after autobegin")
        self.options.append(options)
        return self

    def execute(self, statement):
        self.executed.append(statement)
        rows = self.answers.pop(0)
        return SimpleNamespace(all=lambda: rows)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class _AsyncRows(_Rows):
    async def execution_options(self, **options):
        return _Rows.execution_options(self, **options)

    async def execute(self, statement):
        return _Rows.execute(self, statement)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


def answering(monkeypatch, flavour, answers):
    is_async = flavour is AsyncLogAnalysis
    connection = (_AsyncRows if is_async else _Rows)(answers)
    monkeypatch.setattr(
        engine_module,
        "get_async_engine" if is_async else "get_sync_engine",
        lambda: SimpleNamespace(connect=lambda: connection),
    )
    return connection


@pytest.mark.parametrize("method, kwargs", READ_METHODS)
def test_no_read_reaches_a_database_under_pytest(flavour, method, kwargs):
    """
    Trap 5 on the unforced gate. ``None`` and not an empty result: a read that
    did not run must not look like a read that found nothing.
    """
    assert resolve(getattr(flavour(), method)(**kwargs)) is None
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


@pytest.mark.parametrize("method, kwargs", READ_METHODS)
def test_a_failed_read_is_none_and_counted_never_raised_or_empty(
    flavour, enabled, monkeypatch, caplog, method, kwargs
):
    """
    A zero bypass count must mean *nothing bypassed*, never *the database was
    down* (#7 §7). So a failed read returns ``None``, which no shaped result
    is, and counts itself in ``LEDGER`` — as a read, never as a write (#440),
    and says so as a read.
    """
    def explode():
        raise OSError("connection refused")

    monkeypatch.setattr(engine_module, "get_sync_engine", explode)
    monkeypatch.setattr(engine_module, "get_async_engine", explode)

    with caplog.at_level(logging.WARNING):
        assert resolve(getattr(flavour(), method)(**kwargs)) is None
    assert [r.getMessage() for r in caplog.records] == [
        f"Call log read failed ({READ_LABELS[method]}) at "
        "aws-0-eu-central-2.pooler.supabase.com:5432/postgres — OSError: connection refused."
    ]
    assert (LEDGER.reads_failed, LEDGER.attempted, LEDGER.written, LEDGER.failed) == (1, 0, 0, 0)


def test_a_read_executes_its_statement_and_returns_the_shaped_rows(
    flavour, enabled, monkeypatch
):
    connection = answering(monkeypatch, flavour, [[(200, 0, 3), (None, 1, 1)]])

    floor = resolve(flavour().identity_floor())

    assert floor == reads.IdentityFloor(by_status={}, n_identified=3, n_no_response=1)
    assert len(connection.executed) == 1
    assert (LEDGER.reads_attempted, LEDGER.reads_ran, LEDGER.reads_failed) == (1, 1, 0)
    assert (LEDGER.attempted, LEDGER.written, LEDGER.failed) == (0, 0, 0)
    assert "FROM llm_attempt GROUP BY llm_attempt.http_status" in sql(connection.executed[0])


def test_true_cost_runs_the_attempt_level_first_and_the_call_level_second(
    flavour, enabled, monkeypatch
):
    connection = answering(
        monkeypatch,
        flavour,
        [[(RUN_A, False, Decimal("0.009"), 3)], [(RUN_A, False, Decimal("0.003"), 1)]],
    )

    totals = resolve(flavour().true_cost_per_run())

    assert totals == {
        RUN_A: reads.RunCost(
            attempts=reads.CostTotal(sum=Decimal("0.009"), n_priced=3, n_null=0),
            calls=reads.CostTotal(sum=Decimal("0.003"), n_priced=1, n_null=0),
        )
    }
    assert "FROM llm_attempt" in sql(connection.executed[0])
    assert "FROM llm_call" in sql(connection.executed[1])


def test_attempts_per_call_shapes_against_the_server_it_was_asked_for(
    flavour, enabled, monkeypatch
):
    answering(monkeypatch, flavour, [[("openrouter", 1, True, None, 1, 2), ("groq", 0, False, None, 0, 3)]])

    read = resolve(flavour().attempts_per_call(llm_server="groq"))

    assert read.n_other_server == 2
    assert read.n_headerless == 3


def test_a_row_the_shaping_cannot_read_fails_the_read_and_never_the_caller(
    flavour, enabled, monkeypatch
):
    """
    The shaping runs inside the log's ``read``'s ``try``. A row of the wrong width is
    a ``ValueError`` in the unpacking, and it costs the read, counted.
    """
    answering(monkeypatch, flavour, [[(200, 0)]])

    assert resolve(flavour().identity_floor()) is None
    assert (LEDGER.reads_failed, LEDGER.attempted, LEDGER.written, LEDGER.failed) == (1, 0, 0, 0)


def test_a_server_that_is_not_a_name_raises_to_the_caller_before_any_query(flavour, enabled):
    with pytest.raises(ValueError, match="llm_server is not a string"):
        resolve(flavour().attempts_per_call(llm_server=None))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


def test_a_server_given_as_an_enum_member_reaches_the_shaping_as_its_value(
    flavour, enabled, monkeypatch
):
    answering(monkeypatch, flavour, [[("openrouter", 1, True, None, 1, 9)]])

    read = resolve(flavour().attempts_per_call(llm_server=_Servers.OPENROUTER))

    assert read.by_deadline == {None: {1: 9}}
    assert read.n_other_server == 0


def test_an_empty_candidate_set_raises_to_the_caller_before_any_query(flavour, enabled):
    """A caller's bug, raised where it was made, not absorbed as a failed read."""
    with pytest.raises(ValueError, match="empty candidate set"):
        resolve(flavour().joint_refusal(candidate_sets={MINIMAX: [()]}))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


def test_a_read_takes_one_snapshot_for_all_of_its_statements(flavour, enabled, monkeypatch):
    """
    True cost runs two statements. Under ``READ COMMITTED`` each takes its own
    snapshot, so rows landing between them would make the two levels disagree
    by construction. ``REPEATABLE READ`` holds one snapshot for both.
    """
    connection = answering(monkeypatch, flavour, [[], []])

    resolve(flavour().true_cost_per_run())

    assert connection.options == [{"isolation_level": "REPEATABLE READ"}]


def test_candidate_sets_given_as_a_generator_are_read_and_not_used_up(
    flavour, enabled, monkeypatch
):
    """
    The sets are validated before the query and read again by the shaping. A
    generator consumed by the first pass would leave the second with nothing,
    and the model would silently yield no group.
    """
    answering(monkeypatch, flavour, [[(False, MINIMAX, "openrouter", ORGANIC, False, [entry("Venice", 429)], 1)]])

    read = resolve(flavour().joint_refusal(
        candidate_sets={MINIMAX: (members for members in [{"Venice"}])}
    ))

    assert read.groups == {
        (MINIMAX, "organic", None, ("Venice",)): reads.RefusalCount(
            n_covering=1, n_joint_refusal=1, n_not_covering=0
        )
    }


# Each read's shaping function and its statement count, written out (#443,
# #481 review round 1, W1): the async class shapes every one of these on
# the event loop. Only the pin read is shaped off it, and a default that sent
# every shaping to a worker thread, or one read that opted in, is red here.
SHAPES = {
    "attempts_per_call": ("shape_attempts_per_call", 1),
    "bypass_by_entry_point": ("shape_bypass", 1),
    "true_cost_per_run": ("shape_true_cost", 2),
    "joint_refusal": ("shape_joint_refusal", 1),
    "provider_variance": ("shape_provider_variance", 1),
    "generation_id_agreement": ("shape_generation_id_agreement", 1),
    "identity_floor": ("shape_identity_floor", 1),
}


@pytest.mark.parametrize("method, kwargs", READ_METHODS)
def test_the_async_class_shapes_every_read_on_the_event_loop(enabled, monkeypatch, method, kwargs):
    name, statements = SHAPES[method]
    answering(monkeypatch, AsyncLogAnalysis, [[] for _ in range(statements)])
    threads = []

    def shape(*row_sets, **_):
        threads.append(threading.get_ident())
        return "shaped"

    monkeypatch.setattr(reads, name, shape)

    async def read_on_a_loop():
        return threading.get_ident(), await getattr(AsyncLogAnalysis(), method)(**kwargs)

    loop_thread, result = asyncio.run(read_on_a_loop())

    assert (threads, result) == ([loop_thread], "shaped")
