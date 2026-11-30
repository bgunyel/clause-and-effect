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
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy.dialects import postgresql

from src.db import engine as engine_module
from src.db.repos import LEDGER, AsyncCallLog, SyncCallLog, reads, reset_ledger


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
    deadline. The headerless row is also undeclared and the write-gap row is
    also undeclared, and each is counted once, under its first ground. So read
    plus excluded is every call there was: 5 + 7 + 11 + 3 + 13.
    """
    rows = [
        ("openrouter", 1, True, 60.0, 1, 5),
        ("groq", 0, False, None, 0, 7),
        ("openrouter", 0, False, None, 0, 11),
        ("openrouter", 2, False, None, 1, 3),
        ("openrouter", 1, False, None, 1, 13),
    ]

    read = reads.shape_attempts_per_call(rows, llm_server="openrouter")

    assert read == reads.AttemptsPerCall(
        by_deadline={60.0: {1: 5}},
        n_other_server=7,
        n_headerless=11,
        n_write_gap=3,
        n_undeclared_deadline=13,
    )


# --------------------------------------------------------------------------
# The bypass count (#7 read 3)
# --------------------------------------------------------------------------


def test_the_bypass_read_reaches_the_run_through_the_attempts_own_run_id():
    """
    Through ``llm_attempt.run_id``, never through ``call_id``: the rows this
    read is about are exactly the ones whose ``call_id`` is null (#7 §7). A
    left outer join, because the run row is opened lazily by the first *call*,
    and a process that only ever bypassed has none.
    """
    compiled = sql(reads.bypass_by_entry_point())

    assert compiled == (
        "SELECT llm_attempt.call_id IS NULL AS bypassed, llm_run.entry_point, "
        "llm_attempt.requested_slug, count(*) AS n \n"
        "FROM llm_attempt LEFT OUTER JOIN llm_run ON llm_run.run_id = llm_attempt.run_id "
        "GROUP BY llm_attempt.call_id IS NULL, llm_run.entry_point, llm_attempt.requested_slug "
        "ORDER BY llm_run.entry_point, llm_attempt.requested_slug"
    )
    assert "llm_call" not in compiled


def test_every_nonzero_bypass_group_is_reported_however_small():
    """
    Explanation, not magnitude (#7 §7): a single bypassed attempt is a group
    that needs a named cause, so nothing is thresholded away. ``None`` as an
    entry point is a run with no run row, and is a group like any other.
    """
    rows = [
        (True, "main_dev.py", "deepseek/deepseek-v4-flash-0731", 1),
        (True, None, "minimax/minimax-m3", 2),
        (True, "probe_a2_panel.py", None, 1),
        (False, "probe_a2_panel.py", "minimax/minimax-m3", 40),
        (False, "main_dev.py", "deepseek/deepseek-v4-flash-0731", 3),
    ]

    bypass = reads.shape_bypass(rows)

    assert bypass == reads.Bypass(
        groups={
            ("main_dev.py", "deepseek/deepseek-v4-flash-0731"): 1,
            (None, "minimax/minimax-m3"): 2,
            ("probe_a2_panel.py", None): 1,
        },
        n_attributed=43,
    )


def test_no_bypass_over_no_attempts_is_told_apart_from_no_bypass_over_some():
    """
    Zero is ambiguous between *nothing bypassed* and *nothing was watching*
    (#7 §7). ``n_attributed`` is what tells them apart.
    """
    assert reads.shape_bypass([]) == reads.Bypass(groups={}, n_attributed=0)
    assert reads.shape_bypass([(False, "x.py", "m", 5)]) == reads.Bypass(
        groups={}, n_attributed=5
    )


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
        "llm_call.model, llm_call.requested_provider, llm_attempt.metadata_header, "
        "llm_attempt.served_provider, count(*) AS n \n"
        "FROM llm_attempt LEFT OUTER JOIN llm_call ON llm_call.call_id = llm_attempt.call_id "
        "GROUP BY llm_attempt.run_id, llm_call.call_id IS NULL, llm_call.model, "
        "llm_call.requested_provider, llm_attempt.metadata_header, llm_attempt.served_provider"
    )
    assert statement.compile(dialect=postgresql.dialect()).params == {}


PIN_AB = {"only": ["Baidu", "Relace"], "allow_fallbacks": True}


def test_a_pin_in_force_is_verified_against_k_and_against_only():
    """
    ``COUNT(DISTINCT served_provider) <= k``, and the set a subset of ``only``
    (#7 §5). ``only``'s order and its other keys do not split a group: the
    partition is on its contents (#7 §3).
    """
    rows = [
        (RUN_A, False, "deepseek-v4-flash-0731", PIN_AB, "injected", "Baidu", 6),
        (RUN_A, False, "deepseek-v4-flash-0731",
         {"only": ["Relace", "Baidu"]}, "caller_enabled", "Relace", 2),
    ]

    variance = reads.shape_provider_variance(rows)

    assert variance.groups == {
        (RUN_A, "deepseek-v4-flash-0731", ("Baidu", "Relace")): reads.VarianceGroup(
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
        (RUN_A, False, "m", {"only": ["baidu"]}, "injected", "Baidu", 1),
        (RUN_A, False, "m", {"only": ["baidu"]}, "injected", "Venice", 1),
    ]

    group = reads.shape_provider_variance(rows).groups[(RUN_A, "m", ("baidu",))]

    assert group == reads.VarianceGroup(
        served_providers=("Baidu", "Venice"),
        n_attempts=2,
        k=1,
        within_k=False,
        subset_of_only=False,
    )


def test_unconstrained_routing_reports_its_spread_with_no_k_to_hold_it_to():
    rows = [
        (RUN_B, False, "m", {"require_parameters": True}, "injected", "Baidu", 3),
        (RUN_B, False, "m", {"require_parameters": True}, "injected", "Relace", 1),
    ]

    group = reads.shape_provider_variance(rows).groups[(RUN_B, "m", None)]

    assert group == reads.VarianceGroup(
        served_providers=("Baidu", "Relace"),
        n_attempts=4,
        k=None,
        within_k=None,
        subset_of_only=None,
    )


def test_every_excluded_attempt_is_counted_once_under_its_first_ground():
    """
    Four grounds, in order: no call to reach the model through, unknown regime,
    headerless, no served provider. The ``absent`` row has no served provider
    either and is counted only as headerless. One attempt is read, and the
    other 2 + 4 + 16 + 16 are all accounted for.
    """
    rows = [
        (RUN_A, False, "m", PIN_AB, "injected", "Baidu", 1),
        (RUN_A, True, None, None, "injected", "Baidu", 2),
        (RUN_A, False, "m", None, "injected", "Baidu", 4),
        (RUN_A, False, "m", PIN_AB, "absent", None, 8),
        (RUN_A, False, "m", PIN_AB, "caller_other", "Baidu", 8),
        (RUN_A, False, "m", PIN_AB, "injected", None, 16),
    ]

    variance = reads.shape_provider_variance(rows)

    assert variance.n_unattributed == 2
    assert variance.n_unknown_regime == 4
    assert variance.n_headerless == 16
    assert variance.n_no_served_provider == 16
    assert sum(g.n_attempts for g in variance.groups.values()) == 1


def test_an_unreadable_only_is_an_unknown_regime_and_never_split_into_letters():
    """
    ``set("Baidu")`` is five one-letter providers. A routing request whose
    ``only`` is not a list of strings, or which is not an object at all, does
    not say what the call asked for, so it is an unknown regime.
    """
    rows = [
        (RUN_A, False, "m", {"only": "Baidu"}, "injected", "Baidu", 1),
        (RUN_A, False, "m", {"only": [3]}, "injected", "Baidu", 2),
        (RUN_A, False, "m", ["only"], "injected", "Baidu", 4),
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
        "llm_call.requested_provider, llm_attempt.enriched_at IS NULL AS unswept, "
        "llm_attempt.routing_chain, count(*) AS n \n"
        "FROM llm_attempt LEFT OUTER JOIN llm_call ON llm_call.call_id = llm_attempt.call_id "
        "GROUP BY llm_call.call_id IS NULL, llm_call.model, llm_call.requested_provider, "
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
        (False, MINIMAX, ORGANIC, False, [entry("Parasail", 429), entry("Venice", 200)], 3),
        (False, MINIMAX, ORGANIC, False,
         [entry("Parasail", 429), entry("Venice", 429), entry("CoreWeave", 200)], 2),
        (False, MINIMAX, ORGANIC, False, [entry("CoreWeave", 200)], 5),
    ]

    read = reads.shape_joint_refusal(
        rows, candidate_sets={MINIMAX: [{"Parasail", "Venice"}, {"Parasail"}]}
    )

    assert read.groups == {
        (MINIMAX, None, ("Parasail", "Venice")): reads.RefusalCount(
            n_covering=5, n_joint_refusal=2, n_not_covering=5
        ),
        (MINIMAX, None, ("Parasail",)): reads.RefusalCount(
            n_covering=5, n_joint_refusal=5, n_not_covering=5
        ),
    }


def test_a_provider_that_also_answered_in_the_same_chain_did_not_refuse():
    """Refused means every one of its tries in the chain was a 429."""
    rows = [
        (False, MINIMAX, ORGANIC, False, [entry("Venice", 429), entry("Venice", 200)], 1),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups[(MINIMAX, None, ("Venice",))] == reads.RefusalCount(
        n_covering=1, n_joint_refusal=0, n_not_covering=0
    )


def test_a_provider_refused_only_if_every_one_of_its_tries_was_a_429():
    """
    Not the last try's status: a 503 then a 429 from one provider is a provider
    that failed once without refusing, so it did not refuse every time.
    """
    rows = [
        (False, MINIMAX, ORGANIC, False,
         [entry("Venice", 503), entry("Venice", 429), entry("Baidu", 200)], 1),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups[(MINIMAX, None, ("Venice",))] == reads.RefusalCount(
        n_covering=1, n_joint_refusal=0, n_not_covering=0
    )


def test_a_5xx_is_not_a_refusal():
    rows = [(False, MINIMAX, ORGANIC, False, [entry("Venice", 503), entry("Baidu", 200)], 1)]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups[(MINIMAX, None, ("Venice",))].n_joint_refusal == 0


def test_forced_and_organic_chains_are_never_pooled():
    """Partitioned on ``only``'s contents, as the variance read is."""
    forced = {"only": ["Venice"], "allow_fallbacks": False, "require_parameters": True}
    rows = [
        (False, MINIMAX, ORGANIC, False, [entry("Venice", 429), entry("Baidu", 200)], 1),
        (False, MINIMAX, forced, False, [entry("Venice", 200)], 4),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups == {
        (MINIMAX, None, ("Venice",)): reads.RefusalCount(
            n_covering=1, n_joint_refusal=1, n_not_covering=0
        ),
        (MINIMAX, ("Venice",), ("Venice",)): reads.RefusalCount(
            n_covering=4, n_joint_refusal=0, n_not_covering=0
        ),
    }


def test_every_attempt_without_a_readable_chain_is_counted_once_under_its_first_ground():
    """
    Five grounds, in order: no call, unknown regime, not yet swept, swept with
    no chain, and a chain whose grammar is not ``provider_responses[]``'s. The
    joint-refusal number is entirely a function of reading the chain correctly
    (#7 §5), so a chain that cannot be read is counted, never guessed at.
    """
    rows = [
        (True, None, None, False, [entry("Venice", 429)], 1),
        (False, MINIMAX, None, False, [entry("Venice", 429)], 2),
        (False, MINIMAX, ORGANIC, True, None, 4),
        (False, MINIMAX, ORGANIC, False, None, 8),
        (False, MINIMAX, ORGANIC, False, [], 16),
        (False, MINIMAX, ORGANIC, False, "Parasail:429 -> Venice:200", 32),
        (False, MINIMAX, ORGANIC, False, [{"provider_name": "Venice"}], 64),
    ]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read == reads.JointRefusal(
        groups={},
        n_unattributed=1,
        n_unknown_regime=2,
        n_unswept=4,
        n_no_chain=24,
        n_unreadable_chain=96,
    )


def test_a_chain_under_an_unreadable_only_is_an_unknown_regime():
    rows = [(False, MINIMAX, {"only": "Venice"}, False, [entry("Venice", 429)], 1)]

    read = reads.shape_joint_refusal(rows, candidate_sets={MINIMAX: [{"Venice"}]})

    assert read.groups == {}
    assert read.n_unknown_regime == 1


def test_a_model_with_no_candidate_set_named_yields_no_group():
    rows = [(False, MINIMAX, ORGANIC, False, [entry("Venice", 429)], 1)]

    assert reads.shape_joint_refusal(rows, candidate_sets={}).groups == {}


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
    with pytest.raises(ValueError, match="not a string"):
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


@pytest.fixture(params=[SyncCallLog, AsyncCallLog], ids=["sync", "async"])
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
    is_async = flavour is AsyncCallLog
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
    assert LEDGER.attempted == 0


@pytest.mark.parametrize("method, kwargs", READ_METHODS)
def test_a_failed_read_is_none_and_counted_never_raised_or_empty(
    flavour, enabled, monkeypatch, method, kwargs
):
    """
    A zero bypass count must mean *nothing bypassed*, never *the database was
    down* (#7 §7). So a failed read returns ``None``, which no shaped result
    is, and counts itself in ``LEDGER``.
    """
    def explode():
        raise OSError("connection refused")

    monkeypatch.setattr(engine_module, "get_sync_engine", explode)
    monkeypatch.setattr(engine_module, "get_async_engine", explode)

    assert resolve(getattr(flavour(), method)(**kwargs)) is None
    assert LEDGER.failed == 1


def test_a_read_executes_its_statement_and_returns_the_shaped_rows(
    flavour, enabled, monkeypatch
):
    connection = answering(monkeypatch, flavour, [[(200, 0, 3), (None, 1, 1)]])

    floor = resolve(flavour().identity_floor())

    assert floor == reads.IdentityFloor(by_status={}, n_identified=3, n_no_response=1)
    assert len(connection.executed) == 1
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


def test_an_empty_candidate_set_raises_to_the_caller_before_any_query(flavour, enabled):
    """A caller's bug, raised where it was made, not absorbed as a failed read."""
    with pytest.raises(ValueError, match="empty candidate set"):
        resolve(flavour().joint_refusal(candidate_sets={MINIMAX: [()]}))
    assert LEDGER.attempted == 0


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
    answering(monkeypatch, flavour, [[(False, MINIMAX, ORGANIC, False, [entry("Venice", 429)], 1)]])

    read = resolve(flavour().joint_refusal(
        candidate_sets={MINIMAX: (members for members in [{"Venice"}])}
    ))

    assert read.groups == {
        (MINIMAX, None, ("Venice",)): reads.RefusalCount(
            n_covering=1, n_joint_refusal=1, n_not_covering=0
        )
    }
