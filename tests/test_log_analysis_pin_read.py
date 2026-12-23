"""
The pin read, the positive control, the acceptable set and failure rate against
difficulty (#430). Nothing here connects to a database. The pinned case
fixtures are real git trees, built in a throwaway directory while this module
is imported and read back through ``load_pinned_cases``, because the loader is
the only constructor of ``PinnedCases`` and only a real tree attests its text
(#444). So the suite runs ``git``, and a loader defect breaks its collection.
That costs every collection of this module, ``-k`` runs that select none of
it included: ``PINNED``, ``LONG_PINNED`` and ``QUOTES`` make 222 ``git``
calls at import (``init``, ``add`` and ``write-tree`` per tree, then the
loader's ``cat-file -t``, ``ls-tree`` and a ``cat-file`` per file of 40, 165
and 2), measured at 0.50-0.51 s CPU, children included, over six builds on
2026-12-02 (#483 round 1, N3). Building them lazily would move that cost to
the first test that reads them, and every full run reaches one: the shared
``declaration()`` defaults to ``PINNED``, and a ``parametrize`` reads it at
collection, so only a ``-k`` run that selects none of this module would gain.

Seam 2 of #427, as for the descriptive reads: **the statement** is compiled
against the Postgres dialect and asserted as literal SQL, and **the shaping** is
a pure function run over literal row tuples.

**No tolerance is a free-standing constant here.** Every numeral the
pre-registration fixes, α, a tolerance, an n, a table entry, enters a test
through :func:`registered`, which asserts that the phrase carrying it is in
``docs/eval-reports/2026-09-05-provider-acceptance-pre-registration.md``
verbatim. So a numeral here is a literal *read from* the pre-registration, and
an amendment that moves it turns the test red instead of leaving a stale copy
green. The code under test takes every one of them as a parameter.

**Two exceptions, by design.** ``EQUALITIES``, the binding rule's equality
case (#442), is reachable only off the registered numerals, so its tolerances
and α's are free-standing exact literals, and they are not the
pre-registration's. Every test that needs the equality case reads it from
there. And the floats ``0.1`` and ``0.05`` in the tests of the float refusal
are written to be refused, never compared against. No other test writes a
free-standing tolerance or α.
"""
from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import logging
import re
import subprocess
import tempfile
import threading
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy.dialects import postgresql

from src.call_log import engine as engine_module
from src.call_log.repos import LEDGER, reset_ledger
from src.log_analysis import pin_read as pr
from src.log_analysis.queries import AsyncLogAnalysis, SyncLogAnalysis
from src.eval import pinned as pinned_module
from src.eval.pinned import PinnedCase, PinnedCases

PREREGISTRATION = (
    Path(__file__).resolve().parent.parent
    / "docs/eval-reports/2026-09-05-provider-acceptance-pre-registration.md"
).read_text(encoding="utf-8")


def registered(phrase: str, numeral: str) -> Fraction:
    """
    ``numeral`` as an exact number, after asserting that the pre-registration
    carries ``phrase`` verbatim and that ``phrase`` carries ``numeral``.

    A percentage is read as a fraction of one, so ``"10%"`` is ``1/10``.
    """
    assert phrase in PREREGISTRATION, f"not in the pre-registration: {phrase!r}"
    assert numeral in phrase, f"{numeral!r} is not in {phrase!r}"
    if numeral.endswith("%"):
        return Fraction(numeral[:-1]) / 100
    return Fraction(numeral)


def cites(phrase: str) -> None:
    """Assert that the pre-registration carries ``phrase`` verbatim."""
    assert phrase in PREREGISTRATION, f"not in the pre-registration: {phrase!r}"


def sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


# The registered numerals every test below reads. Each is a literal from the
# pre-registration, found there by `registered`.
ALPHA = registered("with α = 0.05", "0.05")
TEN = registered("**Tolerance: 10%**", "10%")
FIVE = registered("`expected_panel_size`; otherwise 5%.", "5%")


# --------------------------------------------------------------------------
# The statistics, read from the registered tables
# --------------------------------------------------------------------------


# Every n the registered tables give, as (row, numeral, tolerance, m, j): the
# Bonferroni amendment's table (j = 0, by m) and the re-test reserve
# amendment's (by j, at m = 1 and m = 29), whose j = 0 row repeats the first
# table's m = 1 and m = 29 rows and is read here as written, not deduplicated.
# 26 entries. The re-test rows are read at α/(m·2ʲ), not α/m (#413).
REGISTERED_N = [
    ("| 1 | 29 | 59 |", "29", TEN, 1, 0),
    ("| 1 | 29 | 59 |", "59", FIVE, 1, 0),
    ("| 2 | 36 | 72 |", "36", TEN, 2, 0),
    ("| 2 | 36 | 72 |", "72", FIVE, 2, 0),
    ("| 12 | 53 | 107 |", "53", TEN, 12, 0),
    ("| 12 | 53 | 107 |", "107", FIVE, 12, 0),
    ("| 15 | 55 | 112 |", "55", TEN, 15, 0),
    ("| 15 | 55 | 112 |", "112", FIVE, 15, 0),
    ("| 29 | 61 | 125 |", "61", TEN, 29, 0),
    ("| 29 | 61 | 125 |", "125", FIVE, 29, 0),
    ("| 0 (first test) | 29 | 61 | 59 | 125 |", "29", TEN, 1, 0),
    ("| 0 (first test) | 29 | 61 | 59 | 125 |", "61", TEN, 29, 0),
    ("| 0 (first test) | 29 | 61 | 59 | 125 |", "59", FIVE, 1, 0),
    ("| 0 (first test) | 29 | 61 | 59 | 125 |", "125", FIVE, 29, 0),
    ("| 1 | 36 | 67 | 72 | 138 |", "36", TEN, 1, 1),
    ("| 1 | 36 | 67 | 72 | 138 |", "67", TEN, 29, 1),
    ("| 1 | 36 | 67 | 72 | 138 |", "72", FIVE, 1, 1),
    ("| 1 | 36 | 67 | 72 | 138 |", "138", FIVE, 29, 1),
    ("| 2 | 42 | 74 | 86 | 152 |", "42", TEN, 1, 2),
    ("| 2 | 42 | 74 | 86 | 152 |", "74", TEN, 29, 2),
    ("| 2 | 42 | 74 | 86 | 152 |", "86", FIVE, 1, 2),
    ("| 2 | 42 | 74 | 86 | 152 |", "152", FIVE, 29, 2),
    ("| 3 | 49 | 81 | 99 | 165 |", "49", TEN, 1, 3),
    ("| 3 | 49 | 81 | 99 | 165 |", "81", TEN, 29, 3),
    ("| 3 | 49 | 81 | 99 | 165 |", "99", FIVE, 1, 3),
    ("| 3 | 49 | 81 | 99 | 165 |", "165", FIVE, 29, 3),
]


@pytest.mark.parametrize("row, numeral, tolerance, m, j", REGISTERED_N)
def test_the_binding_n_is_the_registered_tables_n(row, numeral, tolerance, m, j):
    expected = registered(row, numeral)

    assert pr.binding_n(tolerance, pr.level(ALPHA, m=m, j=j)) == expected


def test_the_share_bound_clears_on_no_non_served_attempt_and_not_on_one():
    """
    The share-level amendment's k* table at α/29: zero non-served attempts of
    61 clears 10% (9.91%), one of 62 does not (13.09%), and the same at 125 and
    5%. The decision is exact, so these two rows are the whole k* = 1 claim.
    """
    cites("| 0 | 9.91% | yes | 4.96% | yes |")
    cites("| 1 | 13.09% | no | 6.64% | no |")
    sixty_one = registered("| 29 | 61 | 125 |", "61")
    one_two_five = registered("| 29 | 61 | 125 |", "125")
    level = pr.level(ALPHA, m=29, j=0)

    assert pr.bound_below(0, int(sixty_one), TEN, level) is True
    assert pr.bound_below(1, int(sixty_one) + 1, TEN, level) is False
    assert pr.bound_below(0, int(one_two_five), FIVE, level) is True
    assert pr.bound_below(1, int(one_two_five) + 1, FIVE, level) is False


def test_k_star_is_one_at_both_tolerances_for_m_29():
    registered("So k\\* is 1 in both columns", "1")
    level = pr.level(ALPHA, m=29, j=0)

    assert pr.k_star(61, TEN, level) == 1
    assert pr.k_star(125, FIVE, level) == 1


def test_the_printed_bound_agrees_with_the_registered_table():
    """Printed only; the decision never reads it. To the table's 2 decimals."""
    registered("| 0 | 9.91% | yes | 4.96% | yes |", "9.91%")
    registered("| 1 | 13.09% | no | 6.64% | no |", "13.09%")
    level = pr.level(ALPHA, m=29, j=0)

    assert round(pr.upper_bound(0, 61, level) * 100, 2) == 9.91
    assert round(pr.upper_bound(1, 62, level) * 100, 2) == 13.09


def test_rule_out_is_two_consecutive_failures_at_either_tolerance():
    """
    Rule-out is the uncorrected 95% lower bound read from the other end, and
    the registered consequence is 2 consecutive failures at both branches.
    Derived from the bound here, not restated.
    """
    registered("**Rule-out:** lower bound above tolerance → **2 consecutive failures**", "2")

    assert pr.rule_out_run(TEN, ALPHA) == 2
    assert pr.rule_out_run(FIVE, ALPHA) == 2


def test_an_inexact_tolerance_is_refused():
    with pytest.raises(ValueError, match="Fraction"):
        pr.binding_n(0.1, pr.level(ALPHA, m=1, j=0))


# --------------------------------------------------------------------------
# The pin read: fixtures
# --------------------------------------------------------------------------



MODEL = "minimax-m3"
CHANNEL = "function_calling"
VENICE = "Venice"
PARASAIL = "Parasail"
PERMA = "minimax/minimax-m3-20260801"
NEW_PERMA = "minimax/minimax-m3-20261101"
RUN = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
# Three commits, in this order on one line of history.
BEFORE = "1" * 40
CAUSE = "2" * 40
AFTER = "3" * 40
HISTORY = [BEFORE, CAUSE, AFTER]


def ancestry(ancestor: str, descendant: str) -> bool:
    return HISTORY.index(ancestor) <= HISTORY.index(descendant)


def pinned_tree(quotes: dict[str, str]) -> PinnedCases:
    """
    ``quotes``, keyed by case id, committed to a throwaway git tree and read
    back through :func:`src.eval.pinned.load_pinned_cases`.

    The loader is the only constructor of ``PinnedCases`` (#444), so a fixture
    is a real tree whose hash attests its text. Each case id is
    ``gdpr_art<N>_case<i>`` and an article's positions run 1, 2, … in the
    order given, because that is the only way a tree can name it; a set of ids
    no tree can hold is refused here rather than built.
    """
    articles: dict[str, list[str]] = {}
    for case_id, quote in quotes.items():
        match = re.fullmatch(r"gdpr_art(\d+)_case(\d+)", case_id)
        if match is None:
            raise ValueError(f"{case_id!r} is not gdpr_art<N>_case<i>, so no tree names it")
        number, position = match.groups()
        articles.setdefault(number, []).append(quote)
        assert int(position) == len(articles[number]), f"no tree holds {case_id} as given"
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory)
        for number, article_quotes in articles.items():
            cases = [{"question": "q", "answer": "a", "supporting_quote": q} for q in article_quotes]
            (repo / f"article_{number}_test_cases.json").write_text(
                json.dumps({"article_number": number, "test_cases": cases}), encoding="utf-8"
            )
        for args in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        tree = subprocess.run(
            ["git", "write-tree"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()
        loaded = pinned_module.load_pinned_cases(tree, repo=repo)
    # Held to what it was given (#483 round 1, N2): a tree missing files, as
    # under a git `core.excludesFile` that ignores *.json (#484), reads back
    # fewer cases, and every test built on it would fail without naming why.
    # The message counts each way it can differ, so the hint about ignored
    # files is offered only beside a missing case (#483 round 2).
    read_back = {c: v.supporting_quote for c, v in loaded.cases.items()}
    missing = quotes.keys() - read_back.keys()
    assert read_back == quotes, (
        f"pinned_tree read tree {tree} back unlike what it committed: "
        f"{len(missing)} of {len(quotes)} cases missing"
        + (" (is git ignoring the files it wrote?)" if missing else "")
        + f", {len(read_back.keys() - quotes.keys())} extra, "
        f"{sum(read_back[c] != q for c, q in quotes.items() if c in read_back)} with other text"
    )
    return loaded


def pinned_cases_built_by_hand_for_a_test(case_ids: tuple[str, ...]) -> PinnedCases:
    """
    A ``PinnedCases`` no tree holds, past the loader's guard. **Test-only**,
    and used only where :func:`pinned_tree` cannot reach: a set of ids whose
    positions skip, as a registered draw's do. It reaches for the loader's
    private sentinel, which the guard does not try to stop (#444).
    """
    return PinnedCases(
        tree="f" * 40,
        cases=MappingProxyType({c: PinnedCase(c, "q", "a", "a quote") for c in case_ids}),
        _loader=pinned_module._LOADER,
    )


CASES = tuple(f"gdpr_art{i}_case1" for i in range(1, 41))
PINNED = pinned_tree({c: "a quote" for c in CASES})
# The digest a declaration carries for CASES: its ids joined with "\n" and no
# trailing newline, as the pre-registration takes its own. A literal, taken
# outside Python with `printf '%s' "$(printf 'gdpr_art%s_case1\n' $(seq 1 40))"
# | sha256sum`, so a mistake in the code's formula cannot be shared here; the
# formula itself is pinned against a registered digest below.
CASES_SHA256 = "3514b8848430f43104f66cf07dd920abf63178c0d8e54a1b808dcea842b720f6"
# The same over CASES[:10], `seq 1 10`.
CASES_10_SHA256 = "a67ddc05bce2971cf5b0ec7066691b4d432b8740e174758e08f63fb7d603f1b2"
# The largest n the registered tables give (t = 5%, m = 29, j = 3), and a case
# list and tree that long, so a declaration at every registered n can be
# validated without the stop rule refusing it. Its digest is a literal taken as
# CASES_SHA256's was, over `seq 1 165`.
LONGEST_N = int(registered("| 3 | 49 | 81 | 99 | 165 |", "165"))
LONG_CASES = tuple(f"gdpr_art{i}_case1" for i in range(1, LONGEST_N + 1))
LONG_PINNED = pinned_tree({c: "a quote" for c in LONG_CASES})
LONG_CASES_SHA256 = "07b45f773930bc8cede773e972627d6c21380f095b72ec83dac526f58c13f1c7"
# m = 1 at 10%: the registered n.
N = int(registered("| 1 | 29 | 59 |", "29"))
FORCED_PIN = {"only": [VENICE], "allow_fallbacks": False, "require_parameters": True}
ORGANIC = {"require_parameters": True}
POOL = {
    "model": PERMA,
    "total": 2,
    "available": [
        {"provider": VENICE, "model": PERMA, "selected": True},
        {"provider": PARASAIL, "model": PERMA, "selected": False},
    ],
}
T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)

# The statement's column order, written out, so the fixtures cannot follow the
# code if the code reorders.
COLUMNS = (
    "attempt_id", "call_id", "run_id", "commit_sha", "seq", "started_at",
    "channel", "case_id", "status", "llm_server", "requested_provider",
    "outer_deadline_declared", "outer_deadline_seconds", "metadata_header",
    "served_provider", "http_status", "error_type", "endpoints",
    "routing_chain", "requested_slug", "model_alias", "system_fingerprint",
)
_tick = itertools.count()


def chain(*tries: tuple[str, int]) -> list[dict]:
    return [
        {"provider_name": p, "status": s, "model_permaslug": PERMA, "endpoint_id": f"ep-{p}"}
        for p, s in tries
    ]


def attempt(**fields) -> tuple:
    """One attempt row: by default a clean, served, forced attempt on the cell."""
    i = next(_tick)
    row = {
        "attempt_id": uuid.UUID(int=i + 1),
        "call_id": uuid.UUID(int=10**6 + i),
        "run_id": RUN,
        "commit_sha": BEFORE,
        "seq": 1,
        "started_at": T0 + timedelta(seconds=i),
        "channel": CHANNEL,
        "case_id": None,
        "status": "OK",
        "llm_server": "openrouter",
        "requested_provider": FORCED_PIN,
        "outer_deadline_declared": True,
        "outer_deadline_seconds": None,
        "metadata_header": "injected",
        "served_provider": VENICE,
        "http_status": 200,
        "error_type": None,
        "endpoints": POOL,
        "routing_chain": chain((VENICE, 200)),
        "requested_slug": "minimax/minimax-m3",
        "model_alias": "minimax/minimax-m3",
        "system_fingerprint": None,
    }
    unknown = set(fields) - set(row)
    assert not unknown, unknown
    row.update(fields)
    return tuple(row[c] for c in COLUMNS)


def cell(count: int = N, start: int = 0, **fields) -> list[tuple]:
    """``count`` attempts on the case list's cases from position ``start``."""
    return [attempt(case_id=CASES[i], **fields) for i in range(start, start + count)]


def unserved(**fields) -> tuple:
    values = dict(
        served_provider=None, http_status=None, error_type="httpx.ReadTimeout",
        status="TRANSPORT_PROBLEM", endpoints=None, routing_chain=None,
    )
    values.update(fields)
    return attempt(**values)


def declaration(**fields) -> pr.PinDeclaration:
    values = dict(
        model=MODEL, channel=CHANNEL, provider=VENICE, tolerance=TEN, alpha=ALPHA,
        m=1, j=0, n=N, case_list=CASES, case_list_sha256=CASES_SHA256, cases=PINNED,
        re_test_cause=None, re_test_permaslug=None, causes=(), after_organic_rule_in=False,
    )
    values.update(fields)
    return pr.PinDeclaration(**values)


def read(rows, bypass=(), orphans=(), *, regime=pr.Regime.FORCED, **fields) -> pr.PinRead:
    return pr.shape_pin_read(
        rows, bypass, orphans, declaration=declaration(**fields), regime=regime, ancestry=ancestry
    )


ALL_HOLD = pr.Admissibility(
    regime_uniform=True, no_unknown_regime=True, bypass_clean=True, n_declared=True,
    cases_match=True, invariants_passed=True, deadline_uniform=True, header_carried=True,
    commits_known=True, orphan_clean=True,
)


def holding_all_but(name: str) -> pr.Admissibility:
    values = {field: True for field in pr.Admissibility.__dataclass_fields__}
    values[name] = False
    return pr.Admissibility(**values)


# --------------------------------------------------------------------------
# The pin read: statements
# --------------------------------------------------------------------------


def test_the_pin_read_reads_every_attempt_of_the_model_in_scope_in_time_order():
    statement = pr.pin_read_attempts(MODEL, [RUN])

    assert sql(statement) == (
        "SELECT llm_attempt.attempt_id, llm_attempt.call_id, llm_attempt.run_id, "
        "llm_run.commit_sha, llm_attempt.seq, llm_attempt.started_at, llm_call.channel, "
        "llm_call.case_id, llm_call.status, llm_call.llm_server, llm_call.requested_provider, "
        "llm_call.outer_deadline_declared, llm_call.outer_deadline_seconds, "
        "llm_attempt.metadata_header, llm_attempt.served_provider, llm_attempt.http_status, "
        "llm_attempt.error_type, llm_attempt.endpoints, llm_attempt.routing_chain, "
        "llm_attempt.requested_slug, llm_attempt.model_alias, llm_attempt.system_fingerprint \n"
        "FROM llm_attempt JOIN llm_call ON llm_call.call_id = llm_attempt.call_id "
        "LEFT OUTER JOIN llm_run ON llm_run.run_id = llm_attempt.run_id \n"
        "WHERE llm_call.model = %(model_1)s::VARCHAR "
        "AND llm_attempt.run_id IN (__[POSTCOMPILE_run_id_1]) "
        "ORDER BY llm_attempt.started_at, llm_attempt.seq, llm_attempt.attempt_id"
    )
    params = statement.compile(dialect=postgresql.dialect()).params
    assert params == {"model_1": MODEL, "run_id_1": [RUN]}


def test_the_scope_bypass_counts_unwrapped_attempts_by_run_and_slug():
    statement = pr.scope_bypass([RUN])

    assert sql(statement) == (
        "SELECT llm_attempt.run_id, llm_attempt.requested_slug, count(*) AS n \n"
        "FROM llm_attempt \n"
        "WHERE llm_attempt.call_id IS NULL AND llm_attempt.run_id IN (__[POSTCOMPILE_run_id_1]) "
        "GROUP BY llm_attempt.run_id, llm_attempt.requested_slug "
        "ORDER BY llm_attempt.run_id, llm_attempt.requested_slug"
    )


def test_the_scope_orphans_count_attempts_that_name_a_call_with_no_row_by_run_and_slug():
    """
    An orphan names a call that is not there: ``call_id`` set, no ``llm_call``
    row to match (departure 3a, #474). Scope-wide and not filtered by model,
    because an orphan has no ``llm_call.model`` to filter on.
    """
    statement = pr.scope_orphans([RUN])

    assert sql(statement) == (
        "SELECT llm_attempt.run_id, llm_attempt.requested_slug, count(*) AS n \n"
        "FROM llm_attempt LEFT OUTER JOIN llm_call ON llm_call.call_id = llm_attempt.call_id \n"
        "WHERE llm_attempt.call_id IS NOT NULL AND llm_call.call_id IS NULL "
        "AND llm_attempt.run_id IN (__[POSTCOMPILE_run_id_1]) "
        "GROUP BY llm_attempt.run_id, llm_attempt.requested_slug "
        "ORDER BY llm_attempt.run_id, llm_attempt.requested_slug"
    )
    params = statement.compile(dialect=postgresql.dialect()).params
    assert params == {"run_id_1": [RUN]}


# --------------------------------------------------------------------------
# The pin read: a pass, and the pass declined one predicate at a time
# --------------------------------------------------------------------------


def test_a_clean_forced_cell_at_its_declared_n_is_a_member():
    result = read(cell())

    assert result.outcome is pr.Outcome.MEMBER
    assert result.passed is True
    assert result.admissibility == ALL_HOLD
    assert (result.bypass, result.orphans) == ({}, {})
    assert (result.rate, result.n, result.n_unknown_regime) == (Fraction(0), 29, 0)
    assert result.cell == (MODEL, CHANNEL, VENICE)
    assert result.level == Fraction(1, 20)
    assert result.share == pr.Share(
        non_served=0, attempts=29, buckets={}, below_tolerance=True, bound=result.share.bound
    )
    assert result.label == "member"


def test_a_pass_is_declined_when_only_the_regime_is_not_uniform():
    """An organic attempt Venice served, in the same scope as its forced acquisition."""
    rows = cell() + [attempt(requested_provider=ORGANIC, case_id=CASES[0])]

    result = read(rows)

    assert result.outcome is pr.Outcome.MEMBER
    assert result.admissibility == holding_all_but("regime_uniform")
    assert result.n_other_regime == 1
    assert result.passed is False
    assert result.label == "member; pass declined: regime_uniform"


def test_a_config_pin_naming_the_cell_touches_it_though_another_provider_served_it():
    """
    The branch of ``touches_cell`` that reads ``only`` was driven by no test
    (#476, M11). A config pin of two providers names Venice, and Parasail
    served it: neither the served nor a pinned provider is the cell's, so only
    the membership test in ``only`` can place it in the cell's scope.
    """
    config_pin = {"only": [PARASAIL, VENICE]}
    rows = cell() + [attempt(requested_provider=config_pin, served_provider=PARASAIL, case_id=CASES[0])]

    result = read(rows)

    assert result.admissibility == holding_all_but("regime_uniform")
    assert result.n_other_regime == 1
    assert result.passed is False


def test_a_config_pin_not_naming_the_cell_does_not_touch_it():
    """The other side of the same branch: a pin Venice is not in leaves the pass standing."""
    config_pin = {"only": [PARASAIL, "Baidu"]}
    rows = cell() + [attempt(requested_provider=config_pin, served_provider=PARASAIL, case_id=CASES[0])]

    result = read(rows)

    assert result.admissibility == ALL_HOLD
    assert result.n_other_regime == 0
    assert result.passed is True


def test_a_pass_is_declined_when_only_an_unknown_regime_is_present():
    """
    A request whose ``only`` is a string. A null request would not do: it is a
    call that sent no ``provider`` object, which is another routing (ADR 0009).
    """
    unreadable = {"only": VENICE}
    rows = cell() + [attempt(requested_provider=unreadable, served_provider=None, endpoints=None, routing_chain=None)]

    result = read(rows)

    assert result.admissibility == holding_all_but("no_unknown_regime")
    assert result.n_unknown_regime == 1
    assert result.passed is False


def test_a_pass_is_declined_by_an_empty_only_until_openrouter_is_observed():
    """
    What OpenRouter does with ``only: []`` is not observed, so the attempt is
    an unknown regime and not another condition. The trade: one such call
    makes this pin read inadmissible, and every other pin read of its family,
    since the unknown regime is counted family-wide; an observed probe could
    relax that, and none is filed (#439, decision 2).
    """
    rows = cell() + [attempt(requested_provider={"only": []}, served_provider=None, endpoints=None, routing_chain=None)]

    result = read(rows)

    assert result.admissibility == holding_all_but("no_unknown_regime")
    assert result.n_unknown_regime == 1
    assert result.n_other_regime == 0
    assert result.passed is False


def test_a_pass_is_declined_when_only_the_bypass_state_is_not_clean():
    result = read(cell(), [(RUN, "minimax/minimax-m3", 1)])

    assert result.admissibility == holding_all_but("bypass_clean")
    assert result.bypass == {(RUN, "minimax/minimax-m3"): 1}
    assert result.passed is False
    assert result.orphans == {}


def test_a_pass_is_declined_when_only_an_attempt_in_scope_names_a_call_with_no_row():
    """
    An orphan (#474): its call write failed, so the read cannot say what the
    attempt was, and it blocks rather than guess, as a failed run write does
    under ``commits_known``. It is not a bypass, and ``bypass`` does not count it.

    The trade: the rows cannot tell a call write that failed from one that has
    not landed yet, so an orphan in a run still in flight blocks as well. Read
    after the run finishes.
    """
    result = read(cell(), orphans=[(RUN, "minimax/minimax-m3", 1)])

    assert result.admissibility == holding_all_but("orphan_clean")
    assert result.admissibility.failing == ("orphan_clean",)
    assert result.orphans == {(RUN, "minimax/minimax-m3"): 1}
    assert result.bypass == {}
    assert result.outcome is pr.Outcome.MEMBER
    assert result.passed is False


def test_orphans_are_reported_by_run_and_slug_each_as_its_own_count():
    """A slug the socket could not parse is ``None``, a key like any other."""
    other = uuid.UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")

    result = read(cell(), orphans=[(RUN, "minimax/minimax-m3", 2), (RUN, None, 1), (other, "minimax/minimax-m3", 3)])

    assert result.orphans == {(RUN, "minimax/minimax-m3"): 2, (RUN, None): 1, (other, "minimax/minimax-m3"): 3}
    assert result.admissibility.orphan_clean is False


def test_a_pass_with_a_bypass_and_an_orphan_fails_both_predicates_apart():
    result = read(cell(), [(RUN, "minimax/minimax-m3", 1)], [(RUN, "minimax/minimax-m3", 4)])

    assert result.admissibility.failing == ("bypass_clean", "orphan_clean")
    assert result.bypass == {(RUN, "minimax/minimax-m3"): 1}
    assert result.orphans == {(RUN, "minimax/minimax-m3"): 4}


def test_a_pass_is_declined_when_only_a_forced_cell_went_past_its_declared_n():
    """R3 reads at n; a pinned run that went on is the cell extended."""
    rows = cell(N + 1)

    result = read(rows)

    assert result.outcome is pr.Outcome.MEMBER
    assert result.n == 29
    assert result.n_after_rule_in_point == 1
    assert result.admissibility == holding_all_but("n_declared")
    assert result.passed is False


def test_a_pass_is_declined_when_only_the_cases_do_not_match_the_case_list():
    """Position 30 answered in place of position 29: the 29 are not the list's first 29."""
    rows = cell(N - 1) + [attempt(case_id=CASES[N])]

    result = read(rows)

    assert result.admissibility == holding_all_but("cases_match")
    assert result.passed is False


def test_a_pass_is_declined_when_only_a_case_is_answered_twice():
    rows = cell(N - 1) + [attempt(case_id=CASES[0])]

    result = read(rows)

    assert result.admissibility == holding_all_but("cases_match")


def test_a_pass_is_declined_when_only_the_planted_pin_disagrees_with_who_served():
    """§6 check 1, read over the family's pinned rows: a pin on Parasail Venice served."""
    stray = attempt(requested_provider={"only": [PARASAIL], "allow_fallbacks": False})

    result = read(cell() + [stray])

    assert result.admissibility == holding_all_but("invariants_passed")
    assert result.invariants == pr.Invariants(
        pin=pr.Invariant.FAILED, n_pin_checked=30, n_pin_disagree=1,
        chain=pr.Invariant.NOT_RUN, n_chain_checked=0, n_chain_disagree=0, n_chain_unchecked=0,
    )
    assert result.passed is False


def test_the_chain_check_runs_only_after_the_pin_check_passes_and_can_fail_alone():
    """§6 check 2: served_provider against its own chain's terminal element."""
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], routing_chain=chain((VENICE, 429), (PARASAIL, 200)))]

    result = read(rows)

    assert result.invariants == pr.Invariants(
        pin=pr.Invariant.PASSED, n_pin_checked=29, n_pin_disagree=0,
        chain=pr.Invariant.FAILED, n_chain_checked=29, n_chain_disagree=1, n_chain_unchecked=0,
    )
    assert result.admissibility == holding_all_but("invariants_passed")


def test_a_counted_attempt_with_no_chain_leaves_the_second_check_not_run():
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], routing_chain=None)]

    result = read(rows)

    assert result.invariants.chain is pr.Invariant.NOT_RUN
    assert result.invariants.n_chain_unchecked == 1
    assert result.passed is False


def test_an_organic_read_with_no_planted_pin_in_scope_has_not_run_its_first_check():
    result = read(cell(requested_provider=ORGANIC), regime=pr.Regime.ORGANIC)

    assert result.invariants.pin is pr.Invariant.NOT_RUN
    assert result.invariants.chain is pr.Invariant.NOT_RUN


def test_a_pass_is_declined_when_only_the_deadline_is_not_uniform():
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], outer_deadline_seconds=120.0)]

    result = read(rows)

    assert result.admissibility == holding_all_but("deadline_uniform")


def test_an_undeclared_deadline_is_not_read_as_no_deadline():
    """Every attempt undeclared is one value, and still not uniform: undeclared is not *none* (#385)."""
    result = read(cell(outer_deadline_declared=False))

    assert result.admissibility == holding_all_but("deadline_uniform")


def test_a_pass_is_declined_when_only_one_attempt_was_headerless():
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], metadata_header="caller_other")]

    result = read(rows)

    assert result.admissibility == holding_all_but("header_carried")


# --------------------------------------------------------------------------
# The pin read: regime
# --------------------------------------------------------------------------


def test_the_shaping_refuses_a_call_without_a_regime():
    with pytest.raises(TypeError, match="regime"):
        pr.shape_pin_read(cell(), (), (), declaration=declaration(), ancestry=ancestry)


@pytest.mark.parametrize("regime", [None, "forced", "both"])
def test_a_regime_that_is_not_a_member_is_refused(regime):
    with pytest.raises(ValueError, match="regime must be"):
        read(cell(), regime=regime)


def test_forced_and_organic_rows_never_pool():
    """
    20 forced plus 9 organic is not n = 29 (§2). Each read counts its own
    regime's rows only, and each sees the other's as non-uniform.
    """
    rows = cell(20) + cell(9, start=20, requested_provider=ORGANIC)

    forced = read(rows)
    organic = read(rows, regime=pr.Regime.ORGANIC)

    assert (forced.n, forced.outcome) == (20, pr.Outcome.INCOMPLETE)
    assert forced.n_other_regime == 9
    assert (organic.n, organic.outcome) == (9, pr.Outcome.INCOMPLETE)
    assert organic.n_other_regime == 20


@pytest.mark.parametrize(
    "routing",
    [
        {"only": [VENICE, PARASAIL], "allow_fallbacks": True},
        {"only": [VENICE], "allow_fallbacks": True},
        {"only": [VENICE]},
        {"only": [VENICE, PARASAIL], "allow_fallbacks": False},
    ],
    ids=["config-pin", "one-provider-with-fallbacks", "fallbacks-unstated", "two-without-fallbacks"],
)
def test_the_regime_is_read_off_only_s_contents_not_the_key_s_presence(routing):
    """
    The key is present in every one of these, and none is a measurement pin
    or organic routing. Each is another condition, counted, and never pooled
    into either regime's n.
    """
    rows = cell(requested_provider=routing)

    forced = read(rows)
    organic = read(rows, regime=pr.Regime.ORGANIC)

    assert forced.n == organic.n == 0
    assert forced.n_other_regime == organic.n_other_regime == 29
    assert forced.n_unknown_regime == organic.n_unknown_regime == 0


@pytest.mark.parametrize(
    "routing",
    [
        "only Venice",
        {"only": "Venice"},
        {"only": [3]},
        {"only": [], "allow_fallbacks": False},
        {"only": []},
    ],
    ids=["not-an-object", "string-only", "non-string-member", "empty-only", "empty-only-alone"],
)
def test_an_unreadable_routing_request_is_an_unknown_regime(routing):
    """
    An empty ``only`` is here, not among the other conditions, because what
    OpenRouter does with it is not observed; a probe could relax that (#439).
    """
    result = read(cell(requested_provider=routing))

    assert result.n_unknown_regime == 29
    assert result.n_other_regime == 0
    assert result.n == 0


def test_a_call_that_sent_no_provider_object_is_another_routing_not_organic():
    """
    SQL NULL is a call that sent no ``provider`` object, since the recorder is
    the column's only writer and copies ``model_args["provider"]``, so it did
    not send ``require_parameters``. #439 read it as organic; ADR 0009 reverses
    that (#473). Beside 29 organic calls, its 5 are not in the organic cell's
    n, are another routing, and are not an unknown regime.
    """
    rows = cell(requested_provider=ORGANIC) + cell(5, requested_provider=None)

    organic = read(rows, regime=pr.Regime.ORGANIC)

    assert (organic.n, organic.n_unknown_regime, organic.n_other_regime) == (29, 0, 5)
    assert organic.admissibility.regime_uniform is False


def test_another_routing_that_never_touched_the_cell_is_not_counted_against_it():
    """
    A null request names no ``only``, so it touches a cell only by being
    served there. Served by Parasail, it is not Venice's cell's concern.
    """
    rows = cell(requested_provider=ORGANIC) + cell(3, requested_provider=None, served_provider=PARASAIL)

    organic = read(rows, regime=pr.Regime.ORGANIC)

    assert (organic.n, organic.n_unknown_regime, organic.n_other_regime) == (29, 0, 0)


def test_a_pin_sent_to_another_server_touches_no_cell_by_naming_it():
    """
    No server but OpenRouter applies the ``provider`` object, so a pin sent to
    one was never in force, as provider variance reads it (ADR 0009). Served
    by Parasail, it is not Venice's cell's concern, whatever ``only`` named.
    """
    to_groq = {"only": [VENICE], "allow_fallbacks": False}
    rows = cell(requested_provider=ORGANIC) + cell(
        3, llm_server="groq", requested_provider=to_groq, served_provider=PARASAIL
    )

    organic = read(rows, regime=pr.Regime.ORGANIC)

    assert (organic.n, organic.n_unknown_regime, organic.n_other_regime) == (29, 0, 0)


UNPLACED = [
    ({}, None),
    (None, None),
    (ORGANIC, "groq"),
    ({"only": [VENICE], "allow_fallbacks": False}, "groq"),
]
UNPLACED_IDS = ["empty", "null", "organic-on-groq", "pin-on-groq"]


def unplaced(routing, server) -> list[tuple]:
    """Ten unserved attempts of another routing with no ``only`` in force."""
    fields = {"requested_provider": routing}
    if server is not None:
        fields["llm_server"] = server
    return [unserved(**fields) for _ in range(10)]


@pytest.mark.parametrize("routing, server", UNPLACED, ids=UNPLACED_IDS)
def test_an_unserved_attempt_of_another_routing_with_no_only_in_force_is_counted_by_an_organic_read(
    routing, server
):
    """
    Served nowhere and naming no ``only`` in force, it cannot be placed, so it
    touches every cell of its family (#536 round 1, F1). Before #473 a null or
    ``{}`` one was organic and in the share's A; it is not pooled now, and it
    is not dropped either: it is another routing, and it declines the pass.
    """
    rows = unplaced(routing, server) + cell(requested_provider=ORGANIC)

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert (result.n, result.n_unknown_regime, result.n_other_regime) == (29, 0, 10)
    assert result.admissibility.regime_uniform is False
    assert (result.share.non_served, result.share.attempts) == (0, 29)
    assert result.non_served == {}


@pytest.mark.parametrize("routing, server", UNPLACED, ids=UNPLACED_IDS)
def test_an_unserved_attempt_of_another_routing_with_no_only_in_force_declines_a_forced_pass(
    routing, server
):
    """
    The same attempt touches a forced cell too. Before #473 a pin sent to groq
    was read as forced and stopped this cell early; with it dropped from every
    count the cell read as a passed member (#536 round 1). The trade: a null or
    ``{}`` one, which was organic and touched no forced cell, now declines one.
    """
    rows = unplaced(routing, server) + cell()

    result = read(rows)

    assert result.outcome is pr.Outcome.MEMBER
    assert result.admissibility == holding_all_but("regime_uniform")
    assert result.n_other_regime == 10
    assert result.passed is False


def test_an_unserved_attempt_whose_only_in_force_leaves_the_cell_out_does_not_touch_it():
    """Placed by its ``only``: Venice is not in it, so neither read counts it."""
    rows = [unserved(requested_provider={"only": [PARASAIL, "Baidu"]})]

    organic = read(rows + cell(requested_provider=ORGANIC), regime=pr.Regime.ORGANIC)
    forced = read(rows + cell())

    assert (organic.n_other_regime, organic.admissibility.regime_uniform) == (0, True)
    assert (forced.n_other_regime, forced.admissibility) == (0, ALL_HOLD)


def test_an_unserved_organic_attempt_does_not_touch_a_forced_cell():
    """
    Unchanged by #473: the forced read's A is its own pin's, and an unserved
    organic attempt is the organic read's, in its A family-wide.
    """
    rows = [unserved(requested_provider=ORGANIC) for _ in range(10)] + cell()

    result = read(rows)

    assert (result.n_other_regime, result.admissibility) == (0, ALL_HOLD)
    assert result.passed is True


def test_null_routing_alone_never_reaches_an_organic_cell():
    """SQL NULL is another routing, never organic (ADR 0009)."""
    organic = read(cell(requested_provider=None), regime=pr.Regime.ORGANIC)
    forced = read(cell(requested_provider=None))

    assert (organic.n, organic.n_unknown_regime, organic.n_other_regime) == (0, 0, 29)
    assert (forced.n, forced.n_unknown_regime, forced.n_other_regime) == (0, 0, 29)


@pytest.mark.parametrize(
    "routing",
    [
        {},
        {"only": None},
        {"require_parameters": False},
        {"sort": "price"},
        {"require_parameters": True, "only": None},
        {"require_parameters": True, "order": [VENICE]},
        {"require_parameters": True, "ignore": [PARASAIL]},
        {"require_parameters": True, "quantizations": ["fp8"]},
    ],
    ids=["empty", "only-null", "no-require", "sort", "only-null-beside", "order", "ignore", "quantizations"],
)
def test_organic_is_the_one_closed_request_and_every_other_shape_is_another_routing(routing):
    """Organic is ``{"require_parameters": true}`` and nothing else (ADR 0009)."""
    result = read(cell(requested_provider=routing), regime=pr.Regime.ORGANIC)

    assert (result.n, result.n_unknown_regime, result.n_other_regime) == (0, 0, 29)


def test_the_organic_request_on_another_server_is_counted_in_no_organic_cell():
    """No server but OpenRouter applies the ``provider`` object (ADR 0009, #473 (c))."""
    rows = cell(requested_provider=ORGANIC) + cell(4, requested_provider=ORGANIC, llm_server="groq")

    organic = read(rows, regime=pr.Regime.ORGANIC)

    assert (organic.n, organic.n_unknown_regime, organic.n_other_regime) == (29, 0, 4)


def test_a_forced_pin_on_another_server_is_not_a_forced_pin():
    """Whatever the request holds, another server's call is another routing."""
    result = read(cell(llm_server="groq"))

    assert (result.n, result.n_unknown_regime, result.n_other_regime) == (0, 0, 29)


def test_attempts_on_another_channel_are_another_cell():
    """R-e: a channel change makes new cells; those rows are not this cell's."""
    result = read(cell(channel="json_schema"))

    assert result.n == 0
    assert result.outcome is pr.Outcome.INCOMPLETE


# --------------------------------------------------------------------------
# The pin read: outcomes, each distinct
# --------------------------------------------------------------------------


def test_one_failure_at_n_29_fails_rule_in_without_ruling_out():
    """R3 at the declared n: one failure of 29 is not below 10% at α. R4: failed."""
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], status="STRUCTURE_PROBLEM")]

    result = read(rows)

    assert result.outcome is pr.Outcome.FAILED
    assert (result.rate, result.n, result.n_failed) == (Fraction(1, 29), 29, 1)
    assert result.rule_out is None
    assert result.passed is False


def test_two_consecutive_failures_rule_a_cell_out_at_any_n():
    """R5: peeks are unrestricted, and the rule-out records its n and bound."""
    rows = cell(3) + cell(2, start=3, status="STRUCTURE_PROBLEM")

    result = read(rows)

    assert result.outcome is pr.Outcome.RULED_OUT
    assert (result.rule_out.n, result.rule_out.run) == (5, 2)
    assert result.label == "ruled out"


def test_two_failures_that_are_not_consecutive_do_not_rule_out():
    rows = cell(1, status="STRUCTURE_PROBLEM") + cell(1, start=1) + cell(1, start=2, status="STRUCTURE_PROBLEM")

    result = read(rows)

    assert result.rule_out is None
    assert result.outcome is pr.Outcome.INCOMPLETE


def test_a_structure_failure_is_charged_to_its_calls_last_attempt_only():
    """
    Attribution (#7): the call's first attempt got no response and its second
    was served and did not coerce. One failure, on the attempt that served,
    and the no-response attempt is in no rate's denominator.
    """
    call = uuid.UUID(int=9_000_001)
    retried = [
        unserved(call_id=call, seq=1, requested_provider=ORGANIC, status="STRUCTURE_PROBLEM"),
        attempt(call_id=call, seq=2, case_id=CASES[N - 1], requested_provider=ORGANIC, status="STRUCTURE_PROBLEM"),
    ]
    rows = cell(N - 1, requested_provider=ORGANIC) + retried

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert (result.n, result.n_failed) == (29, 1)
    assert result.share.non_served == 1
    assert result.share.buckets == {"no_response": 1}


def test_a_transport_failure_is_charged_to_the_attempt_that_served_it():
    """
    Transport attributes per attempt, never per call (#7): a served 502 and
    then a clean 200 on the same call are one failure and one clean attempt,
    though the call ended OK.
    """
    call = uuid.UUID(int=9_000_002)
    rows = cell(N - 2, requested_provider=ORGANIC) + [
        attempt(call_id=call, seq=1, case_id=CASES[N - 2], requested_provider=ORGANIC, http_status=502),
        attempt(call_id=call, seq=2, case_id=CASES[N - 2], requested_provider=ORGANIC),
    ]

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert (result.n, result.n_failed) == (29, 1)


def test_a_served_attempt_that_raised_is_a_failure():
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], error_type="httpx.RemoteProtocolError")]

    assert read(rows).n_failed == 1


def test_a_cell_whose_rows_carry_two_permaslugs_is_mixed_and_not_failed():
    """The mixed-cell amendment: not evaluated, so neither a pass nor a failure."""
    moved = dict(POOL, model=NEW_PERMA)
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], endpoints=moved)]

    result = read(rows)

    assert result.outcome is pr.Outcome.MIXED
    assert result.mixed_permaslugs == (PERMA, NEW_PERMA)
    assert result.passed is False
    assert result.label == "mixed"


def test_a_mix_found_before_n_ends_the_acquisition_as_mixed():
    rows = cell(5) + [attempt(case_id=CASES[5], endpoints=dict(POOL, model=NEW_PERMA))]

    assert read(rows).outcome is pr.Outcome.MIXED


def test_the_chains_permaslug_is_read_when_none_is_hoisted():
    unhoisted = {k: v for k, v in POOL.items() if k != "model"}
    moved_chain = [dict(chain((VENICE, 200))[0], model_permaslug=NEW_PERMA)]
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], endpoints=unhoisted, routing_chain=moved_chain)]

    assert read(rows).mixed_permaslugs == (PERMA, NEW_PERMA)


def test_a_null_permaslug_is_counted_and_never_makes_a_mix():
    """It counts toward n and toward failures; the mix is read over values only."""
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], endpoints=None, routing_chain=None)]

    result = read(rows)

    assert result.outcome is pr.Outcome.MEMBER
    assert result.n == 29
    assert result.identity.permaslugs[None].count == 1
    assert result.identity.permaslugs[PERMA].count == 28


def test_rule_out_stays_open_on_mixed_rows():
    moved = dict(POOL, model=NEW_PERMA)
    rows = cell(3) + cell(2, start=3, endpoints=moved, status="STRUCTURE_PROBLEM")

    assert read(rows).outcome is pr.Outcome.RULED_OUT


def test_a_pass_a_later_recorded_cause_reaches_reads_lapsed_by_that_cause():
    """The lapsed-pass amendment: the pass stands as a result and licenses nothing."""
    result = read(cell(), causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.LAPSED
    assert result.lapse == pr.Lapse(cause=CAUSE, permaslug=None)
    assert result.passed is False
    assert result.label == f"passed, lapsed by cause `{CAUSE}`"


def test_a_cause_that_reaches_another_cell_does_not_lapse_this_one():
    result = read(cell(), causes=(pr.Cause(sha=CAUSE, reaches=frozenset({(CHANNEL, PARASAIL)})),))

    assert result.outcome is pr.Outcome.MEMBER


def test_a_cause_declared_for_this_cell_lapses_it():
    result = read(cell(), causes=(pr.Cause(sha=CAUSE, reaches=frozenset({(CHANNEL, VENICE)})),))

    assert result.outcome is pr.Outcome.LAPSED


def test_a_cause_recorded_before_the_acquisition_began_does_not_lapse_it():
    result = read(cell(commit_sha=AFTER), causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.MEMBER


def test_a_cause_recorded_during_the_acquisition_ends_it():
    """Before R3 evaluated, so its slot passes on unspent (the lapsed-pass amendment)."""
    rows = cell(10) + cell(N - 10, start=10, commit_sha=AFTER)

    result = read(rows, causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.ENDED_BY_CAUSE
    assert result.ended_by == CAUSE
    assert result.label == f"ended by cause `{CAUSE}`"


def test_a_cause_after_an_incomplete_acquisition_ends_it():
    result = read(cell(10), causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.ENDED_BY_CAUSE


def test_a_permaslug_seen_on_the_model_after_a_pass_is_a_detected_cause():
    """
    The read checks every row of the model, on any channel, not only the
    counted rows. A detected change has no commit yet.
    """
    later = attempt(channel="json_schema", requested_provider=ORGANIC, endpoints=dict(POOL, model=NEW_PERMA))

    result = read(cell() + [later])

    assert result.outcome is pr.Outcome.LAPSED
    assert result.lapse == pr.Lapse(cause=None, permaslug=NEW_PERMA)
    assert result.label == f"passed, lapsed by a detected permaslug `{NEW_PERMA}`"


def test_a_permaslug_seen_before_the_acquisition_began_is_not_a_detected_cause():
    earlier = attempt(channel="json_schema", requested_provider=ORGANIC, endpoints=dict(POOL, model=NEW_PERMA))

    assert read([earlier] + cell()).outcome is pr.Outcome.MEMBER


def test_a_forced_run_stops_at_its_first_non_served_attempt_at_m_1():
    """
    The share-timing amendment's early stop, at k* computed from the
    declaration: the run reads *no-response unresolved* and R3 is not evaluated.
    """
    rows = cell(3) + [unserved()] + cell(N - 3, start=3)

    result = read(rows)

    assert result.outcome is pr.Outcome.NO_RESPONSE_UNRESOLVED
    assert result.share.non_served == 1
    assert result.share.attempts == 4
    assert result.share.below_tolerance is False
    assert result.share.buckets == {"no_response": 1}
    assert result.n == 3
    assert result.label == "no-response unresolved"


def test_a_non_served_attempt_after_the_rule_in_point_is_not_read():
    """The share is read once, at the rule-in point, never again on later rows."""
    result = read(cell() + [unserved()])

    assert result.outcome is pr.Outcome.MEMBER
    assert result.share.non_served == 0


def test_r_g_buckets_split_a_share_by_status():
    rows = (
        cell(N - 1, requested_provider=ORGANIC)
        + [unserved(requested_provider=ORGANIC, http_status=429)]
        + [unserved(requested_provider=ORGANIC, http_status=503)]
        + [unserved(requested_provider=ORGANIC)]
        + cell(1, start=N - 1, requested_provider=ORGANIC)
    )

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.share.buckets == {"4xx": 1, "5xx": 1, "no_response": 1}
    assert (result.share.non_served, result.share.attempts) == (3, 32)


def test_an_organic_rule_in_licenses_nothing_and_its_share_is_printed():
    """
    The forced-membership amendment: every organic rule-in reads *organic
    rule-in, not a member*, whatever its share, and the share is A / (s_X + A)
    over every non-served organic attempt on the (model, channel).
    """
    rows = (
        [unserved(requested_provider=ORGANIC)]
        + cell(N - 1, requested_provider=ORGANIC)
        + [unserved(requested_provider=ORGANIC)]
        + cell(1, start=N - 1, requested_provider=ORGANIC)
        + [unserved(requested_provider=ORGANIC)]
    )

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.ORGANIC_RULE_IN
    assert (result.share.non_served, result.share.attempts) == (2, 31)
    assert result.passed is False
    assert result.label == "organic rule-in, not a member"


def test_an_organic_attempt_another_provider_served_is_not_in_the_share():
    """Other providers' clean attempts are not in s_X, so they cannot dilute it."""
    rows = cell(N, requested_provider=ORGANIC) + cell(5, requested_provider=ORGANIC, served_provider=PARASAIL)
    rows.sort(key=lambda row: row[5])

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert (result.share.non_served, result.share.attempts) == (0, 29)


def test_a_provider_never_offered_is_not_in_pool_and_undefined():
    """R-b as amended: undefined, never 0/n."""
    only_parasail = {"model": PERMA, "available": [{"provider": PARASAIL, "model": PERMA, "selected": True}]}
    rows = cell(5, requested_provider=ORGANIC, served_provider=PARASAIL, endpoints=only_parasail)

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.NOT_IN_POOL
    assert (result.rate, result.n) == (None, 0)
    assert result.pool.exposure == 0


def test_a_provider_offered_and_never_served_is_offered_not_served():
    rows = cell(5, requested_provider=ORGANIC, served_provider=PARASAIL)

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.OFFERED_NOT_SERVED
    assert result.pool.exposure == 5
    assert result.rate is None


ONLY_VENICE = {"model": PERMA, "available": [{"provider": VENICE, "model": PERMA, "selected": True}]}


def test_a_one_provider_pool_reads_no_alternative_observed_and_keeps_its_rate():
    """R-d: the cell stays in, its rate is reported, and the read recommends nothing."""
    result = read(cell(requested_provider=ORGANIC, endpoints=ONLY_VENICE), regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.ORGANIC_RULE_IN
    assert result.pool == pr.Pool(providers=(VENICE,), n_pools=29, exposure=29, n_unread=0)
    assert result.pool.no_alternative_observed is True
    assert (result.rate, result.n) == (Fraction(0), 29)
    assert result.label == "organic rule-in, not a member; no alternative observed"


def test_a_pinned_pool_is_not_an_observed_alternative_or_its_absence():
    """
    R-d reads the pools the router chose from. A pool under a measurement pin
    is shaped by our own ``only``, so a forced-only scope has observed none.
    """
    result = read(cell(endpoints=ONLY_VENICE))

    assert result.pool == pr.Pool(providers=(), n_pools=0, exposure=29, n_unread=0)
    assert result.pool.no_alternative_observed is False
    assert result.label == "member"


def test_a_second_provider_in_one_pool_is_an_alternative_observed():
    rows = cell(N - 1, requested_provider=ORGANIC, endpoints=ONLY_VENICE) + [
        attempt(case_id=CASES[N - 1], requested_provider=ORGANIC)
    ]

    assert read(rows, regime=pr.Regime.ORGANIC).pool.no_alternative_observed is False


def test_two_endpoints_of_one_provider_are_one_provider():
    """R-d counts providers and not endpoints, as Grok's 2 endpoints and 1 provider show."""
    twice = {
        "model": PERMA,
        "available": [
            {"provider": VENICE, "model": PERMA, "selected": True},
            {"provider": VENICE, "model": PERMA, "selected": False},
        ],
    }

    rows = cell(requested_provider=ORGANIC, endpoints=twice)

    assert read(rows, regime=pr.Regime.ORGANIC).pool.providers == (VENICE,)


# --------------------------------------------------------------------------
# The pin read: re-tests and the reserve
# --------------------------------------------------------------------------


def test_a_re_test_counts_only_rows_descending_from_its_cause_at_the_reserve_level():
    """
    R-i and the re-test reserve: the first extra evaluation reads at α/(m·2),
    so its declared n is the j = 1 row's, and rows before the cause are never
    pooled with it.
    """
    n_retest = int(registered("| 1 | 36 | 67 | 72 | 138 |", "36"))
    rows = cell(5, commit_sha=BEFORE) + cell(n_retest, commit_sha=AFTER)

    result = read(rows, j=1, n=n_retest, re_test_cause=CAUSE, causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.MEMBER
    assert result.n == 36
    assert result.n_before_cause == 5
    assert result.level == Fraction(1, 40)
    assert result.passed is True


def test_a_forced_re_test_stops_early_at_k_star_read_at_its_own_level():
    """
    The early stop at a re-test's level, α/(m·2ʲ) (#480). At j = 3, m = 1 and
    n = 49, k* is 1 at that level and 2 at α/m, the reading the re-test share
    amendment rejected. Read at α/m the run does not stop at its one
    non-served attempt: it goes on to n and reads MEMBER, on a share that does
    not clear.

    j = 3 because at the registered n for m = 1, k* is 1 at both levels for
    j = 1 and j = 2, so a fixture there passes under either reading.

    The non-served attempt comes after 46 served ones so that the share's
    level is driven too: 1 of 47 clears t at α/m and does not at α/(m·2³).
    After 3 served, 1 of 4 clears at neither level.
    """
    rejected_reading = "k\\* is 2 from j = 3 at m = 1 (n = 49 at 10%, 99 at"
    j = int(registered(rejected_reading, "3"))
    n = int(registered("| 3 | 49 | 81 | 99 | 165 |", "49"))
    rows = (
        [attempt(case_id=case, commit_sha=AFTER) for case in LONG_CASES[:46]]
        + [unserved(commit_sha=AFTER)]
        + [attempt(case_id=case, commit_sha=AFTER) for case in LONG_CASES[46:n]]
    )
    assert len(rows) == 50  # 49 served, so a run that does not stop reaches n

    result = read(
        rows, m=1, j=j, n=n, tolerance=TEN,
        case_list=LONG_CASES, case_list_sha256=LONG_CASES_SHA256, cases=LONG_PINNED,
        re_test_cause=CAUSE, causes=(pr.Cause(sha=CAUSE, reaches=None),),
    )

    assert result.outcome is pr.Outcome.NO_RESPONSE_UNRESOLVED
    assert result.share.non_served == 1
    assert result.share.attempts == 47
    assert result.share.below_tolerance is False
    assert result.n == 46
    assert result.level == Fraction(1, 160)


def test_a_pass_is_declined_when_only_a_re_test_row_has_no_commit():
    """
    A run with no commit cannot be placed against the cause. It is not counted
    in the re-test, it is not called *before the cause* either, and the pass
    is declined on ``commits_known`` (#441 round 1, W2).
    """
    rows = cell(36, commit_sha=AFTER) + [attempt(case_id=CASES[0], commit_sha=None)]

    result = read(rows, j=1, n=36, re_test_cause=CAUSE, causes=())

    assert result.outcome is pr.Outcome.MEMBER
    assert result.n == 36
    assert result.n_before_cause == 0
    assert result.n_descent_unknown == 1
    assert result.n_no_commit == 1
    assert result.admissibility == holding_all_but("commits_known")
    assert result.passed is False
    assert result.label == "member; pass declined: commits_known"


def test_the_identity_print_counts_each_value_with_its_first_and_last_sighting():
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], requested_slug="minimax/minimax-m3-repointed", system_fingerprint="fp-1")]

    identity = read(rows).identity

    assert identity.requested_slugs["minimax/minimax-m3"].count == 28
    assert identity.requested_slugs["minimax/minimax-m3-repointed"].count == 1
    assert identity.system_fingerprints == ("fp-1",)
    assert identity.n_endpoint_ids == 1
    first = identity.model_aliases["minimax/minimax-m3"]
    assert first.count == 29
    assert first.first < first.last


# --------------------------------------------------------------------------
# The pin read: declarations refused before any query
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields, message",
    [
        ({"tolerance": 0.1}, "Fraction"),
        ({"alpha": 0.05}, "Fraction"),
        ({"n": N + 1}, "binding rule"),
        ({"n": N - 1}, "binding rule"),
        ({"m": 0}, "m must be"),
        ({"j": -1}, "j must be"),
        ({"case_list": CASES[:-1]}, "pinned tree"),
        ({"case_list": CASES + (CASES[0],)}, "twice"),
        ({"case_list": "gdpr_art1_case1"}, "sequence of case ids"),
        ({"cases": dict(PINNED.cases)}, "pinned tree"),
        ({"re_test_cause": "abc"}, "40 hex"),
        ({"causes": ("2" * 40,)}, "not a Cause"),
        ({"causes": (pr.Cause(sha="2" * 7, reaches=None),)}, "40 hex"),
        ({"provider": None}, "provider is not a string"),
    ],
)
def test_a_malformed_declaration_is_refused(fields, message):
    with pytest.raises(ValueError, match=message):
        pr.validate_declaration(declaration(**fields))


def test_a_declared_n_beyond_the_case_list_is_the_stop_rule():
    short = pinned_tree({c: "a quote" for c in CASES[:10]})

    with pytest.raises(ValueError, match="stop rule"):
        pr.validate_declaration(declaration(
            case_list=CASES[:10],
            case_list_sha256=CASES_10_SHA256,
            cases=short,
        ))


# The binding rule's equality case (#442). Deliberately **not** registered
# numerals: the pre-registration argues that (1 − t)ⁿ never equals the level at
# its own, so the case is reachable only through the parameters, and these are
# written as literals to reach it. Each lands (1 − t)ⁿ exactly on α/(m·2ʲ), and
# each tells one input of the level, or t and n, apart from the first: a
# refusal that read its level without the reserve slot, without m, read α for
# the level, or read a fixed t, accepts at least one of them (#479 round 1, W1).
EQUALITIES = [
    # t 1/2, level α = 1/4: (1/2)² = 1/4, n 2.
    pytest.param(dict(tolerance=Fraction(1, 2), alpha=Fraction(1, 4), m=1, j=0, n=2), id="j0-m1"),
    # The reserve slot: α/2¹ = 1/4, so the level is 1/4 only if j is read.
    pytest.param(dict(tolerance=Fraction(1, 2), alpha=Fraction(1, 2), m=1, j=1, n=2), id="j1"),
    # m: α/2 = 1/4, so the level is 1/4 only if m is read.
    pytest.param(dict(tolerance=Fraction(1, 2), alpha=Fraction(1, 2), m=2, j=0, n=2), id="m2"),
    # Another t and another n: (3/4)³ = 27/64. t is below 1/2, so a refusal
    # that read t = 1/2 in its place, (1/2)³ = 8/64, would accept it.
    pytest.param(dict(tolerance=Fraction(1, 4), alpha=Fraction(27, 64), m=1, j=0, n=3), id="t1/4-n3"),
]


@pytest.mark.parametrize("numerals", EQUALITIES)
def test_a_declared_n_at_the_binding_rules_equality_is_refused(numerals):
    """
    Accepted before #442, and then zero failures at n read FAILED: k* was 0,
    so the early stop could never fire. A declaration no outcome can pass, at
    numerals where no other n is admissible either.
    """
    with pytest.raises(
        ValueError,
        match=(
            r"is the binding rule's equality case: .*so zero failures at n do not clear "
            r"rule-in and no outcome can pass\. No declared n is admissible at this "
            r"tolerance, alpha, m and j, since every other n is off the binding rule: "
            r"the way out is numerals off equality, which is an amendment, not a different n$"
        ),
    ):
        pr.validate_declaration(declaration(**numerals))


@pytest.mark.parametrize("regime", [pr.Regime.FORCED, pr.Regime.ORGANIC], ids=["forced", "organic"])
def test_the_walk_refuses_to_start_on_a_k_star_below_one(monkeypatch, regime):
    """
    The second check, behind the declaration's: unreachable through a
    validated declaration, so it is reached by handing the read k* = 0. At 0
    no read can rule in, in either regime, and a forced walk would also run
    with ``len(unserved) == 0`` never holding after an append, its early stop
    silently switched off. Driven in both regimes, since the reason holds in
    both (#479 round 2, W3).
    """
    monkeypatch.setattr(pr, "k_star", lambda n, tolerance, at: 0)

    def no_ancestry(ancestor, descendant):
        pytest.fail("ancestry was called before the k* refusal")

    # A row that cannot be built: refused first, or this raises TypeError.
    with pytest.raises(
        ValueError,
        match=(
            r"^k\* is 0 at n 29: zero failures at n do not clear rule-in, so no read can rule in, "
            r"and a forced run's early stop could never fire$"
        ),
    ):
        pr.shape_pin_read(
            [()], (), (), declaration=declaration(re_test_cause=CAUSE), regime=regime,
            ancestry=no_ancestry,
        )


@pytest.mark.parametrize("row, numeral, tolerance, m, j", REGISTERED_N)
def test_a_declaration_at_every_registered_n_is_accepted(row, numeral, tolerance, m, j):
    """
    The equality refusal never fires at a registered n: the pre-registration's
    *"Equality never occurs"*, held through :func:`validate_declaration` at
    every n its tables register, so #442 refuses no declaration accepted
    before it at a registered value.
    """
    cites("Equality never occurs")
    n = int(registered(row, numeral))

    accepted = pr.validate_declaration(declaration(
        tolerance=tolerance, m=m, j=j, n=n,
        case_list=LONG_CASES, case_list_sha256=LONG_CASES_SHA256, cases=LONG_PINNED,
    ))

    assert (accepted.tolerance, accepted.m, accepted.j, accepted.n) == (tolerance, m, j, n)


# --------------------------------------------------------------------------
# The positive control (§7, §8)
# --------------------------------------------------------------------------

CORE = "CoreWeave"
PLANTED = [attempt(requested_provider={"only": [VENICE], "allow_fallbacks": False})]


def organic(provider: str, count: int, **fields) -> list[tuple]:
    values = dict(requested_provider=ORGANIC, served_provider=provider, routing_chain=chain((provider, 200)))
    values.update(fields)
    return [attempt(**values) for _ in range(count)]


def control(rows, comparisons=(VENICE, CORE)):
    return pr.shape_positive_control(rows, channel=CHANNEL, reference=PARASAIL, comparisons=comparisons)


def test_the_control_agrees_when_the_reference_is_worse_than_every_comparison():
    rows = PLANTED + organic(PARASAIL, 2, status="STRUCTURE_PROBLEM") + organic(PARASAIL, 2) + organic(VENICE, 4) + organic(CORE, 3) + organic(CORE, 1, status="STRUCTURE_PROBLEM")

    result = control(rows)

    assert result.outcome is pr.ControlOutcome.AGREES
    assert result.rates == {PARASAIL: (2, 4), VENICE: (0, 4), CORE: (1, 4)}


@pytest.mark.parametrize("equal, better", [(CORE, VENICE), (VENICE, CORE)], ids=["the-last", "the-first"])
def test_the_control_disagrees_when_the_reference_is_not_worse_than_one_comparison(equal, better):
    """Rank and direction only: equal rates are not *worse*, whichever comparison is the equal one."""
    rows = PLANTED + organic(PARASAIL, 1, status="STRUCTURE_PROBLEM") + organic(PARASAIL, 3) + organic(better, 4) + organic(equal, 1, status="STRUCTURE_PROBLEM") + organic(equal, 3)

    assert control(rows).outcome is pr.ControlOutcome.DISAGREES


def test_the_control_is_not_run_when_organic_routing_never_reaches_the_reference():
    """§8: an outcome distinct from failed, never retried until Parasail shows up."""
    rows = PLANTED + organic(VENICE, 4) + organic(CORE, 4)

    result = control(rows)

    assert result.outcome is pr.ControlOutcome.NOT_RUN
    assert result.outcome is not pr.ControlOutcome.DISAGREES
    assert result.unserved == (PARASAIL,)
    assert result.outcome.value == "not run"


def test_the_control_is_not_run_when_organic_routing_never_reaches_a_comparison():
    """*Not run* is any named provider's absence, not only the reference's."""
    result = control(PLANTED + organic(PARASAIL, 4, status="STRUCTURE_PROBLEM") + organic(VENICE, 4))

    assert result.outcome is pr.ControlOutcome.NOT_RUN
    assert result.unserved == (CORE,)


def test_forced_rows_on_the_reference_do_not_run_an_organic_control():
    """§7: the acquisition must be unpinned. A pin changes the condition."""
    pinned_parasail = [
        attempt(requested_provider={"only": [PARASAIL], "allow_fallbacks": False}, served_provider=PARASAIL, routing_chain=chain((PARASAIL, 200)))
    ]
    rows = PLANTED + pinned_parasail + organic(VENICE, 4) + organic(CORE, 4)

    assert control(rows).outcome is pr.ControlOutcome.NOT_RUN


def test_broken_attribution_stops_the_control_before_any_rate_is_compared():
    stray = [attempt(requested_provider={"only": [CORE], "allow_fallbacks": False})]
    rows = stray + organic(PARASAIL, 2, status="STRUCTURE_PROBLEM") + organic(VENICE, 2) + organic(CORE, 2)

    assert control(rows).outcome is pr.ControlOutcome.ATTRIBUTION_BROKEN


def test_with_no_planted_pin_the_control_is_unchecked_not_run_or_passed():
    rows = organic(PARASAIL, 2, status="STRUCTURE_PROBLEM") + organic(VENICE, 2) + organic(CORE, 2)

    assert control(rows).outcome is pr.ControlOutcome.ATTRIBUTION_UNCHECKED


def test_the_control_reads_a_call_that_sent_no_provider_object_as_another_routing():
    """
    SQL NULL is a call that sent no ``provider`` object, and so no
    ``require_parameters``: another routing, not organic (ADR 0009, which
    reverses #439's reading). Parasail's NULL rows, two of them structure
    failures, are in no rate, and are counted as another routing.
    """
    rows = (
        PLANTED
        + organic(PARASAIL, 2, status="STRUCTURE_PROBLEM", requested_provider=None)
        + organic(PARASAIL, 1, status="STRUCTURE_PROBLEM") + organic(PARASAIL, 3)
        + organic(VENICE, 4) + organic(CORE, 4)
    )

    result = control(rows)

    assert result.outcome is pr.ControlOutcome.AGREES
    assert result.rates == {PARASAIL: (1, 4), VENICE: (0, 4), CORE: (0, 4)}
    assert (result.n_unknown_regime, result.n_other_routing) == (0, 2)


def test_the_control_counts_the_organic_request_on_another_server_in_no_rate():
    """No server but OpenRouter applies the ``provider`` object (ADR 0009, #473 (c))."""
    rows = PLANTED + organic(PARASAIL, 4, llm_server="groq") + organic(VENICE, 4) + organic(CORE, 4)

    result = control(rows)

    assert result.outcome is pr.ControlOutcome.NOT_RUN
    assert result.unserved == (PARASAIL,)
    assert (result.n_unknown_regime, result.n_other_routing) == (0, 4)


def test_an_empty_only_on_the_reference_is_an_unknown_regime_and_does_not_run_the_control():
    """
    What OpenRouter does with ``only: []`` is not observed, so those rows are
    not organic. The trade: a probe could relax that (#439).
    """
    rows = PLANTED + organic(PARASAIL, 4, requested_provider={"only": []}) + organic(VENICE, 4) + organic(CORE, 4)

    result = control(rows)

    assert result.outcome is pr.ControlOutcome.NOT_RUN
    assert result.unserved == (PARASAIL,)
    assert result.n_unknown_regime == 4


# A request `reads._only_of` cannot place, so a row of an unknown regime (#439).
EMPTY_ONLY = {"only": []}
FAILED = "STRUCTURE_PROBLEM"
BAIDU = "Baidu"


def compared(parasail_failed: int) -> list[tuple]:
    """Four organic calls on each compared provider, ``parasail_failed`` of Parasail's failing."""
    return (
        organic(PARASAIL, parasail_failed, status=FAILED) + organic(PARASAIL, 4 - parasail_failed)
        + organic(VENICE, 4) + organic(CORE, 4)
    )


@pytest.mark.parametrize(
    "parasail_failed, unknown, rates, n_unknown",
    [
        pytest.param(
            2, organic(PARASAIL, 1, requested_provider=EMPTY_ONLY),
            {"Parasail": (2, 4), "Venice": (0, 4), "CoreWeave": (0, 4)}, 1,
            id="one-clean-on-the-reference",
        ),
        pytest.param(
            0, organic(PARASAIL, 1, status=FAILED, requested_provider=EMPTY_ONLY),
            {"Parasail": (0, 4), "Venice": (0, 4), "CoreWeave": (0, 4)}, 1,
            id="one-failed-on-the-reference",
        ),
        pytest.param(
            1, organic(CORE, 2, status=FAILED, requested_provider=EMPTY_ONLY),
            {"Parasail": (1, 4), "Venice": (0, 4), "CoreWeave": (0, 4)}, 2,
            id="two-failed-on-a-comparison",
        ),
        pytest.param(
            2, organic(BAIDU, 1, requested_provider=EMPTY_ONLY),
            {"Parasail": (2, 4), "Venice": (0, 4), "CoreWeave": (0, 4)}, 1,
            id="one-clean-outside-the-comparison",
        ),
    ],
)
def test_an_unknown_regime_in_the_family_withholds_the_controls_verdict(
    parasail_failed, unknown, rates, n_unknown
):
    """
    §8 as amended under #477: where the control would agree or disagree, one
    unknown-regime row in its family withholds the verdict, because the rows
    it leaves out could have decided it. The rates and the count are returned
    all the same. The last case is one side of the trade: a row served outside
    the comparison withholds it too, though it could not have changed the
    rates. The other side, a row no provider served, is in ``ROW_SHAPES``.
    """
    result = control(PLANTED + compared(parasail_failed) + unknown)

    assert result.outcome is pr.ControlOutcome.REGIME_UNKNOWN
    assert result.outcome.value == "regime unknown"
    assert result.rates == rates
    assert result.unserved == ()
    assert result.invariants == pr.Invariants(
        pin=pr.Invariant.PASSED, n_pin_checked=1, n_pin_disagree=0,
        chain=pr.Invariant.PASSED, n_chain_checked=12, n_chain_disagree=0, n_chain_unchecked=0,
    )
    assert (result.n_unknown_regime, result.n_other_routing) == (n_unknown, 0)


# Rows that agree beside an agreeing planted pin, so each case below is the
# one condition that keeps the control from its verdict.
AGREEING = compared(2)
DISAGREEING_PIN = [attempt(requested_provider={"only": [CORE], "allow_fallbacks": False})]


@pytest.mark.parametrize(
    "rows, outcome",
    [
        pytest.param(DISAGREEING_PIN + AGREEING, "attribution is broken", id="broken-pin"),
        pytest.param(
            PLANTED + AGREEING + organic(VENICE, 1, routing_chain=chain((CORE, 200))),
            "attribution is broken", id="broken-chain",
        ),
        pytest.param(AGREEING, "attribution not checked", id="no-planted-pin"),
        pytest.param(
            PLANTED + AGREEING + organic(VENICE, 1, routing_chain=None),
            "attribution not checked", id="unread-chain",
        ),
        pytest.param(
            PLANTED + organic(VENICE, 4) + organic(CORE, 4), "not run", id="reference-unserved",
        ),
    ],
)
def test_an_unknown_regime_never_replaces_an_earlier_outcome(rows, outcome):
    """
    It is read last, so it replaces only *agrees* and *disagrees* (#477). Each
    family gives the same outcome with the unknown-regime row and without it.
    """
    unknown = organic(PARASAIL, 1, requested_provider=EMPTY_ONLY)

    result = control(rows + unknown)

    assert control(rows).outcome.value == outcome
    assert result.outcome.value == outcome
    assert result.n_unknown_regime == 1


@pytest.mark.parametrize(
    "parasail_failed, outcome", [(2, "agrees in rank and direction"), (0, "does not reproduce")]
)
def test_another_routing_never_withholds_the_controls_verdict(parasail_failed, outcome):
    """A request that was read, as a different condition, decides nothing (ADR 0009)."""
    rows = (
        PLANTED
        + compared(parasail_failed)
        + organic(PARASAIL, 1, requested_provider=None)
        + organic(CORE, 1, requested_provider={"order": [CORE], "require_parameters": True})
        + organic(BAIDU, 1, llm_server="groq", requested_provider=EMPTY_ONLY)
    )

    result = control(rows)

    assert result.outcome.value == outcome
    assert (result.n_unknown_regime, result.n_other_routing) == (0, 3)


def test_an_unknown_regime_on_another_channel_leaves_the_verdict():
    """The scope is the control's ``(model, channel)`` family, not every row it is given."""
    rows = PLANTED + AGREEING + organic(PARASAIL, 1, channel="json_schema", requested_provider=EMPTY_ONLY)

    result = control(rows)

    assert result.outcome.value == "agrees in rank and direction"
    assert result.n_unknown_regime == 0


# *Any* row counts, so the rule is driven on rows of every shape, each case
# differing from a served, finished, fully recorded row in what its id names.
# With one shape only, a count that skipped the rest, such as a row no provider
# served, left the suite green (#477, PR #548 round 1, F1). A retried call is
# two rows, and each is an attempt. The fields are ``attempt``'s.
RETRIED = uuid.UUID(int=7)
UNSERVED = dict(served_provider=None, http_status=None, routing_chain=None, endpoints=None)
ROW_SHAPES = {
    "served": [{}],
    "unserved-transport": [dict(UNSERVED, status="TRANSPORT_PROBLEM", error_type="httpx.ReadTimeout")],
    # A status only a row from before #383 can hold: the read takes it as text.
    "unserved-timeout": [dict(UNSERVED, status="TIMEOUT", error_type="asyncio.exceptions.CancelledError")],
    "structure-failure": [dict(status=FAILED)],
    "retried-call": [dict(call_id=RETRIED, seq=1), dict(call_id=RETRIED, seq=2)],
    "no-commit": [dict(commit_sha=None)],
    "header-absent": [dict(metadata_header="absent")],
    "deadline-undeclared": [dict(outer_deadline_declared=False)],
}
UNKNOWN_ROWS = [
    *(
        pytest.param([dict(row, requested_provider=EMPTY_ONLY) for row in rows], id=name)
        for name, rows in ROW_SHAPES.items()
    ),
    pytest.param([dict(requested_provider="only Venice")], id="request-not-an-object"),
    pytest.param([dict(requested_provider={"only": "Venice"})], id="only-a-string"),
    pytest.param([dict(requested_provider={"only": [3]})], id="only-a-non-string-member"),
]
OTHER_ROWS = [
    *(
        pytest.param([dict(row, requested_provider=None) for row in rows], id=name)
        for name, rows in ROW_SHAPES.items()
    ),
    pytest.param([dict(requested_provider={"only": [VENICE, CORE]})], id="config-pin"),
]


@pytest.mark.parametrize("rows", UNKNOWN_ROWS)
def test_any_unknown_regime_row_withholds_the_verdict_whatever_its_shape(rows):
    """
    The trade's other side is here: a row no provider served withholds the
    verdict too, though it could not have changed the rates.
    """
    result = control(PLANTED + AGREEING + [attempt(**fields) for fields in rows])

    assert result.outcome.value == "regime unknown"
    assert result.rates == {"Parasail": (2, 4), "Venice": (0, 4), "CoreWeave": (0, 4)}
    assert (result.n_unknown_regime, result.n_other_routing) == (len(rows), 0)


@pytest.mark.parametrize("rows", OTHER_ROWS)
def test_any_other_routing_row_is_counted_whatever_its_shape(rows):
    """``n_other_routing`` decides nothing, so a row it missed would show nowhere else."""
    result = control(PLANTED + AGREEING + [attempt(**fields) for fields in rows])

    assert result.outcome.value == "agrees in rank and direction"
    assert (result.n_unknown_regime, result.n_other_routing) == (0, len(rows))


@pytest.mark.parametrize("rows", UNKNOWN_ROWS)
def test_any_unknown_regime_row_declines_a_pass_whatever_its_shape(rows):
    """The pin read's ``no_unknown_regime``, the scope the control's rule takes."""
    result = read(cell() + [attempt(**fields) for fields in rows])

    assert result.admissibility == holding_all_but("no_unknown_regime")
    assert (result.n_unknown_regime, result.n_other_regime) == (len(rows), 0)
    assert result.passed is False


@pytest.mark.parametrize("rows", UNKNOWN_ROWS)
def test_difficulty_counts_any_unknown_regime_row_whatever_its_shape(rows):
    """
    The regime is the first ground read of a recorded call, so an unserved row
    is counted here and not as *not served*. This read selects no commit,
    header or deadline, so those three shapes reach it as a served row.
    """
    shaped = [
        served(
            "gdpr_art5_case1", status=f.get("status", "OK"), seq=f.get("seq", 1), call=f.get("call_id", "new"),
            routing=f["requested_provider"], provider=f.get("served_provider", VENICE), http=f.get("http_status", 200),
        )
        for f in rows
    ]

    result = pr.shape_failure_by_difficulty(shaped, regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=words)

    assert result.points == ()
    assert (result.n_unknown_regime, result.n_other_regime, result.n_not_served) == (len(rows), 0, 0)


@pytest.mark.parametrize("comparisons", [(), (PARASAIL,), (VENICE, VENICE), "Venice"])
def test_malformed_comparisons_are_refused(comparisons):
    with pytest.raises(ValueError, match="comparisons"):
        control([], comparisons=comparisons)


# --------------------------------------------------------------------------
# The acceptable set
# --------------------------------------------------------------------------


def test_the_acceptable_set_admits_passing_cells_and_prints_the_distinct_provider_count():
    """Venice's cell passes and Parasail's fails, one read each."""
    routed = organic(PARASAIL, 1)
    on_parasail = dict(
        requested_provider={"only": [PARASAIL], "allow_fallbacks": False},
        served_provider=PARASAIL, routing_chain=chain((PARASAIL, 200)),
    )
    member = read(cell() + routed)
    failed = read(
        cell(N - 1, **on_parasail) + [attempt(case_id=CASES[N - 1], status="STRUCTURE_PROBLEM", **on_parasail)] + routed,
        provider=PARASAIL,
    )
    assert (member.outcome, failed.outcome) == (pr.Outcome.MEMBER, pr.Outcome.FAILED)

    result = pr.acceptable_set([member, failed])

    assert result == pr.AcceptableSet(family=(MODEL, CHANNEL), members=(VENICE,), max_k=2)
    assert result.no_alternative_observed is False


def test_a_one_provider_family_has_max_k_1_and_no_alternative_observed():
    result = pr.acceptable_set(
        [read(cell(requested_provider=ORGANIC, endpoints=ONLY_VENICE), regime=pr.Regime.ORGANIC)]
    )

    assert result.max_k == 1
    assert result.no_alternative_observed is True


def test_an_organic_rule_in_is_never_a_member():
    organic_read = read(cell(requested_provider=ORGANIC), regime=pr.Regime.ORGANIC)

    assert pr.acceptable_set([organic_read]).members == ()


def test_an_acceptable_set_is_one_family():
    with pytest.raises(ValueError, match="more than one"):
        pr.acceptable_set([read(cell()), read(cell(channel="json_schema"), channel="json_schema")])
    with pytest.raises(ValueError, match="at least one"):
        pr.acceptable_set([])


def test_two_reads_of_one_cell_are_refused_rather_than_listed_twice():
    """
    A slot-0 read and its re-test, both passed, listed Venice twice among the
    members (#441 round 2, W8). Which read is current is the caller's to say.
    """
    first, again = read(cell()), read(cell())
    assert first.passed and again.passed

    with pytest.raises(ValueError, match=r"more than one pin read of one cell, for provider\(s\) \['Venice'\]"):
        pr.acceptable_set([first, again])


def test_a_forced_and_an_organic_read_of_one_cell_are_two_reads_of_it():
    forced = read(cell())
    organic_read = read(cell(requested_provider=ORGANIC), regime=pr.Regime.ORGANIC)

    with pytest.raises(ValueError, match="more than one pin read of one cell"):
        pr.acceptable_set([forced, organic_read])


# --------------------------------------------------------------------------
# Failure rate against difficulty (#7 read 7)
# --------------------------------------------------------------------------


QUOTES = pinned_tree({"gdpr_art5_case1": "one two three", "gdpr_art6_case1": "one"})
# QUOTES's tree, a literal taken outside Python: the two files `pinned_tree`
# writes, hashed with `git hash-object -w` and joined with `git mktree`.
QUOTES_TREE = "1ce8e5ebfd52e0a8ea6ec5c5551f74c93eaec684"


def words(quote: str) -> int:
    return len(quote.split())


def served(
    case_id, *, status="OK", seq=1, call="new", server="openrouter", routing=ORGANIC, provider=VENICE, http=200
):
    return (uuid.uuid4() if call == "new" else call, seq, case_id, status, server, routing, provider, http, None)


def test_failure_against_difficulty_reads_attempts_with_their_call_case():
    """
    The id is ``llm_call.call_id``, the call row's, and not the attempt's
    (#471 round 1, G1). An attempt naming a call whose row never landed has
    every call column NULL from the join, and with the attempt's own id it
    reached the regime read as a recorded call: under #439 organic
    ``n_no_case``, and since ADR 0009 ``n_other_regime`` in either regime,
    which is a count of the wrong thing all the same. With the call row's id it
    arrives with none, and the shaping counts it under ``n_unattributed``.
    The shaping cannot tell the two apart from what it is given, so this
    statement is where the decision is pinned.
    """
    assert sql(pr.difficulty_attempts([RUN])) == (
        "SELECT llm_call.call_id, llm_attempt.seq, llm_call.case_id, llm_call.status, "
        "llm_call.llm_server, llm_call.requested_provider, llm_attempt.served_provider, "
        "llm_attempt.http_status, "
        "llm_attempt.error_type \n"
        "FROM llm_attempt LEFT OUTER JOIN llm_call ON llm_call.call_id = llm_attempt.call_id \n"
        "WHERE llm_attempt.run_id IN (__[POSTCOMPILE_run_id_1]) "
        "ORDER BY llm_call.case_id, llm_call.call_id, llm_attempt.seq"
    )


def test_failures_are_pooled_across_providers_per_case_in_difficulty_order():
    rows = [
        served("gdpr_art5_case1", status="STRUCTURE_PROBLEM"),
        served("gdpr_art5_case1", provider=PARASAIL),
        served("gdpr_art6_case1"),
    ]

    result = pr.shape_failure_by_difficulty(rows, regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=words)

    assert result.points == (
        pr.DifficultyPoint(case_id="gdpr_art6_case1", quote_tokens=1, n_served=1, n_failed=0),
        pr.DifficultyPoint(case_id="gdpr_art5_case1", quote_tokens=3, n_served=2, n_failed=1),
    )
    assert result.tree == QUOTES_TREE


def test_every_excluded_attempt_is_counted_once_under_its_first_ground():
    rows = [
        (None, 1, None, None, None, None, None, 200, None),
        served("gdpr_art5_case1", routing={"only": VENICE}),
        served("gdpr_art5_case1", routing={"only": [VENICE], "allow_fallbacks": False}),
        served("gdpr_art5_case1", provider=None, http=None),
        served(None),
        served("synthetic:ankara"),
        served("gdpr_art99_case9"),
        served("gdpr_art5_case1"),
    ]

    result = pr.shape_failure_by_difficulty(rows, regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=words)

    assert (
        result.n_unattributed, result.n_unknown_regime, result.n_other_regime,
        result.n_not_served, result.n_no_case, result.n_unresolved_case,
    ) == (1, 1, 1, 1, 1, 2)
    assert result.points == (pr.DifficultyPoint("gdpr_art5_case1", 3, 1, 0),)


def test_difficulty_reads_a_call_that_sent_no_provider_object_as_another_routing():
    """
    SQL NULL is a call that sent no ``provider`` object, and so no
    ``require_parameters``: another routing, not organic (ADR 0009, which
    reverses #439's reading). It is not in the organic point's n.
    """
    rows = [served("gdpr_art5_case1", routing=None), served("gdpr_art5_case1")]

    result = pr.shape_failure_by_difficulty(rows, regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=words)

    assert result.points == (pr.DifficultyPoint("gdpr_art5_case1", 3, 1, 0),)
    assert (result.n_unknown_regime, result.n_other_regime) == (0, 1)


def test_difficulty_counts_the_organic_request_on_another_server_as_another_routing():
    """No server but OpenRouter applies the ``provider`` object (ADR 0009, #473 (c))."""
    rows = [served("gdpr_art5_case1", server="groq"), served("gdpr_art5_case1")]

    result = pr.shape_failure_by_difficulty(rows, regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=words)

    assert result.points == (pr.DifficultyPoint("gdpr_art5_case1", 3, 1, 0),)
    assert (result.n_unknown_regime, result.n_other_regime) == (0, 1)


def test_difficulty_counts_an_empty_only_as_an_unknown_regime_until_observed():
    """
    What OpenRouter does with ``only: []`` is not observed. The trade: it is
    refused rather than read as organic, and a probe could relax it (#439).
    """
    rows = [served("gdpr_art5_case1", routing={"only": []})]

    result = pr.shape_failure_by_difficulty(rows, regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=words)

    assert result.points == ()
    assert (result.n_unknown_regime, result.n_other_regime) == (1, 0)


def test_difficulty_is_measured_on_the_pinned_quote_and_nowhere_else():
    """The tokenizer only ever sees the pinned tree's text."""
    seen = []

    def spy(quote: str) -> int:
        seen.append(quote)
        return 0

    pr.shape_failure_by_difficulty([served("gdpr_art5_case1")], regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=spy)

    assert seen == ["one two three"]


def test_the_difficulty_read_has_no_default_regime_and_refuses_unpinned_cases():
    with pytest.raises(TypeError, match="regime"):
        pr.shape_failure_by_difficulty([], cases=QUOTES, count_tokens=words)
    with pytest.raises(ValueError, match="pinned tree"):
        pr.shape_failure_by_difficulty([], regime=pr.Regime.ORGANIC, cases=dict(QUOTES.cases), count_tokens=words)


def test_a_token_count_that_is_not_a_count_is_refused():
    with pytest.raises(ValueError, match="not a count"):
        pr.shape_failure_by_difficulty(
            [served("gdpr_art5_case1")], regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=lambda q: 1.5
        )


# --------------------------------------------------------------------------
# The repository methods, on both flavours
# --------------------------------------------------------------------------




FAKE_URL = "postgresql://user:secret@db.invalid:5432/postgres"


@pytest.fixture(autouse=True)
def _clean_ledger():
    reset_ledger()
    yield
    reset_ledger()


def resolve(result):
    return asyncio.run(result) if inspect.isawaitable(result) else result


@pytest.fixture(params=[SyncLogAnalysis, AsyncLogAnalysis], ids=["sync", "async"])
def flavour(request):
    return request.param


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(engine_module, "get_settings", lambda: SimpleNamespace(DB_URL=SecretStr(FAKE_URL)))
    monkeypatch.setattr(engine_module, "_under_pytest", lambda: False)


class _Rows:
    def __init__(self, answers):
        self.answers = list(answers)
        self.executed = []
        self.options = []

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
    is_async = flavour is AsyncLogAnalysis
    connection = (_AsyncRows if is_async else _Rows)(answers)
    monkeypatch.setattr(
        engine_module,
        "get_async_engine" if is_async else "get_sync_engine",
        lambda: SimpleNamespace(connect=lambda: connection),
    )
    return connection


METHODS = [
    ("pin_read", lambda: {"declaration": declaration(), "regime": pr.Regime.FORCED, "run_ids": [RUN], "ancestry": ancestry}),
    ("positive_control", lambda: {"model": MODEL, "channel": CHANNEL, "reference": PARASAIL, "comparisons": [VENICE], "run_ids": [RUN]}),
    ("failure_rate_against_difficulty", lambda: {"regime": pr.Regime.ORGANIC, "run_ids": [RUN], "cases": QUOTES, "count_tokens": words}),
]


@pytest.mark.parametrize("method, kwargs", METHODS, ids=[m for m, _ in METHODS])
def test_no_read_reaches_a_database_under_pytest(flavour, method, kwargs):
    assert resolve(getattr(flavour(), method)(**kwargs())) is None
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


# Each read's name in its failure warning, written out (#478's review round 1,
# F2's sweep): until then no test here read the warning at all.
LABELS = {
    "pin_read": "pin read",
    "positive_control": "positive control",
    "failure_rate_against_difficulty": "failure rate against difficulty",
}


@pytest.mark.parametrize("method, kwargs", METHODS, ids=[m for m, _ in METHODS])
def test_a_failed_read_is_none_and_counted(flavour, enabled, monkeypatch, caplog, method, kwargs):
    def explode():
        raise OSError("connection refused")

    monkeypatch.setattr(engine_module, "get_sync_engine", explode)
    monkeypatch.setattr(engine_module, "get_async_engine", explode)

    with caplog.at_level(logging.WARNING):
        assert resolve(getattr(flavour(), method)(**kwargs())) is None
    assert [r.getMessage() for r in caplog.records] == [
        f"Call log read failed ({LABELS[method]}) at db.invalid:5432/postgres — "
        "OSError: connection refused."
    ]
    assert (LEDGER.reads_failed, LEDGER.attempted, LEDGER.written, LEDGER.failed) == (1, 0, 0, 0)


def test_calling_the_pin_read_without_a_regime_is_refused(flavour, enabled):
    with pytest.raises(TypeError, match="regime"):
        resolve(flavour().pin_read(declaration=declaration(), run_ids=[RUN]))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


def test_the_pin_reads_regime_parameter_has_no_default(flavour):
    parameter = inspect.signature(flavour.pin_read).parameters["regime"]

    assert parameter.default is inspect.Parameter.empty
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


@pytest.mark.parametrize("regime", [pr.Regime.FORCED, pr.Regime.ORGANIC], ids=["forced", "organic"])
@pytest.mark.parametrize(
    "fields, message",
    [
        ({"run_ids": []}, "non-empty"),
        ({"declaration": declaration(n=N + 1)}, "binding rule"),
        # The equality refusal is the repository's, before it reads a row,
        # and not a query followed by a refused shaping (#479 round 2, N9).
        ({"declaration": declaration(**EQUALITIES[0].values[0])}, "binding rule's equality case"),
    ],
    ids=["no run ids", "n off the binding rule", "n at the binding rule's equality"],
)
def test_a_malformed_pin_read_raises_before_any_query(flavour, enabled, regime, fields, message):
    """Each in both regimes (#479 round 2, W3's class swept): validation is regime-blind."""
    kwargs = {"declaration": declaration(), "regime": regime, "run_ids": [RUN], **fields}

    with pytest.raises(ValueError, match=message):
        resolve(flavour().pin_read(**kwargs))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


def test_a_pin_read_whose_regime_is_not_a_member_raises_before_any_query(flavour, enabled):
    """
    Out of the regime-parametrised table, because it replaces the regime: in
    there its forced and organic ids ran one case twice (#479 round 3, N12).
    """
    with pytest.raises(ValueError, match="regime must be"):
        resolve(flavour().pin_read(declaration=declaration(), regime="both", run_ids=[RUN]))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


def test_the_pin_read_runs_its_attempts_then_its_bypass_then_its_orphans_and_shapes_all_three(flavour, enabled, monkeypatch):
    connection = answering(
        monkeypatch, flavour, [cell(), [(RUN, "minimax/minimax-m3", 2)], [(RUN, "minimax/minimax-m3", 3)]]
    )

    result = resolve(flavour().pin_read(declaration=declaration(), regime=pr.Regime.FORCED, run_ids=[RUN], ancestry=ancestry))

    assert result.outcome is pr.Outcome.MEMBER
    assert result.bypass == {(RUN, "minimax/minimax-m3"): 2}
    assert result.orphans == {(RUN, "minimax/minimax-m3"): 3}
    assert result.admissibility.failing == ("bypass_clean", "orphan_clean")
    assert result.passed is False
    assert (LEDGER.reads_attempted, LEDGER.reads_ran, LEDGER.reads_failed) == (1, 1, 0)
    assert (LEDGER.attempted, LEDGER.written, LEDGER.failed) == (0, 0, 0)
    assert len(connection.executed) == 3
    assert "FROM llm_attempt JOIN llm_call" in sql(connection.executed[0])
    assert "WHERE llm_attempt.call_id IS NULL AND" in sql(connection.executed[1])
    assert "WHERE llm_attempt.call_id IS NOT NULL AND llm_call.call_id IS NULL AND" in sql(connection.executed[2])
    assert connection.options == [{"isolation_level": "REPEATABLE READ"}]


@pytest.mark.parametrize("regime", [pr.Regime.FORCED, pr.Regime.ORGANIC], ids=["forced", "organic"])
def test_a_k_star_below_one_through_the_repository_is_a_failed_read(flavour, enabled, monkeypatch, regime):
    """
    The k* refusal is the shaping's, and the repository shapes after its
    query, so there it is a failed read and not a ``ValueError``: the prose at
    :func:`k_star` and in the design doc says so (#479 round 3, N10). Reached
    only by handing the shaping k* = 0, as in the shaping's own test.
    """
    connection = answering(monkeypatch, flavour, [cell(), [], []])
    monkeypatch.setattr(pr, "k_star", lambda n, tolerance, at: 0)

    result = resolve(flavour().pin_read(declaration=declaration(), regime=regime, run_ids=[RUN], ancestry=ancestry))

    assert result is None
    assert len(connection.executed) == 3
    assert (LEDGER.reads_attempted, LEDGER.reads_ran, LEDGER.reads_failed) == (1, 0, 1)


def test_a_git_that_cannot_answer_fails_the_read_and_not_the_caller(flavour, enabled, monkeypatch):
    answering(monkeypatch, flavour, [cell(), [], []])

    def no_git(ancestor, descendant):
        raise ValueError("git cannot read the ancestry")

    result = resolve(flavour().pin_read(
        declaration=declaration(causes=(pr.Cause(sha=CAUSE, reaches=None),)),
        regime=pr.Regime.FORCED, run_ids=[RUN], ancestry=no_git,
    ))

    assert result is None
    assert (LEDGER.reads_failed, LEDGER.attempted, LEDGER.written, LEDGER.failed) == (1, 0, 0, 0)


#: The two ways :func:`src.eval.pinned.git_is_ancestor` cannot answer, raised
#: here by an injected ``ancestry`` rather than by a live git, and the line each
#: is said in. Both are ``ValueError``, and they call for different responses:
#: the clone lacks a commit, or the machine is stuck (#546).
UNKNOWN_OBJECT = (
    "git cannot read the ancestry of '2222222' and '1111111': "
    "fatal: Not a valid object name 1111111"
)
TIMED_OUT = (
    "git timed out after 30 s, so it cannot tell: git -C /repo merge-base --is-ancestor 2222222 1111111"
)
UNKNOWN_OBJECT_LINE = (
    "Call log read failed (pin read) at db.invalid:5432/postgres — ValueError: "
    "git cannot read the ancestry of '2222222' and '1111111': fatal: Not a valid object name 1111111."
)
TIMED_OUT_LINE = (
    "Call log read failed (pin read) at db.invalid:5432/postgres — ValueError: "
    "git timed out after 30 s, so it cannot tell: git -C /repo merge-base --is-ancestor 2222222 1111111."
)


@pytest.mark.parametrize(
    ("messages", "lines"),
    [
        ((UNKNOWN_OBJECT, TIMED_OUT), (UNKNOWN_OBJECT_LINE, TIMED_OUT_LINE)),
        ((TIMED_OUT, UNKNOWN_OBJECT), (TIMED_OUT_LINE, UNKNOWN_OBJECT_LINE)),
    ],
    ids=["unknown-object-first", "timeout-first"],
)
def test_two_pin_reads_that_fail_alike_each_say_their_own_cause(
    flavour, enabled, monkeypatch, caplog, messages, lines
):
    """
    #546: until then only the first ``ValueError`` of the process said its
    message, so whichever of the two came second could not be told from the
    first. The report still counts them as one type; the warnings above it
    are what tell them apart.
    """
    with caplog.at_level(logging.DEBUG, logger="src.call_log.repos.ledger"):
        for message in messages:
            answering(monkeypatch, flavour, [cell(), [], []])

            def cannot_tell(ancestor, descendant, message=message):
                raise ValueError(message)

            assert resolve(flavour().pin_read(
                declaration=declaration(causes=(pr.Cause(sha=CAUSE, reaches=None),)),
                regime=pr.Regime.FORCED, run_ids=[RUN], ancestry=cannot_tell,
            )) is None

    assert [
        (r.levelno, r.getMessage()) for r in caplog.records if r.name == "src.call_log.repos.ledger"
    ] == [(logging.WARNING, line) for line in lines]
    assert (LEDGER.reads_attempted, LEDGER.reads_ran, LEDGER.reads_failed) == (2, 0, 2)
    assert (LEDGER.attempted, LEDGER.written, LEDGER.failed) == (0, 0, 0)
    assert LEDGER.report() == (
        "Call log: no writes were attempted; 0 of 2 reads ran; 2 failed (2× ValueError)."
    )


def test_the_positive_control_refuses_bad_names_before_any_query(flavour, enabled):
    with pytest.raises(ValueError, match="comparisons"):
        resolve(flavour().positive_control(model=MODEL, channel=CHANNEL, reference=PARASAIL, comparisons=[PARASAIL], run_ids=[RUN]))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


def test_the_difficulty_read_shapes_what_it_executed(flavour, enabled, monkeypatch):
    answering(monkeypatch, flavour, [[served("gdpr_art6_case1")]])

    result = resolve(flavour().failure_rate_against_difficulty(regime=pr.Regime.ORGANIC, run_ids=[RUN], cases=QUOTES, count_tokens=words))

    assert result.points == (pr.DifficultyPoint("gdpr_art6_case1", 1, 1, 0),)


# --------------------------------------------------------------------------
# Cases the mutation sweep found nothing to hold
# --------------------------------------------------------------------------


def test_a_control_whose_chain_check_fails_is_broken_and_not_merely_unchecked():
    """§6's second check failing is broken attribution too, not *not checked*."""
    lying = [attempt(requested_provider=ORGANIC, served_provider=PARASAIL, routing_chain=chain((VENICE, 200)))]
    rows = PLANTED + lying + organic(VENICE, 2) + organic(CORE, 2)

    assert control(rows).outcome is pr.ControlOutcome.ATTRIBUTION_BROKEN


def test_a_member_whose_pass_was_declined_is_not_in_the_acceptable_set():
    declined = read(cell(), [(RUN, "minimax/minimax-m3", 1)])

    assert declined.outcome is pr.Outcome.MEMBER
    assert pr.acceptable_set([declined]).members == ()


def test_no_pool_observed_is_not_no_alternative_observed():
    """R-d is a statement about observed pools; with none there is no one provider."""
    result = read(cell(endpoints=None, routing_chain=chain((VENICE, 200))))

    assert result.pool == pr.Pool(providers=(), n_pools=0, exposure=0, n_unread=29)
    assert result.pool.no_alternative_observed is False
    assert "no alternative observed" not in result.label


def test_a_pinned_pools_offer_is_not_organic_exposure():
    """
    Exposure is counted within the read's regime (R-b as amended): a pin that
    offered Venice says nothing about whether organic routing ever did.
    """
    only_parasail = {"model": PERMA, "available": [{"provider": PARASAIL, "model": PERMA, "selected": True}]}
    rows = cell(2) + cell(3, requested_provider=ORGANIC, served_provider=PARASAIL, endpoints=only_parasail)

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.NOT_IN_POOL


@pytest.mark.parametrize("numerals", EQUALITIES)
def test_the_binding_rule_s_bound_is_inclusive(numerals):
    """
    *The smallest n with (1 − t)ⁿ ≤ level.* At every registered value equality
    never occurs (the Bonferroni amendment proves it), so these values are
    ``EQUALITIES``, synthetic and chosen to land on it. No tolerance of the
    pre-registration is copied here.
    """
    e = numerals
    assert pr.binding_n(e["tolerance"], pr.level(e["alpha"], m=e["m"], j=e["j"])) == e["n"]


@pytest.mark.parametrize("numerals", EQUALITIES)
def test_a_bound_equal_to_the_tolerance_is_not_below_it(numerals):
    """§2's *below*: at k = 0 of n the CDF at t equals the level, so the bound is t, not below it."""
    e = numerals
    assert pr.bound_below(0, e["n"], e["tolerance"], pr.level(e["alpha"], m=e["m"], j=e["j"])) is False


def test_all_failures_never_bound_below_any_tolerance():
    assert pr.bound_below(29, 29, TEN, pr.level(ALPHA, m=1, j=0)) is False


def test_k_star_is_zero_short_of_the_binding_n_and_grows_at_alpha_over_m_further_down():
    """
    One case short of the binding n, even zero non-served attempts fail to
    clear. The re-test share amendment's rejected reading gives k* of 2 and 3
    at n = 49 and 62, m = 1, read at α/m.
    """
    twenty_nine = int(registered("| 1 | 29 | 59 |", "29"))
    two = registered("k\\* is 2 from j = 3 at m = 1 (n = 49 at 10%, 99 at", "2")
    forty_nine = registered("k\\* is 2 from j = 3 at m = 1 (n = 49 at 10%, 99 at", "49")
    three = registered("It is 3 at m = 1, j = 5 (n = 62", "3")
    sixty_two = registered("It is 3 at m = 1, j = 5 (n = 62", "62")
    at = pr.level(ALPHA, m=1, j=0)

    assert pr.k_star(twenty_nine - 1, TEN, at) == 0
    assert pr.k_star(int(forty_nine), TEN, at) == two
    assert pr.k_star(int(sixty_two), TEN, at) == three


def test_a_retried_attempt_that_got_a_2xx_is_charged_as_a_failure():
    """Not expected, and charged in the direction that blocks a rule-in."""
    call = uuid.UUID(int=9_000_003)
    rows = cell(N - 2) + [
        attempt(call_id=call, seq=1, case_id=CASES[N - 2]),
        attempt(call_id=call, seq=2, case_id=CASES[N - 2]),
    ]

    assert read(rows).n_failed == 1


def test_a_served_error_status_is_a_failure_even_where_the_call_reads_ok():
    """Transport is read per attempt, never off the call's status."""
    rows = cell(N - 1) + [attempt(case_id=CASES[N - 1], http_status=429)]

    assert read(rows).n_failed == 1


def test_an_unserved_attempt_pinned_to_the_cells_provider_touches_the_cell():
    """The pin names the provider even when nobody answered it."""
    rows = cell(requested_provider=ORGANIC) + [unserved()]

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.n_other_regime == 1


def test_max_k_counts_providers_not_reads():
    result = pr.acceptable_set([read(cell(requested_provider=ORGANIC), regime=pr.Regime.ORGANIC)])

    assert result.max_k == 2


# --------------------------------------------------------------------------
# Review round 1 (spec and standards axes)
# --------------------------------------------------------------------------


def test_a_case_list_that_does_not_reproduce_its_declared_digest_is_refused():
    """A reordered list names the same cases and is a different list."""
    reordered = (CASES[1], CASES[0]) + CASES[2:]

    with pytest.raises(ValueError, match="sha256"):
        pr.validate_declaration(declaration(case_list=reordered))


def test_a_re_test_whose_rows_carry_the_old_permaslug_is_mixed_and_not_a_pass():
    """
    The mixed-cell amendment's re-test counts only rows carrying the new
    permaslug, and a row carrying any other makes it mixed.
    """
    rows = cell(36, commit_sha=AFTER)

    result = read(rows, j=1, n=36, re_test_cause=CAUSE, re_test_permaslug=NEW_PERMA)

    assert result.outcome is pr.Outcome.MIXED
    assert result.mixed_permaslugs == (PERMA, NEW_PERMA)
    assert result.passed is False


def test_a_re_test_whose_rows_carry_the_new_permaslug_can_pass():
    rows = cell(36, commit_sha=AFTER, endpoints=dict(POOL, model=NEW_PERMA))

    result = read(rows, j=1, n=36, re_test_cause=CAUSE, re_test_permaslug=NEW_PERMA)

    assert result.outcome is pr.Outcome.MEMBER
    assert result.passed is True


def test_a_re_test_permaslug_without_a_re_test_is_refused():
    with pytest.raises(ValueError, match="re_test_cause"):
        pr.validate_declaration(declaration(re_test_permaslug=NEW_PERMA))


def test_two_permaslugs_with_a_recorded_cause_between_them_end_the_acquisition():
    """*Mixed* is two permaslugs with **no** recorded cause between them."""
    rows = cell(10) + cell(N - 10, start=10, commit_sha=AFTER, endpoints=dict(POOL, model=NEW_PERMA))

    result = read(rows, causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.ENDED_BY_CAUSE
    assert result.ended_by == CAUSE
    assert result.mixed_permaslugs == ()


def test_a_forced_run_after_an_organic_rule_in_stops_as_rule_in_no_response_unresolved():
    """The forced-membership amendment's labels table: the *rule-in* is the organic one."""
    rows = cell(3) + [unserved()]

    result = read(rows, after_organic_rule_in=True)

    assert result.outcome is pr.Outcome.RULE_IN_NO_RESPONSE_UNRESOLVED
    assert result.label == "rule-in, no-response unresolved"


def test_after_an_organic_rule_in_describes_only_a_forced_read():
    with pytest.raises(ValueError, match="forced acquisition"):
        read(cell(requested_provider=ORGANIC), regime=pr.Regime.ORGANIC, after_organic_rule_in=True)


def test_passed_rows_with_no_permaslug_are_lapsed_by_any_permaslug_seen_after():
    """They carry none to match, so any permaslug seen is other than theirs."""
    rows = cell(endpoints=None, routing_chain=None) + [attempt(channel="json_schema", requested_provider=ORGANIC)]

    result = read(rows)

    assert result.outcome is pr.Outcome.LAPSED
    assert result.lapse == pr.Lapse(cause=None, permaslug=PERMA)


def test_r_g_s_count_is_reported_for_a_cell_that_never_reached_n():
    """Dropping it is the survivorship R-g closes, so it does not wait for a rule-in point."""
    rows = cell(5, requested_provider=ORGANIC) + [unserved(requested_provider=ORGANIC, http_status=503)]

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.INCOMPLETE
    assert result.share is None
    assert result.non_served == {"5xx": 1}


def test_r_b_s_served_count_includes_attempts_past_the_rule_in_point():
    result = read(cell(N + 1))

    assert (result.n, result.n_served) == (29, 30)


def test_the_control_counts_structure_failures_only():
    """§7's finding is a structure-failure rate; a served 502 is not one."""
    rows = (
        PLANTED
        + organic(PARASAIL, 1, status="STRUCTURE_PROBLEM") + organic(PARASAIL, 1)
        + organic(VENICE, 1, http_status=502, status="TRANSPORT_PROBLEM") + organic(VENICE, 1)
        + organic(CORE, 2)
    )

    result = control(rows)

    assert result.rates == {PARASAIL: (1, 2), VENICE: (0, 2), CORE: (0, 2)}
    assert result.outcome is pr.ControlOutcome.AGREES


def test_the_control_is_not_run_when_organic_routing_reaches_no_named_provider():
    """With no organic row to check, the chain check has nothing to say; §8 says *not run*."""
    result = control(PLANTED + organic("Fireworks", 3))

    assert result.outcome is pr.ControlOutcome.NOT_RUN
    assert result.unserved == (PARASAIL, VENICE, CORE)


def test_the_difficulty_read_refuses_unpinned_cases_before_any_query(flavour, enabled):
    with pytest.raises(ValueError, match="pinned tree"):
        resolve(flavour().failure_rate_against_difficulty(
            regime=pr.Regime.ORGANIC, run_ids=[RUN], cases=dict(QUOTES.cases), count_tokens=words
        ))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


def test_r_g_s_count_under_a_pin_is_the_cells_own_non_served_attempts():
    """Forced: attributed to the pinned condition (R-g), whatever the outcome."""
    result = read(cell() + [unserved(http_status=429)])

    assert result.non_served == {"4xx": 1}


def test_a_control_with_no_planted_pin_is_unchecked_even_where_a_provider_is_missing():
    """§6 runs before any reproduction, so *not run* is not reached unchecked."""
    rows = organic(VENICE, 2) + organic(CORE, 2)

    assert control(rows).outcome is pr.ControlOutcome.ATTRIBUTION_UNCHECKED


def test_a_control_whose_chain_could_not_be_read_is_unchecked():
    rows = PLANTED + organic(PARASAIL, 1, routing_chain=None) + organic(PARASAIL, 1) + organic(VENICE, 2) + organic(CORE, 2)

    assert control(rows).outcome is pr.ControlOutcome.ATTRIBUTION_UNCHECKED


# --------------------------------------------------------------------------
# A cause's reach is canonical, or refused (#441 round 1, W1)
# --------------------------------------------------------------------------


class _Server(Enum):
    VENICE = "Venice"


class _Channel(Enum):
    FC = "function_calling"


@pytest.mark.parametrize(
    "reaches",
    [
        frozenset({(CHANNEL, _Server.VENICE)}),
        frozenset({(_Channel.FC, VENICE)}),
        [(CHANNEL, VENICE)],
    ],
    ids=["enum provider", "enum channel", "a list of pairs"],
)
def test_a_cause_that_reaches_the_cell_by_any_spelling_lapses_its_pass(reaches):
    """A miss in the causes loop is silent by design, so a spelling must not cause one."""
    result = read(cell(), causes=(pr.Cause(sha=CAUSE, reaches=reaches),))

    assert result.outcome is pr.Outcome.LAPSED
    assert result.lapse == pr.Lapse(cause=CAUSE, permaslug=None)
    assert result.passed is False


def test_a_cause_s_reach_is_returned_canonical():
    declared = pr.validate_declaration(
        declaration(causes=(pr.Cause(sha=CAUSE, reaches=[(_Channel.FC, _Server.VENICE), (None, "Parasail")]),))
    )

    assert declared.causes == (
        pr.Cause(sha=CAUSE, reaches=frozenset({("function_calling", "Venice"), (None, "Parasail")})),
    )


def test_a_cause_that_reaches_another_cell_leaves_the_pass_standing():
    """The control for the three above: the loop's miss is still a miss when it should be."""
    result = read(cell(), causes=(pr.Cause(sha=CAUSE, reaches=frozenset({(CHANNEL, PARASAIL), (None, VENICE)})),))

    assert result.outcome is pr.Outcome.MEMBER
    assert result.passed is True


@pytest.mark.parametrize(
    "reaches, message",
    [
        (frozenset({VENICE}), r"\(channel, provider\) tuples"),
        ([[CHANNEL, VENICE]], r"\(channel, provider\) tuples"),
        (frozenset({(CHANNEL, VENICE, "extra")}), r"\(channel, provider\) tuples"),
        (frozenset(), "is empty"),
        ("Venice", "None or a collection"),
        (frozenset({(CHANNEL, 3)}), "a cause's provider is not a string"),
        (frozenset({(3, VENICE)}), "a cause's channel is not a string"),
    ],
    ids=["bare provider", "pair as a list", "three-tuple", "empty", "a string", "provider not a name", "channel not a name"],
)
def test_a_malformed_reach_is_refused(reaches, message):
    with pytest.raises(ValueError, match=message):
        pr.validate_declaration(declaration(causes=(pr.Cause(sha=CAUSE, reaches=reaches),)))


@pytest.mark.parametrize("regime", [pr.Regime.FORCED, pr.Regime.ORGANIC], ids=["forced", "organic"])
def test_a_malformed_reach_is_refused_before_any_query(flavour, enabled, regime):
    bad = declaration(causes=(pr.Cause(sha=CAUSE, reaches=frozenset({VENICE})),))

    with pytest.raises(ValueError, match="tuples"):
        resolve(flavour().pin_read(declaration=bad, regime=regime, run_ids=[RUN], ancestry=ancestry))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


# --------------------------------------------------------------------------
# A row with no commit is not placed against a cause (#441 round 1, W2)
# --------------------------------------------------------------------------


def test_rows_with_no_commit_do_not_place_a_cause_after_the_acquisition():
    """
    Ten rows descend from the cause, nineteen cannot be told. The cause was
    recorded before every row that can be placed, so it ended nothing, and the
    unknown rows decline the pass rather than blame it.
    """
    rows = cell(10, commit_sha=AFTER) + cell(N - 10, start=10, commit_sha=None)

    result = read(rows, causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.MEMBER
    assert result.ended_by is None
    assert result.n_descent_unknown == 19
    assert result.admissibility == holding_all_but("commits_known")
    assert result.passed is False


def test_rows_that_all_have_no_commit_neither_lapse_a_pass_nor_license_it():
    result = read(cell(commit_sha=None), causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.MEMBER
    assert result.lapse is None
    assert result.n_descent_unknown == 29
    assert result.passed is False


def test_rows_that_can_be_placed_still_place_a_cause_beside_rows_that_cannot():
    """Every placeable row predates the cause, so it lapses the pass as before."""
    rows = cell(10, commit_sha=BEFORE) + cell(N - 10, start=10, commit_sha=None)

    result = read(rows, causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.LAPSED
    assert result.lapse == pr.Lapse(cause=CAUSE, permaslug=None)


def test_no_commit_blocks_nothing_where_no_cause_had_to_be_placed():
    """
    ``commits_known`` is about the causes the read had to place. With none
    declared, a run with no commit is counted in ``n_no_commit`` and asked
    nothing, so it neither blocks nor licenses anything.
    """
    result = read(cell(commit_sha=None))

    assert result.n_no_commit == 29
    assert result.n_descent_unknown == 0
    assert result.passed is True


# --------------------------------------------------------------------------
# The control counts calls on both sides of its rate (#441 round 1, W3)
# --------------------------------------------------------------------------


def _organic_call(provider: str, status: str, retries: int, *, retried_on: str | None = None) -> list[tuple]:
    """One organic call: ``retries`` served 502s, then a final 200 by ``provider``."""
    call_id = uuid.uuid4()
    earlier = retried_on or provider
    rows = [
        attempt(
            call_id=call_id, seq=s, requested_provider=ORGANIC, served_provider=earlier,
            routing_chain=chain((earlier, 502)), http_status=502, status=status,
        )
        for s in range(1, retries + 1)
    ]
    rows.append(attempt(
        call_id=call_id, seq=retries + 1, requested_provider=ORGANIC, served_provider=provider,
        routing_chain=chain((provider, 200)), status=status,
    ))
    return rows


def _calls(provider: str, failing: int, total: int, retries: int) -> list[tuple]:
    return [
        row
        for i in range(total)
        for row in _organic_call(provider, "STRUCTURE_PROBLEM" if i < failing else "OK", retries)
    ]


def test_retries_on_the_reference_cannot_hide_that_it_is_worse():
    """2/10 calls against 1/10: per attempt the reference read 2/30 and lost its rank."""
    rows = PLANTED + _calls(PARASAIL, 2, 10, retries=2) + _calls(VENICE, 1, 10, 0) + _calls(CORE, 1, 10, 0)

    result = control(rows)

    assert result.rates == {PARASAIL: (2, 10), VENICE: (1, 10), CORE: (1, 10)}
    assert result.outcome is pr.ControlOutcome.AGREES


def test_retries_on_the_comparisons_cannot_make_the_control_agree():
    """1/10 calls each: per attempt the comparisons read 1/30, a false *agrees*."""
    rows = PLANTED + _calls(PARASAIL, 1, 10, 0) + _calls(VENICE, 1, 10, retries=2) + _calls(CORE, 1, 10, retries=2)

    result = control(rows)

    assert result.rates == {PARASAIL: (1, 10), VENICE: (1, 10), CORE: (1, 10)}
    assert result.outcome is pr.ControlOutcome.DISAGREES


def test_a_provider_that_ended_no_call_leaves_the_control_not_run():
    """Parasail served only attempts that were retried onto Venice, so it has no rate."""
    rows = PLANTED + [
        row for _ in range(3) for row in _organic_call(VENICE, "OK", 1, retried_on=PARASAIL)
    ] + _calls(CORE, 0, 3, 0)

    result = control(rows)

    assert result.outcome is pr.ControlOutcome.NOT_RUN
    assert result.unserved == (PARASAIL,)
    assert result.rates == {PARASAIL: (0, 0), VENICE: (0, 3), CORE: (0, 3)}


# --------------------------------------------------------------------------
# An unread pool is not an exposure of 0 (#441 round 1, W4)
# --------------------------------------------------------------------------


def test_exposure_zero_over_unread_pools_is_neither_zero_state():
    rows = cell(5, requested_provider=ORGANIC, served_provider=PARASAIL, endpoints=None,
                routing_chain=chain((PARASAIL, 200)))

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.SERVED_NOTHING_POOL_UNREAD
    assert result.pool == pr.Pool(providers=(), n_pools=0, exposure=0, n_unread=5)
    assert result.rate is None
    assert result.label == "served nothing, pool unread"


def test_an_exposure_seen_in_some_pools_is_offered_whatever_the_others_were():
    rows = cell(3, requested_provider=ORGANIC, served_provider=PARASAIL) + cell(
        2, start=3, requested_provider=ORGANIC, served_provider=PARASAIL, endpoints=None
    )

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.OFFERED_NOT_SERVED
    assert (result.pool.exposure, result.pool.n_unread) == (3, 2)


def test_a_pinned_rows_unread_pool_does_not_unsettle_an_organic_zero():
    """Exposure and its unread count are both within the read's regime."""
    only_parasail = {"model": PERMA, "available": [{"provider": PARASAIL, "model": PERMA, "selected": True}]}
    rows = cell(2, endpoints=None) + cell(
        3, start=2, requested_provider=ORGANIC, served_provider=PARASAIL, endpoints=only_parasail
    )

    result = read(rows, regime=pr.Regime.ORGANIC)

    assert result.outcome is pr.Outcome.NOT_IN_POOL
    assert result.pool.n_unread == 0


# --------------------------------------------------------------------------
# The case list's digest formula, against a registered digest (#441 round 1, C7)
# --------------------------------------------------------------------------

# §4's frozen draw of the pre-registration, transcribed from its printed block
# and sorted, and the digest it registers for the newline-joined sorted draw.
REGISTERED_DRAW = (
    "gdpr_art10_case4",
    "gdpr_art13_case6",
    "gdpr_art13_case8",
    "gdpr_art15_case2",
    "gdpr_art17_case5",
    "gdpr_art20_case2",
    "gdpr_art23_case1",
    "gdpr_art27_case4",
    "gdpr_art32_case1",
    "gdpr_art33_case2",
    "gdpr_art33_case5",
    "gdpr_art34_case1",
    "gdpr_art39_case2",
    "gdpr_art41_case1",
    "gdpr_art42_case4",
    "gdpr_art58_case3",
    "gdpr_art60_case5",
    "gdpr_art66_case5",
    "gdpr_art69_case1",
    "gdpr_art69_case2",
    "gdpr_art6_case2",
    "gdpr_art6_case4",
    "gdpr_art78_case2",
    "gdpr_art80_case2",
    "gdpr_art81_case1",
    "gdpr_art84_case3",
    "gdpr_art86_case3",
    "gdpr_art92_case2",
    "gdpr_art93_case2",
)
REGISTERED_DRAW_SHA256 = "26cdec8e9ab8a5b3bfa15f76a88d136516066acc548a971bb402e07019638d84"


def test_the_case_list_digest_reproduces_a_digest_the_pre_registration_registers():
    """
    The fixtures' digests are literals taken outside Python; this pins the
    formula itself. A trailing newline, another join or another encoding
    would each refuse the registered draw at its registered digest.
    """
    # Hand-built: the draw names gdpr_art6_case2 without gdpr_art6_case1, and
    # the case list must name exactly the tree's cases, so no tree holds it.
    pinned = pinned_cases_built_by_hand_for_a_test(REGISTERED_DRAW)

    declared = pr.validate_declaration(
        declaration(case_list=REGISTERED_DRAW, case_list_sha256=REGISTERED_DRAW_SHA256, cases=pinned)
    )

    assert len(REGISTERED_DRAW) == 29
    assert declared.case_list == REGISTERED_DRAW


# --------------------------------------------------------------------------
# A callable parameter is checked before any query (#441 round 1, C9)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method, field, value",
    [
        ("pin_read", "ancestry", "git"),
        # Falsy and not None: `ancestry or git` once read this as "use git".
        ("pin_read", "ancestry", 0),
        ("failure_rate_against_difficulty", "count_tokens", None),
        ("failure_rate_against_difficulty", "count_tokens", "cl100k_base"),
    ],
)
def test_a_parameter_that_cannot_be_called_is_refused_before_any_query(flavour, enabled, method, field, value):
    kwargs = {**dict(METHODS)[method](), field: value}

    with pytest.raises(ValueError, match=f"{field} must be callable"):
        resolve(getattr(flavour(), method)(**kwargs))
    assert (LEDGER.attempted, LEDGER.reads_attempted) == (0, 0)


def test_the_shapings_refuse_a_parameter_that_cannot_be_called():
    with pytest.raises(ValueError, match="ancestry must be callable"):
        pr.shape_pin_read(cell(), (), (), declaration=declaration(), regime=pr.Regime.FORCED, ancestry=None)
    with pytest.raises(ValueError, match="count_tokens must be callable"):
        pr.shape_failure_by_difficulty([], regime=pr.Regime.ORGANIC, cases=QUOTES, count_tokens=None)


# --------------------------------------------------------------------------
# git's "unknown" is no commit either (#441 round 2, W6)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sha",
    ["unknown", "abc1234", "3" * 39, "3" * 41],
    ids=["git_state's sentinel", "an abbreviation", "39 hex", "41 hex"],
)
def test_a_run_that_names_no_full_hash_is_unknown_descent_and_git_is_not_asked(sha):
    """
    ``git_state`` writes ``"unknown"`` into the ``NOT NULL`` column when git is
    unavailable. The fixture's ancestry raises on any commit outside HISTORY,
    so a pass here also shows the value never reached it.
    """
    result = read(cell(commit_sha=sha), causes=(pr.Cause(sha=CAUSE, reaches=None),))

    assert result.outcome is pr.Outcome.MEMBER
    assert (result.n_no_commit, result.n_descent_unknown) == (29, 29)
    assert result.admissibility == holding_all_but("commits_known")
    assert result.passed is False


def test_a_re_test_row_with_git_s_sentinel_is_neither_before_nor_after_its_cause():
    rows = cell(36, commit_sha=AFTER) + [attempt(case_id=CASES[0], commit_sha="unknown")]

    result = read(rows, j=1, n=36, re_test_cause=CAUSE, causes=())

    assert (result.n_before_cause, result.n_descent_unknown) == (0, 1)
    assert result.admissibility.commits_known is False


def test_git_s_sentinel_is_counted_as_no_commit_where_nothing_is_asked():
    result = read(cell(commit_sha="unknown"))

    assert (result.n_no_commit, result.n_descent_unknown) == (29, 0)
    assert result.passed is True


def test_a_full_hash_git_cannot_place_still_costs_the_read():
    """*Cannot tell* about a well-formed hash raises, as ``git_is_ancestor`` was designed to."""
    from src.eval.pinned import git_is_ancestor

    with pytest.raises(ValueError, match="git cannot read the ancestry"):
        pr.shape_pin_read(
            cell(commit_sha="4" * 40), (), (), declaration=declaration(causes=(pr.Cause(sha=CAUSE, reaches=None),)),
            regime=pr.Regime.FORCED, ancestry=git_is_ancestor,
        )


# --------------------------------------------------------------------------
# Ancestry is asked once per (cause, commit) within one shaping, and the async
# repository shapes off the event loop (#443)
# --------------------------------------------------------------------------


def counting(answer=ancestry):
    """A fake ``ancestry`` that records every pair it is asked, in order."""
    calls = []

    def ask(ancestor, descendant):
        calls.append((ancestor, descendant))
        return answer(ancestor, descendant)

    return ask, calls


def test_ancestry_is_asked_once_per_distinct_cause_and_commit():
    """
    41 rows on two commits under a re-test, then two declared causes over the
    36 acquisition rows. Three pairs are distinct, written out below: the
    re-test's cause against each commit, then the second cause against the
    acquisition's one commit. The first declared cause is the re-test's own,
    against the same commit, so it is already known. The commit-less row is
    never asked about at all.
    """
    ask, calls = counting()
    rows = cell(5, commit_sha=BEFORE) + cell(36, commit_sha=AFTER) + [attempt(case_id=CASES[0], commit_sha=None)]

    result = pr.shape_pin_read(
        rows, (), (),
        declaration=declaration(
            j=1, n=36, re_test_cause=CAUSE,
            causes=(pr.Cause(sha=CAUSE, reaches=None), pr.Cause(sha=BEFORE, reaches=None)),
        ),
        regime=pr.Regime.FORCED, ancestry=ask,
    )

    assert calls == [(CAUSE, BEFORE), (CAUSE, AFTER), (BEFORE, AFTER)]
    assert result.outcome is pr.Outcome.MEMBER
    assert (result.n, result.n_before_cause, result.n_descent_unknown) == (36, 5, 1)


def test_the_ancestry_cache_does_not_outlive_one_shaping():
    ask, calls = counting()
    kwargs = dict(declaration=declaration(causes=(pr.Cause(sha=CAUSE, reaches=None),)), regime=pr.Regime.FORCED, ancestry=ask)

    pr.shape_pin_read(cell(commit_sha=AFTER), (), (), **kwargs)
    pr.shape_pin_read(cell(commit_sha=AFTER), (), (), **kwargs)

    assert calls == [(CAUSE, AFTER), (CAUSE, AFTER)]


def raising_on(pair):
    """A counting fake that raises, every time, on ``pair`` and answers the rest."""

    def answer(ancestor, descendant):
        if (ancestor, descendant) == pair:
            raise ValueError("git cannot read the ancestry")
        return ancestry(ancestor, descendant)

    return counting(answer)


def test_an_ancestry_raise_reaches_the_caller_at_the_first_ask():
    """
    ``(CAUSE, AFTER)`` would come up once per acquisition row, 29 times, but
    the first raise ends the shaping: it reaches the caller and is not read as
    *does not descend*, and the shaping does not go on to the next row. So the
    pair is asked once with a cache or without one, and this test says nothing
    about the cache (#481 review round 1, N3).
    """
    ask, calls = raising_on((CAUSE, AFTER))

    with pytest.raises(ValueError, match="git cannot read the ancestry"):
        pr.shape_pin_read(
            cell(commit_sha=AFTER), (), (), declaration=declaration(causes=(pr.Cause(sha=CAUSE, reaches=None),)),
            regime=pr.Regime.FORCED, ancestry=ask,
        )
    assert calls == [(CAUSE, AFTER)]


def test_the_async_pin_read_asks_ancestry_off_the_event_loop(enabled, monkeypatch):
    answering(monkeypatch, AsyncLogAnalysis, [cell(commit_sha=AFTER), [], []])
    threads = []

    def ask(ancestor, descendant):
        threads.append(threading.get_ident())
        return ancestry(ancestor, descendant)

    async def read_on_a_loop():
        loop_thread = threading.get_ident()
        result = await AsyncLogAnalysis().pin_read(
            declaration=declaration(causes=(pr.Cause(sha=CAUSE, reaches=None),)),
            regime=pr.Regime.FORCED, run_ids=[RUN], ancestry=ask,
        )
        return loop_thread, result

    loop_thread, result = asyncio.run(read_on_a_loop())

    assert threads and loop_thread not in threads
    assert len(threads) == 1
    assert result.outcome is pr.Outcome.MEMBER
    assert (LEDGER.reads_attempted, LEDGER.reads_ran, LEDGER.reads_failed) == (1, 1, 0)


def on_the_loop(read):
    """Run ``read()`` on a fresh event loop: that loop's thread, and the result."""

    async def run():
        return threading.get_ident(), await read()

    return asyncio.run(run())


def test_the_async_difficulty_read_counts_tokens_on_the_event_loop(enabled, monkeypatch):
    """
    The off-the-loop test's mirror (#481 review round 1, W1): only the pin
    read is shaped in a worker thread. The difficulty read runs the caller's
    ``count_tokens``, whose blocking is not measured, on the loop as before
    #443.
    """
    answering(monkeypatch, AsyncLogAnalysis, [[served("gdpr_art6_case1")]])
    threads = []

    def counted(quote):
        threads.append(threading.get_ident())
        return words(quote)

    loop_thread, result = on_the_loop(lambda: AsyncLogAnalysis().failure_rate_against_difficulty(
        regime=pr.Regime.ORGANIC, run_ids=[RUN], cases=QUOTES, count_tokens=counted,
    ))

    assert threads and set(threads) == {loop_thread}
    assert result.points == (pr.DifficultyPoint("gdpr_art6_case1", 1, 1, 0),)


def test_the_async_positive_control_shapes_on_the_event_loop(enabled, monkeypatch):
    """The same mirror for the third read that shares the pin read's module."""
    answering(monkeypatch, AsyncLogAnalysis, [[]])
    threads = []

    def shape(rows, **_):
        threads.append(threading.get_ident())
        return "shaped"

    monkeypatch.setattr(pr, "shape_positive_control", shape)

    loop_thread, result = on_the_loop(lambda: AsyncLogAnalysis().positive_control(
        model=MODEL, channel=CHANNEL, reference=PARASAIL, comparisons=[VENICE], run_ids=[RUN],
    ))

    assert (threads, result) == ([loop_thread], "shaped")


@pytest.mark.parametrize("raises", [False, True], ids=["answers", "raises"])
def test_a_pin_read_cancelled_while_it_shapes_is_one_failed_read_and_its_thread_runs_on(
    enabled, monkeypatch, caplog, raises
):
    """
    The accepted cost of shaping off the loop (#481 review round 1, N5): a
    cancel ends the await and not the thread. The cancel reaches the caller,
    and ``asyncio.run`` waits for the thread's git to finish, so its one ask
    lands after the cancel. What the thread ends in, an answer or a raise, is
    neither counted nor logged (round 2, N7). **The read itself is counted as
    failed, once, for the cancel** (#526); until then it was counted neither
    way, an exception to the call log's *never silent* rule.
    """
    answering(monkeypatch, AsyncLogAnalysis, [cell(commit_sha=AFTER), [], []])
    asked, release = threading.Event(), threading.Event()
    finished = []

    def ask(ancestor, descendant):
        asked.set()
        release.wait(5)
        finished.append((ancestor, descendant))
        if raises:
            raise ValueError("git cannot read the ancestry")
        return ancestry(ancestor, descendant)

    async def cancel_while_shaping():
        read = asyncio.create_task(AsyncLogAnalysis().pin_read(
            declaration=declaration(causes=(pr.Cause(sha=CAUSE, reaches=None),)),
            regime=pr.Regime.FORCED, run_ids=[RUN], ancestry=ask,
        ))
        assert await asyncio.to_thread(asked.wait, 5)
        read.cancel()
        with pytest.raises(asyncio.CancelledError):
            await read
        assert finished == []
        release.set()

    with caplog.at_level(logging.WARNING):
        asyncio.run(cancel_while_shaping())

    assert finished == [(CAUSE, AFTER)]
    assert (LEDGER.reads_attempted, LEDGER.reads_ran, LEDGER.reads_failed) == (1, 0, 1)
    assert LEDGER.read_failures == {"CancelledError": 1}
    assert [r.levelname for r in caplog.records if r.name.startswith("src.")] == ["WARNING"]
