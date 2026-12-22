"""
The pin read, and the reads that share its case resolution (#430).

These are #7's reads 1 and 7, as amended: **the pin read**, whose pass is the
one a later acquisition is judged against, and **failure rate against
difficulty**. Beside them sit the two reads the pin read's registered outcomes
lean on: the **positive control** of the pre-registration's §7 and §8, and the
**acceptable-set read** of R-d. The descriptive reads are in
:mod:`src.db.repos.reads` (#429), and this module follows their shape: a
statement builder that is never executed here, and a pure shaping function over
the row tuples it returns.

**The rules are the pre-registration's, as amended through its latest dated
append** — ``docs/eval-reports/2026-09-05-provider-acceptance-pre-registration.md``,
whose last append is dated 2026-12-18 (*an unknown regime in the control's
family withholds its verdict*, #477). This module cites it and **restates none
of its numerals**. α, the tolerance in force, the named count m, the reserve
slot j, the declared n and the case list all arrive in a
:class:`PinDeclaration` that whoever runs acquisition builds, and every derived
number, the level, the binding n, k\\* and the rule-out run, is computed from
them. A threshold copied in here would be a copy that drifts.

**Every decision is exact.** A Clopper-Pearson upper bound is below t exactly
when the binomial CDF at t is below the level, because the CDF falls strictly
as p rises. So rule-in, the share and k\\* compare two ``Fraction`` values and
never a float. The share-level amendment records why that matters: at the
reserve's levels ``beta.ppf(1 − level, …)`` gave 782 false exceptions, and
``isf`` none. Exact arithmetic gives none either, and needs no scipy, which the
judge path would otherwise import through :mod:`src.db.repos.call_log`. The
bound itself is printed, by bisection, and nothing decides on it.
"""
from __future__ import annotations

import re
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from fractions import Fraction
from math import comb
from typing import Any, NamedTuple

from sqlalchemy import Select, func, select

from src.db.capture.response import HOISTED_PERMASLUG
from src.db.models import CallStatus, LlmAttempt, LlmCall, LlmRun
import hashlib

from src.db.repos.reads import HEADER_CARRIED, _group_key, _routing, _Routing, canonical_name

# --------------------------------------------------------------------------
# The statistics
# --------------------------------------------------------------------------


def _exact(value: object, *, what: str) -> Fraction:
    """
    ``value`` as a ``Fraction``, or ``ValueError``.

    A float is refused, not converted. ``Fraction(0.1)`` is
    ``3602879701896397/36028797018963968``, so a float tolerance would move
    every comparison made against it by its representation error.
    """
    if isinstance(value, bool) or not isinstance(value, (Fraction, int)):
        raise ValueError(f"{what} must be a Fraction or an int, not {value!r}")
    return Fraction(value)


def _probability(value: object, *, what: str) -> Fraction:
    p = _exact(value, what=what)
    if not 0 < p < 1:
        raise ValueError(f"{what} must lie strictly between 0 and 1: {value!r}")
    return p


def level(alpha: object, *, m: int, j: int) -> Fraction:
    """
    The level a read is taken at: **α/(m·2ʲ)**, with j = 0 at a cell's first
    evaluation, so α/m (the Bonferroni and re-test reserve amendments).
    """
    a = _probability(alpha, what="alpha")
    if isinstance(m, bool) or not isinstance(m, int) or m < 1:
        raise ValueError(f"m must be a positive int: {m!r}")
    if isinstance(j, bool) or not isinstance(j, int) or j < 0:
        raise ValueError(f"j must be a non-negative int: {j!r}")
    return a / (m * 2**j)


def binomial_cdf(k: int, n: int, p: Fraction) -> Fraction:
    """P(X ≤ k) for X ~ Binomial(n, p), exactly."""
    q = 1 - p
    return sum((comb(n, i) * p**i * q ** (n - i) for i in range(k + 1)), Fraction(0))


def bound_below(k: int, n: int, tolerance: object, at: Fraction) -> bool:
    """
    Whether the one-sided Clopper-Pearson upper bound on k of n, at level
    ``at``, is **below** ``tolerance``.

    At k = n the bound is 1, never below. Otherwise it is the p at which
    P(X ≤ k) equals the level, and the CDF falls strictly in p, so the bound is
    below t exactly when the CDF at t is below the level.
    """
    t = _probability(tolerance, what="tolerance")
    if not 0 <= k <= n:
        raise ValueError(f"k must lie in 0..n: k={k!r}, n={n!r}")
    if k == n:
        return False
    return binomial_cdf(k, n, t) < at


def binding_n(tolerance: object, at: Fraction) -> int:
    """
    **The smallest n with (1 − t)ⁿ ≤ level**, the binding rule as the re-test
    reserve amendment last wrote it. At that n zero failures clear rule-in,
    **except at equality**.

    Zero failures in n clear rule-in exactly when (1 − t)ⁿ < level, strictly
    (:func:`bound_below`), so at (1 − t)ⁿ = level this n is one that zero
    failures cannot pass: t = 1/2 at a level of 1/4 gives n = 2, and 0 of 2
    reads FAILED (#442). The "≤" is kept anyway, because it is the registered
    wording, and the Bonferroni amendment argues that at the registered
    numerals *"Equality never occurs"* (cited, not restated, as this module
    restates none of them). Writing "<" here would amend the pre-registration.
    The case is reachable only through the parameters, so it is refused where a
    declaration is validated, :func:`validate_declaration`, and not here.
    """
    t = _probability(tolerance, what="tolerance")
    n, survival = 0, Fraction(1)
    while survival > at:
        n += 1
        survival *= 1 - t
    return n


def k_star(n: int, tolerance: object, at: Fraction) -> int:
    """
    The share-timing amendment's **k\\***: the smallest k for which the share's
    upper bound on k non-served attempts of n + k, at the level the share is
    read at, is at or above t. A forced run stops at the non-served attempt
    that brings it there.

    It is 0 whenever zero failures at n do not clear rule-in: at every n short
    of the binding n, and at the binding n itself in the rule's equality case
    (:func:`binding_n`). The early stop then never fires.
    :func:`validate_declaration` refuses both, the first as an n off the
    binding rule and the second as its equality case, and
    :func:`shape_pin_read` refuses a k\\* below 1 before it builds a row
    (#442). Through ``SyncCallLog.pin_read`` and ``AsyncCallLog.pin_read`` the
    shaping runs after the query, so there that refusal would come back as a
    failed read, ``None``, and not as a ``ValueError``. Only the equality
    refusal is reached before the query.
    """
    k = 0
    while bound_below(k, n + k, tolerance, at):
        k += 1
    return k


def rule_out_run(tolerance: object, alpha: object) -> int:
    """
    The run of consecutive failures that rules a cell out: the smallest r
    whose all-failure lower bound, at the **uncorrected** α, is above t.

    The lower bound on r failures of r is α^(1/r), above t exactly when
    tʳ < α. Rule-out is not corrected, at a first evaluation or a re-test
    (the Bonferroni and re-test reserve amendments).
    """
    t = _probability(tolerance, what="tolerance")
    a = _probability(alpha, what="alpha")
    r = 1
    while t**r >= a:
        r += 1
    return r


def upper_bound(k: int, n: int, at: Fraction) -> float:
    """
    The Clopper-Pearson upper bound on k of n at level ``at``, **for printing
    only**. Bisection on the exact CDF, to well below the two decimals of a
    percentage the pre-registration prints. No decision reads it.
    """
    if k >= n:
        return 1.0
    low, high = Fraction(0), Fraction(1)
    for _ in range(40):
        middle = (low + high) / 2
        if binomial_cdf(k, n, middle) > at:
            low = middle
        else:
            high = middle
        # Keep the denominators small; the printed value needs no more.
        low, high = low.limit_denominator(2**60), high.limit_denominator(2**60)
    return float((low + high) / 2)


# --------------------------------------------------------------------------
# What a row is, read the way every read here reads it
# --------------------------------------------------------------------------




_FULL_SHA = re.compile(r"[0-9a-f]{40}")

# The permaslug's key in `llm_attempt.endpoints` when the socket hoists it, which
# it does only when every pool entry carries the same one (#20). The entries'
# own key is `model`, and the hoisted sibling keeps that name. Stated once, in
# the reader module the socket writes it from (#432), so writer and reader
# cannot name two different keys; it is imported from there at the top of
# this module. Storage importing from capture inverts the usual direction, and
# costs nothing: `capture/response.py` imports only `typing`.


class Regime(Enum):
    """
    The two acquisition regimes, which never pool (§2, R-g).

    Read off a call's server and its whole routing request by the one
    classifier every regime read shares, ``reads._routing`` (#473, ADR 0009):

    - **forced**: on OpenRouter, a measurement pin, ``only`` naming exactly
      one provider and ``allow_fallbacks`` false, as §6 plants it. Its cell is
      the pinned one. Read by ``only``'s **contents**, never by whether the key
      is present, because production sends ``only`` too once a config pin
      ships (#7 §3).
    - **organic**: on OpenRouter, the request every config sends,
      ``{"require_parameters": true}``, and nothing else. Without
      ``require_parameters`` OpenRouter may route to a provider that ignores
      ``response_format``, whose prose reply is a ``STRUCTURE_PROBLEM``, the
      rate this read measures, so a request without it is a different
      condition.

    Anything else is neither, and is another routing, counted as one: a call
    on any other server, a null request (a call that sent no ``provider``
    object, organic under #439 and no longer, ADR 0009), a request without
    ``require_parameters`` true or with any other key beside it, ``order``
    and ``ignore`` among them, a config pin of two or more providers, and a
    one-provider ``only`` that allows fallbacks. Whether OpenRouter ever
    serves such a request from outside its ``only`` has not been observed;
    the pin read assumes it does not (#539). A routing request that cannot
    be read is an unknown regime, and so is an **empty** ``only``: what
    OpenRouter does with ``only: []`` has not been observed, so it is refused
    rather than guessed at. That is a trade an observed probe could relax, and
    none is filed (#439).
    """

    FORCED = "forced"
    ORGANIC = "organic"


def _wanted(regime: Regime) -> _Routing:
    return _Routing.FORCED if regime is Regime.FORCED else _Routing.ORGANIC


class _Attempt(NamedTuple):
    """One row of :func:`pin_read_attempts`, in its column order."""

    attempt_id: uuid.UUID
    call_id: uuid.UUID
    run_id: uuid.UUID
    commit_sha: str | None
    seq: int
    started_at: datetime
    channel: str | None
    case_id: str | None
    status: str
    llm_server: str
    requested_provider: Any
    outer_deadline_declared: bool
    outer_deadline_seconds: float | None
    metadata_header: str
    served_provider: str | None
    http_status: int | None
    error_type: str | None
    endpoints: Any
    routing_chain: Any
    requested_slug: str | None
    model_alias: str | None
    system_fingerprint: str | None


def _has_commit(a: _Attempt) -> bool:
    """
    Whether the attempt's run names a commit that git can be asked about.

    Two writers leave a run with none. A failed ``llm_run`` write leaves the
    outer join's null, and ``git_state`` writes ``"unknown"`` into the
    ``NOT NULL`` column when git is unavailable (``chunk_store.git_state``).
    Anything that is not a full 40-hex hash is read as the second, rather than
    handed to git to fail on (#441 round 2, W6). A well-formed hash that git
    cannot place still raises, in :func:`src.eval.pinned.git_is_ancestor`.
    """
    return isinstance(a.commit_sha, str) and _FULL_SHA.fullmatch(a.commit_sha) is not None


def _last_seqs(rows: Iterable[_Attempt]) -> dict[uuid.UUID, int]:
    last: dict[uuid.UUID, int] = {}
    for a in rows:
        if a.call_id not in last or a.seq > last[a.call_id]:
            last[a.call_id] = a.seq
    return last


def _clean(a: _Attempt, last_seq: dict[uuid.UUID, int]) -> bool:
    """
    Whether a **served** attempt is structure-clean.

    The attribution rule (#7): ``STRUCTURE_PROBLEM`` never retries, so it is
    charged to its call's one final attempt, and a transport failure is charged
    per attempt, never per call. So an attempt is clean only when it is its
    call's last attempt, the call ended ``OK``, and the attempt itself got a
    2xx and raised nothing. Every other served attempt is a failure of the
    provider that served it: an error status or a raise is that attempt's
    transport failure, and an earlier attempt that got a 2xx and was retried
    anyway was not usable. That last case is not expected, and it is charged
    in the direction that blocks a rule-in.
    """
    return (
        a.seq == last_seq[a.call_id]
        and a.status == CallStatus.OK.value
        and a.http_status is not None
        and 200 <= a.http_status < 300
        and a.error_type is None
    )


def _bucket(a: _Attempt) -> str:
    """R-g's bucket for an attempt no provider served."""
    if a.http_status is None:
        return "no_response"
    if 400 <= a.http_status < 500:
        return "4xx"
    if 500 <= a.http_status < 600:
        return "5xx"
    # Not one of R-g's three: a response with no provider named, such as a 2xx
    # whose body carried no routing metadata. Still non-served, so still in A,
    # and kept in a bucket of its own so the buckets sum to A.
    return "other"


def _permaslug(a: _Attempt) -> str | None:
    """
    The mixed-cell amendment's permaslug: the one hoisted in ``endpoints``, or
    failing that the routing chain's. A null is its own bucket, never a value.

    A pool that carried a ``model`` key of its own reads here as a hoisted
    permaslug: the row cannot tell the two apart, and the socket warns when
    it writes one (``socket_patch.pool_of``, #449). Never observed.
    """
    if isinstance(a.endpoints, dict) and isinstance(a.endpoints.get(HOISTED_PERMASLUG), str):
        return a.endpoints[HOISTED_PERMASLUG]
    terminal = _terminal(a.routing_chain)
    if terminal is not None and isinstance(terminal.get("model_permaslug"), str):
        return terminal["model_permaslug"]
    return None


def _terminal(chain: Any) -> dict | None:
    if isinstance(chain, list) and chain and isinstance(chain[-1], dict):
        return chain[-1]
    return None


def _pool(a: _Attempt) -> frozenset[str] | None:
    """The distinct providers of one attempt's pool, or ``None`` when none was written."""
    if not isinstance(a.endpoints, dict):
        return None
    available = a.endpoints.get("available")
    if not isinstance(available, list):
        return None
    providers = set()
    for entry in available:
        if not isinstance(entry, dict) or not isinstance(entry.get("provider"), str):
            return None
        providers.add(entry["provider"])
    return frozenset(providers)


# --------------------------------------------------------------------------
# The declaration: every numeral, from whoever runs acquisition
# --------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class Cause:
    """
    A recorded R6 cause: the commit that records it, and the cells it reaches.

    ``reaches`` is the set of ``(channel, provider)`` the commit declares. A
    commit that declares none reaches **every cell of its model, on every
    channel** (the lapsed-pass amendment), and that is ``None`` here.
    :func:`validate_declaration` canonicalises each pair and refuses anything
    else, an empty set among it: a cause that missed its cell only because of
    how a name was spelt would leave standing a pass it should lapse.
    """

    sha: str
    reaches: frozenset[tuple[str | None, str]] | None


@dataclass(frozen=True, kw_only=True)
class PinDeclaration:
    """
    What a pin read is declared against, before its first call. Every field is
    required, and none has a default, so nothing the pre-registration fixes
    can be left to a value this module chose.

    - ``model``, ``channel``, ``provider``: the acceptance cell, as its rows
      carry it (``CONTEXT.md``). ``channel`` is ``None`` for a call that asked
      for no structured output.
    - ``tolerance``: the branch of §1 in force at acquisition, which the reader
      must establish first (§1). ``alpha``: the family-wise α.
    - ``m``: R1's named count for the ``(model, channel)``. ``j``: the reserve
      slot, 0 at a cell's first evaluation.
    - ``n``: R2's declared n. Refused unless it is the binding rule's n for the
      level above, so a mis-declared n is the caller's error and never a read,
      and refused at the binding rule's equality, where zero failures at n do
      not clear rule-in (:func:`binding_n`, #442).
    - ``case_list``: the whole case list, in list order. ``cases``: the pinned
      tree's cases, from :func:`src.eval.pinned.load_pinned_cases`. The list
      must name exactly the tree's cases, so every id resolves only there.
    - ``case_list_sha256``: the digest the pre-registration registers for the
      list, over its ids joined with ``\\n``. The list is refused unless it
      reproduces it, so a reordered or substituted list never reaches a read.
    - ``re_test_cause``: for a re-test under R-i, the commit recording its
      cause; ``None`` otherwise. ``re_test_permaslug``: for a re-test whose
      cause is a permaslug change, the new permaslug, which every counted row
      must carry or be null (the mixed-cell amendment's re-test); ``None``
      otherwise. ``causes``: every recorded cause in the family that the read
      must weigh for an ended acquisition or a lapsed pass.
    - ``after_organic_rule_in``: whether this forced acquisition follows an
      organic rule-in, which decides the early stop's label (the
      forced-membership amendment's labels table).
    """

    model: Any
    channel: Any
    provider: Any
    tolerance: Fraction
    alpha: Fraction
    m: int
    j: int
    n: int
    case_list: Sequence[str]
    case_list_sha256: str
    cases: Any
    re_test_cause: str | None
    re_test_permaslug: str | None
    causes: Sequence[Cause]
    after_organic_rule_in: bool


def _sha(value: Any, *, what: str) -> str:
    if not isinstance(value, str) or not _FULL_SHA.fullmatch(value):
        raise ValueError(f"{what} is a commit named by its full 40 hex hash: {value!r}")
    return value


def _reaches(value: Any) -> frozenset[tuple[str | None, str]] | None:
    """
    A cause's reach with every name canonical, or ``ValueError``.

    The causes loop tests the cell's canonical ``(channel, provider)`` for
    membership, and a miss is silent by design: it means the cause reaches
    another cell. So an enum member, a bare provider or a pair spelt as a list
    would each miss and leave a pass standing that the cause should lapse
    (#441 round 1, W1). Each pair is a ``tuple`` of two, the channel ``None``
    or canonical, the provider canonical. Empty is refused, because a commit
    that declares no cells is ``None`` (every cell), and an empty set would
    read as the opposite.
    """
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, Collection):
        raise ValueError(f"a cause's reaches is None or a collection of (channel, provider): {value!r}")
    pairs = set()
    for pair in value:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise ValueError(f"a cause's reaches holds (channel, provider) tuples, not {pair!r}")
        channel, provider = pair
        pairs.add(
            (
                None if channel is None else canonical_name(channel, what="a cause's channel"),
                canonical_name(provider, what="a cause's provider"),
            )
        )
    if not pairs:
        raise ValueError("a cause's reaches is empty; a cause that declares no cells is None")
    return frozenset(pairs)


def validate_declaration(declaration: PinDeclaration) -> PinDeclaration:
    """
    The declaration with its names canonical, or ``ValueError``.

    Each refusal is a declaration that would otherwise read as something it is
    not: a float tolerance moves every comparison, a declared n off the binding
    rule is R2 broken, a case list longer than the tree or naming a case the
    tree lacks is a case resolved against something else, and a list shorter
    than n is the case-list amendment's stop rule.

    A declared n *on* the binding rule is refused too when zero failures at it
    do not clear rule-in, which is the rule's equality case, (1 − t)ⁿ equal to
    the level (:func:`binding_n`). Accepted, it is a declaration no outcome can
    pass: zero failures at n read FAILED, k\\* is 0, and the early stop never
    fires (#442). It is decided on :func:`bound_below` and not on
    :func:`k_star`, so this refusal and :func:`shape_pin_read`'s own k\\*
    check stand independently.
    """
    if not isinstance(declaration, PinDeclaration):
        raise ValueError(f"not a PinDeclaration: {declaration!r}")
    d = declaration
    model = canonical_name(d.model, what="model")
    channel = None if d.channel is None else canonical_name(d.channel, what="channel")
    provider = canonical_name(d.provider, what="provider")
    at = level(d.alpha, m=d.m, j=d.j)
    if isinstance(d.n, bool) or not isinstance(d.n, int):
        raise ValueError(f"n must be an int: {d.n!r}")
    binding = binding_n(d.tolerance, at)
    if d.n != binding:
        raise ValueError(
            f"declared n {d.n} is not the binding rule's n {binding} at this tolerance and level"
        )
    if not bound_below(0, d.n, d.tolerance, at):
        raise ValueError(
            f"declared n {d.n} is the binding rule's equality case: (1 − t)ⁿ equals the level "
            f"{at}, so zero failures at n do not clear rule-in and no outcome can pass. "
            "No declared n is admissible at this tolerance, alpha, m and j, since every "
            "other n is off the binding rule: the way out is numerals off equality, which "
            "is an amendment, not a different n"
        )
    require_pinned_cases(d.cases)
    if isinstance(d.case_list, (str, bytes)) or not all(isinstance(c, str) for c in d.case_list):
        raise ValueError("case_list must be a sequence of case ids")
    case_list = tuple(d.case_list)
    if len(set(case_list)) != len(case_list):
        raise ValueError("case_list names a case twice")
    if set(case_list) != set(d.cases.cases):
        raise ValueError(
            f"case_list does not name exactly the cases of tree {d.cases.tree}; "
            "a case id resolves only against the pinned tree"
        )
    digest = hashlib.sha256("\n".join(case_list).encode("utf-8")).hexdigest()
    if digest != d.case_list_sha256:
        raise ValueError(f"case_list's sha256 is {digest}, not the declared {d.case_list_sha256!r}")
    if d.n > len(case_list):
        raise ValueError(f"n {d.n} exceeds the case list's {len(case_list)} cases (the stop rule)")
    re_test_cause = None if d.re_test_cause is None else _sha(d.re_test_cause, what="re_test_cause")
    if d.re_test_permaslug is not None:
        if re_test_cause is None:
            raise ValueError("re_test_permaslug names a re-test, so it needs a re_test_cause")
        if not isinstance(d.re_test_permaslug, str):
            raise ValueError(f"re_test_permaslug is not a string: {d.re_test_permaslug!r}")
    if not isinstance(d.after_organic_rule_in, bool):
        raise ValueError(f"after_organic_rule_in must be a bool: {d.after_organic_rule_in!r}")
    if isinstance(d.causes, (str, bytes)) or not isinstance(d.causes, Collection):
        raise ValueError(f"causes is not a collection of Cause: {d.causes!r}")
    causes = []
    for cause in d.causes:
        if not isinstance(cause, Cause):
            raise ValueError(f"not a Cause: {cause!r}")
        causes.append(Cause(sha=_sha(cause.sha, what="a cause"), reaches=_reaches(cause.reaches)))
    return replace(
        d,
        model=model,
        channel=channel,
        provider=provider,
        case_list=case_list,
        re_test_cause=re_test_cause,
        causes=tuple(causes),
    )


def require_pinned_cases(cases: Any) -> Any:
    """
    ``cases`` if it was read from a pinned tree, or ``ValueError``.

    An ``isinstance`` check is enough because ``PinnedCases`` cannot be built
    except by :func:`src.eval.pinned.load_pinned_cases`: its constructor, and
    ``dataclasses.replace`` through it, raise ``TypeError`` without the
    loader's private sentinel (#444), and defining a subclass raises too
    (#483 round 2). The deliberate routes the class names as not stopped
    are the exception. So an instance here is one whose
    ``tree`` attests its text, and the guard this function enforces lives in
    the class.

    The import is deferred on purpose. ``src.eval``'s ``__init__`` loads the
    golden-set modules, and ``src/db`` serves the product path as well as the
    judge, so the repository layer takes no import-time dependency on it.
    """
    from src.eval.pinned import PinnedCases

    if not isinstance(cases, PinnedCases):
        raise ValueError("cases must be read from a pinned tree (src.eval.pinned.load_pinned_cases)")
    return cases


def require_callable(value: Any, *, what: str) -> Callable[..., Any]:
    """
    ``value`` if it can be called, or ``ValueError`` before any query. Called
    inside the shaping, a non-callable would raise in the read's ``try`` and
    come back as a failed read, a caller's bug dressed as the database's
    (#441 round 1, C9).
    """
    if not callable(value):
        raise ValueError(f"{what} must be callable: {value!r}")
    return value


def require_regime(regime: Any) -> Regime:
    if not isinstance(regime, Regime):
        raise ValueError(f"regime must be Regime.FORCED or Regime.ORGANIC, not {regime!r}")
    return regime


def require_run_ids(run_ids: Any) -> tuple[uuid.UUID, ...]:
    """The read's scope: the runs of the acquisition window. Never empty."""
    if isinstance(run_ids, (str, bytes)) or not isinstance(run_ids, Collection):
        raise ValueError(f"run_ids must be a collection of run ids: {run_ids!r}")
    ids = tuple(run_ids)
    if not ids or not all(isinstance(r, uuid.UUID) for r in ids):
        raise ValueError(f"run_ids must be a non-empty collection of UUIDs: {run_ids!r}")
    return ids


# --------------------------------------------------------------------------
# The statements
# --------------------------------------------------------------------------


def pin_read_attempts(model: str, run_ids: Collection[uuid.UUID]) -> Select:
    """
    Every attempt of the model's calls in the scope's runs, one row per
    attempt, in time order.

    **One row per attempt, not groups**, unlike the descriptive reads. The pin
    read is a sequential read: its rule-in point is the attempt that brings the
    cell to n, rule-out is a run of consecutive failures, and the early stop is
    the non-served attempt that brings A to k\\*. Each needs the order. Nothing
    is filtered in ``WHERE`` but the scope: the model, which is the cell's, and
    the runs. Channel, regime and served provider are the shaping's, so every
    row they exclude is counted, and lapse detection reads **every row of the
    model**, on every channel (the lapsed-pass amendment).

    An inner join to the call, because a model is reached only through one. In
    the pin read, an attempt this drops for having no call row is counted by
    another statement: a null ``call_id`` is a bypass, :func:`scope_bypass`'s,
    and a ``call_id`` that matches no call row is an orphan,
    :func:`scope_orphans`'s. The positive control reads this statement alone,
    so it counts neither (#540). An outer join to the run, because opening the
    run is a write that can fail while the attempt lands.
    """
    attempt = LlmAttempt.__table__.c
    call = LlmCall.__table__.c
    run = LlmRun.__table__.c
    return (
        select(
            attempt.attempt_id,
            attempt.call_id,
            attempt.run_id,
            run.commit_sha,
            attempt.seq,
            attempt.started_at,
            call.channel,
            call.case_id,
            call.status,
            call.llm_server,
            call.requested_provider,
            call.outer_deadline_declared,
            call.outer_deadline_seconds,
            attempt.metadata_header,
            attempt.served_provider,
            attempt.http_status,
            attempt.error_type,
            attempt.endpoints,
            attempt.routing_chain,
            attempt.requested_slug,
            attempt.model_alias,
            attempt.system_fingerprint,
        )
        .select_from(
            LlmAttempt.__table__.join(LlmCall.__table__, call.call_id == attempt.call_id).outerjoin(
                LlmRun.__table__, run.run_id == attempt.run_id
            )
        )
        .where(call.model == model, attempt.run_id.in_(list(run_ids)))
        .order_by(attempt.started_at, attempt.seq, attempt.attempt_id)
    )


def scope_bypass(run_ids: Collection[uuid.UUID]) -> Select:
    """
    The attempts in the scope's runs that name no call, by run and by the slug
    off the request body, the only model such an attempt can name. Either no
    wrapper was entered or the wrapper's own set-up failed
    (:class:`~src.db.repos.reads.Bypass`).
    """
    attempt = LlmAttempt.__table__.c
    return (
        select(attempt.run_id, attempt.requested_slug, func.count().label("n"))
        .where(attempt.call_id.is_(None), attempt.run_id.in_(list(run_ids)))
        .group_by(attempt.run_id, attempt.requested_slug)
        .order_by(attempt.run_id, attempt.requested_slug)
    )


def scope_orphans(run_ids: Collection[uuid.UUID]) -> Select:
    """
    The attempts in the scope's runs that name a call with no row, by run and
    by the slug off the request body (#474). That is a call write that failed,
    or one not yet made for a call still in flight; the rows cannot tell the
    two apart, and :class:`Admissibility` records the trade under
    ``orphan_clean``.

    ``llm_attempt.call_id`` has no foreign key (departure 3a), and a call write
    that fails does not raise, so an attempt can name a call that is not there.
    It is not a bypass, which is a null ``call_id``: this one names its call.
    Like a bypass it is read scope-wide and not by model, because
    it has no ``llm_call.model`` to be filtered on, and the request body's slug
    is the only model it can name. The outer join to ``llm_call`` is on its
    primary key, so it cannot multiply an attempt.
    """
    attempt = LlmAttempt.__table__.c
    call = LlmCall.__table__.c
    return (
        select(attempt.run_id, attempt.requested_slug, func.count().label("n"))
        .select_from(
            LlmAttempt.__table__.outerjoin(LlmCall.__table__, call.call_id == attempt.call_id)
        )
        .where(
            attempt.call_id.is_not(None),
            call.call_id.is_(None),
            attempt.run_id.in_(list(run_ids)),
        )
        .group_by(attempt.run_id, attempt.requested_slug)
        .order_by(attempt.run_id, attempt.requested_slug)
    )


# --------------------------------------------------------------------------
# The pin read's result
# --------------------------------------------------------------------------


class Outcome(Enum):
    """
    What a cell's acquisition reads as, each label the pre-registration's but
    one, which says that two of them cannot be told apart.

    Only ``MEMBER`` licenses anything, and only when every admissibility
    predicate holds (:attr:`PinRead.passed`). The rest are distinct on
    purpose: each was registered so that it is never quietly counted as one of
    the others.
    """

    # A forced acquisition that reached n and ruled in, its share cleared
    # (the forced-membership and lapsed-pass amendments' labels row).
    MEMBER = "member"
    # Every organic rule-in, whatever its share. It licenses nothing.
    ORGANIC_RULE_IN = "organic rule-in, not a member"
    # Reached n and did not rule in: failed under R4, for this regime.
    FAILED = "failed"
    # R5: a run of consecutive failures whose lower bound is above t.
    RULED_OUT = "ruled out"
    # The mixed-cell amendment: more than one permaslug, no cause between.
    MIXED = "mixed"
    # The lapsed-pass amendment: a pass a recorded or detected cause reached.
    LAPSED = "passed, lapsed"
    # The share-timing amendment's early stop, for a cell pinned from the start
    # and for one whose forced run follows an organic rule-in. The forced-
    # membership amendment labels them apart.
    NO_RESPONSE_UNRESOLVED = "no-response unresolved"
    RULE_IN_NO_RESPONSE_UNRESOLVED = "rule-in, no-response unresolved"
    # The lapsed-pass amendment: a cause reached the cell before R3 evaluated.
    ENDED_BY_CAUSE = "ended by cause"
    # Fewer than n served so far, and nothing else decided.
    INCOMPLETE = "incomplete"
    # R-b as amended: served nothing, so undefined and never 0/n.
    NOT_IN_POOL = "NOT_IN_POOL"
    OFFERED_NOT_SERVED = "OFFERED_NOT_SERVED"
    # The one label that is not the pre-registration's, and it is the absence
    # of one: served nothing, exposure 0, but some of the regime's pools were
    # never written, so R-b's table cannot say which zero state this is.
    SERVED_NOTHING_POOL_UNREAD = "served nothing, pool unread"


class Invariant(Enum):
    PASSED = "passed"
    FAILED = "failed"
    # Nothing to check, or not attempted because the check before it failed.
    NOT_RUN = "not run"


@dataclass(frozen=True)
class Invariants:
    """
    §6's two checks, in §6's order, run before anything is concluded.

    **First, ground truth**: every served attempt under a planted measurement
    pin on the cell's ``(model, channel)`` was served by the provider pinned.
    Read over the family's pinned rows, not the cell's alone, because it checks
    the recorder-to-socket seam and a disagreement anywhere means *attribution
    is broken, full stop*. An organic read therefore needs a planted pin in its
    scope, and without one this is *not run* and the pass is declined.

    **Then corroboration**, only once the first has passed: each counted
    attempt's ``served_provider`` equals the last element of its own routing
    chain. A counted attempt whose chain is not there to read leaves it *not
    run*, since a check that skipped rows has not passed.

    Both compare verbatim. ``only`` is documented as provider slugs and
    ``served_provider`` is OpenRouter's display name (#429), so a pin sent as a
    slug fails the first check on spelling. That is the direction that blocks
    a pin, and nothing here maps one name onto the other.
    """

    pin: Invariant
    n_pin_checked: int
    n_pin_disagree: int
    chain: Invariant
    n_chain_checked: int
    n_chain_disagree: int
    n_chain_unchecked: int

    @property
    def passed(self) -> bool:
        return self.pin is Invariant.PASSED and self.chain is Invariant.PASSED


@dataclass(frozen=True)
class Admissibility:
    """
    The predicates a pass needs, each reported, none folded into another.

    The first six are #430's five, its first split in two: regime uniform and
    no unknown regime. The next two are the condition R-g and #34 add, kept as
    their own predicates rather than read into *regime*: a deadline and a
    header condition are each part of what a cell's rows were measured under,
    and a pass taken across two of either is two conditions pooled. The last
    two are failed writes the read will not guess past: a cause it could not
    place, for want of a run's commit, and an attempt whose call row it could
    not find.

    - ``regime_uniform``: no attempt that touches the cell in scope was under
      the other regime or another routing. An attempt touches the cell when
      the cell's provider served it, was its pin, or is in its ``only`` in
      force; placing by an ``only`` that allows fallbacks assumes it is a
      hard allowlist, which is unobserved (#539). An unserved attempt of another routing with no ``only`` in force
      cannot be placed, so it touches every cell of its family, forced or
      organic (ADR 0009). An unserved *organic* attempt touches no forced
      cell: it is the organic read's, in its A.
    - ``no_unknown_regime``: no OpenRouter attempt of the ``(model, channel)``
      in scope has a routing request ``reads._only_of`` cannot read, an empty
      ``only`` among them. A null request is not one: it is another routing,
      which ``regime_uniform`` weighs (ADR 0009).
    - ``bypass_clean``: no attempt in the scope's runs has a null ``call_id``.
      Every bypass blocks; naming its cause, a wrapper never entered or one
      whose own set-up failed (#491), is the caller's.
    - ``n_declared``: the cell reached exactly its declared n, and under a pin
      went no further.
    - ``cases_match``: the counted attempts' cases are the case list's first n,
      each once.
    - ``invariants_passed``: both of §6's checks passed.
    - ``deadline_uniform``: every attempt read declared one deadline.
    - ``header_carried``: every attempt read carried the routing-metadata header.
    - ``commits_known``: every row whose descent from a cause the read asked
      had a commit to ask it of. A run with no ``commit_sha`` (a failed
      ``llm_run`` write) or with git's ``"unknown"`` in it (:func:`_has_commit`)
      cannot be placed before or after a cause, and that is counted in
      ``n_descent_unknown`` rather than read as either.
    - ``orphan_clean``: no attempt in the scope's runs names a call that has
      no row (:func:`scope_orphans`, #474). Such an attempt was made under a
      wrapper whose call write failed, so the read cannot say which model,
      channel or regime it was, and it blocks rather than guess, as
      ``commits_known`` does. It is not a bypass, and is not counted as one.
      The trade: an attempt whose call row has not landed *yet*, in a run
      still in flight, blocks too, since nothing here can tell it from one
      that never will; read after the run finishes.
    """

    regime_uniform: bool
    no_unknown_regime: bool
    bypass_clean: bool
    n_declared: bool
    cases_match: bool
    invariants_passed: bool
    deadline_uniform: bool
    header_carried: bool
    commits_known: bool
    orphan_clean: bool

    @property
    def holds(self) -> bool:
        return all(getattr(self, name) for name in self.__dataclass_fields__)

    @property
    def failing(self) -> tuple[str, ...]:
        return tuple(name for name in self.__dataclass_fields__ if not getattr(self, name))


@dataclass(frozen=True)
class Share:
    """
    The no-response share, read once, at the rule-in point or at the early stop.

    ``non_served`` over ``attempts``: under the forced regime the cell's own
    attempts, under the organic regime A over s_X + A, where A is every
    non-served organic attempt on the ``(model, channel)`` (the dilution
    amendment). ``below_tolerance`` is the exact decision at the read's level,
    ``bound`` the printed bound. An organic share decides nothing and is
    printed (the forced-membership amendment). ``buckets`` are R-g's, plus
    ``other``, and sum to ``non_served``.
    """

    non_served: int
    attempts: int
    buckets: dict[str, int]
    below_tolerance: bool
    bound: float


@dataclass(frozen=True)
class RuleOut:
    """R5: taken at the ``n``-th served attempt, on a run of ``run`` failures."""

    n: int
    run: int
    lower_bound: float


@dataclass(frozen=True)
class Lapse:
    """
    What lapsed a pass: a recorded cause's commit, or a detected permaslug.

    A detected change has no commit yet. It is to be recorded as one, with the
    default reach, and until then ``cause`` is ``None`` and ``permaslug`` names
    what was seen.
    """

    cause: str | None
    permaslug: str | None


@dataclass(frozen=True)
class Seen:
    count: int
    first: datetime
    last: datetime


@dataclass(frozen=True)
class Identity:
    """
    The mixed-cell amendment's print, over the counted attempts: each distinct
    ``requested_slug``, ``model_alias`` and permaslug with its count and first
    and last ``started_at``, then, for information only and never as a gate,
    the distinct endpoint ids and the distinct system fingerprints.
    """

    requested_slugs: dict[str | None, Seen]
    model_aliases: dict[str | None, Seen]
    permaslugs: dict[str | None, Seen]
    n_endpoint_ids: int
    system_fingerprints: tuple[str, ...]


@dataclass(frozen=True)
class Pool:
    """
    R-d's reading of the pools observed on the cell's ``(model, channel)``.

    ``providers`` is every distinct provider across every pool in scope,
    counting providers and not endpoints; ``exposure`` is the attempts of the
    read's regime whose pool offered the cell's provider (R-b as amended).
    ``n_unread`` is the attempts of the read's regime with no pool written, so
    an exposure of 0 is a known 0 only while it is 0 too.
    """

    providers: tuple[str, ...]
    n_pools: int
    exposure: int
    n_unread: int

    @property
    def no_alternative_observed(self) -> bool:
        """R-d: every observed pool holds the same one provider."""
        return len(self.providers) == 1


@dataclass(frozen=True)
class PinRead:
    """
    One acceptance cell, read under one regime.

    ``(rate, n, n_unknown_regime)`` is #7's return: ``rate`` is the failure
    rate over the ``n`` counted served attempts, ``None`` when ``n`` is 0,
    never 0/0. Beside it, everything the read excluded is a count, and every
    predicate a pass needs is in ``admissibility``. R-b's triple is
    ``(pool.exposure, n_served, n - n_failed)``, ``n_served`` counting every
    served attempt in scope and not only the counted ones. ``non_served`` is
    R-g's count by bucket, reported whatever the outcome. ``outcome`` is what the
    rows say; :attr:`passed` is whether they license a member.
    """

    cell: tuple[str, str | None, str]
    regime: Regime
    outcome: Outcome
    rate: Fraction | None
    n: int
    n_failed: int
    n_unknown_regime: int
    level: Fraction
    admissibility: Admissibility
    invariants: Invariants
    bypass: dict[tuple[uuid.UUID, str | None], int]
    orphans: dict[tuple[uuid.UUID, str | None], int]
    share: Share | None
    non_served: dict[str, int]
    n_served: int
    rule_out: RuleOut | None
    lapse: Lapse | None
    ended_by: str | None
    mixed_permaslugs: tuple[str, ...]
    identity: Identity
    pool: Pool
    n_other_regime: int
    n_before_cause: int
    n_after_rule_in_point: int
    n_no_commit: int
    n_descent_unknown: int

    @property
    def passed(self) -> bool:
        """
        **The only pass**: a member, with every admissibility predicate holding.
        A read declines it whenever any one fails.
        """
        return self.outcome is Outcome.MEMBER and self.admissibility.holds

    @property
    def label(self) -> str:
        """The outcome as the pre-registration words it, with what qualifies it."""
        if self.outcome is Outcome.LAPSED:
            what = "passed" if self.regime is Regime.FORCED else "organic rule-in"
            if self.lapse is not None and self.lapse.cause is not None:
                text = f"{what}, lapsed by cause `{self.lapse.cause}`"
            else:
                seen = None if self.lapse is None else self.lapse.permaslug
                text = f"{what}, lapsed by a detected permaslug `{seen}`"
        elif self.outcome is Outcome.ENDED_BY_CAUSE:
            text = f"ended by cause `{self.ended_by}`"
        else:
            text = self.outcome.value
        if self.pool.no_alternative_observed:
            text += "; no alternative observed"
        if self.outcome is Outcome.MEMBER and not self.admissibility.holds:
            text += "; pass declined: " + ", ".join(self.admissibility.failing)
        return text


# --------------------------------------------------------------------------
# The pin read's shaping
# --------------------------------------------------------------------------


def _seen(rows: Iterable[_Attempt], key: Callable[[_Attempt], Any]) -> dict[Any, Seen]:
    out: dict[Any, Seen] = {}
    for a in rows:
        value = key(a)
        prior = out.get(value)
        if prior is None:
            out[value] = Seen(count=1, first=a.started_at, last=a.started_at)
        else:
            out[value] = Seen(
                count=prior.count + 1,
                first=min(prior.first, a.started_at),
                last=max(prior.last, a.started_at),
            )
    return out


def _identity(counted: Sequence[_Attempt]) -> Identity:
    endpoint_ids = set()
    for a in counted:
        if isinstance(a.routing_chain, list):
            for try_ in a.routing_chain:
                if isinstance(try_, dict) and isinstance(try_.get("endpoint_id"), str):
                    endpoint_ids.add(try_["endpoint_id"])
    return Identity(
        requested_slugs=_seen(counted, lambda a: a.requested_slug),
        model_aliases=_seen(counted, lambda a: a.model_alias),
        permaslugs=_seen(counted, _permaslug),
        n_endpoint_ids=len(endpoint_ids),
        system_fingerprints=tuple(
            sorted({a.system_fingerprint for a in counted if a.system_fingerprint is not None})
        ),
    )


def _invariants(
    family: Sequence[tuple[_Attempt, _Routing, str | None]], counted: Sequence[_Attempt]
) -> Invariants:
    pinned = [(a, p) for a, kind, p in family if kind is _Routing.FORCED and a.served_provider is not None]
    n_pin_disagree = sum(a.served_provider != p for a, p in pinned)
    if n_pin_disagree:
        pin = Invariant.FAILED
    elif pinned:
        pin = Invariant.PASSED
    else:
        pin = Invariant.NOT_RUN
    n_checked = n_disagree = n_unchecked = 0
    chain = Invariant.NOT_RUN
    if pin is Invariant.PASSED:
        for a in counted:
            terminal = _terminal(a.routing_chain)
            name = None if terminal is None else terminal.get("provider_name")
            if not isinstance(name, str):
                n_unchecked += 1
                continue
            n_checked += 1
            n_disagree += name != a.served_provider
        if n_disagree:
            chain = Invariant.FAILED
        elif n_checked and not n_unchecked:
            chain = Invariant.PASSED
    return Invariants(
        pin=pin,
        n_pin_checked=len(pinned),
        n_pin_disagree=n_pin_disagree,
        chain=chain,
        n_chain_checked=n_checked,
        n_chain_disagree=n_disagree,
        n_chain_unchecked=n_unchecked,
    )


def _share(non_served: Sequence[_Attempt], served: int, tolerance: Fraction, at: Fraction) -> Share:
    k = len(non_served)
    return Share(
        non_served=k,
        attempts=served + k,
        buckets=dict(Counter(_bucket(a) for a in non_served)),
        below_tolerance=bound_below(k, served + k, tolerance, at),
        bound=upper_bound(k, served + k, at),
    )


def shape_pin_read(
    attempt_rows: Iterable[tuple[Any, ...]],
    bypass_rows: Iterable[tuple[Any, ...]],
    orphan_rows: Iterable[tuple[Any, ...]],
    *,
    declaration: PinDeclaration,
    regime: Regime,
    ancestry: Callable[[str, str], bool],
) -> PinRead:
    """
    The read, over :func:`pin_read_attempts`'s, :func:`scope_bypass`'s and
    :func:`scope_orphans`'s rows. ``orphan_rows`` has no default, as
    ``bypass_rows`` has none: a caller that did not read the orphans would
    otherwise pass on a scope it had not checked.

    ``regime`` has **no default**, here and on the repository: forced and
    organic never pool (§2), so a read that did not say which it is reading
    has no answer. ``ancestry(a, b)`` says whether commit ``a`` is ``b`` or an
    ancestor of it, and is called only when the declaration names a cause.

    ``ancestry`` is asked at most once per distinct ``(cause, commit_sha)``
    within one call (#443). R-i asks about every on-channel row, and each
    cause about every acquisition row, but a scope holds only a few commits,
    one per run, so nearly every ask repeats one. The repository's default,
    :func:`src.eval.pinned.git_is_ancestor`, answers with one
    ``git merge-base --is-ancestor`` subprocess, measured at triage at 2.1 ms
    a call: 300 calls in 0.64 s on one pair of commits 40 apart, from the
    main checkout, at load average 1.42, on 2026-12-01. Uncached, a re-test
    over 3,000 on-channel rows would be 3,000 subprocesses, about 6 s at that
    rate: a projection from the rate, not a measurement. The cache is this
    call's and dies with it, never the module's or a repository's:
    ``ancestry`` is injected, and a cache that outlived the call would
    outlive the history it describes. A raise from ``ancestry`` ends the
    shaping, and the cache ends with it, so a pair git cannot place is never
    answered: it raises out of this call as it always did.

    First, on the declaration's own numerals and before a row is built, a k\\*
    below 1 is refused in either regime: zero failures at n would not clear
    rule-in (#442). Then, in order, each step citing the pre-registration
    rather than restating it:

    1. **Scope.** Rows on the cell's channel are the family (R-e). Under a
       re-test only rows descending from its cause count (R-i); the rest are
       ``n_before_cause``. A row whose run has no commit cannot be placed
       either side, so it is in neither, it is ``n_descent_unknown``, and it
       fails ``commits_known``.
    2. **Regime**, from the server and the whole request (:class:`Regime`).
    3. **The walk**, in time order. Served attempts count until the n-th, the
       rule-in point. Under the forced regime a non-served attempt before that
       point adds to A, and the attempt that brings A to k\\* is the early stop.
    4. **Rule-out**, unrestricted, over every served attempt of the cell (R5).
    5. **The outcome**, by precedence: ruled out; then a cause between the
       acquisition's rows; then mixed; then the early stop; then an organic
       cell that served nothing; then a cause after an acquisition that had
       not reached n; then incomplete; then R3 at the declared n, at the level
       α/(m·2ʲ). A forced pass is a member if its share clears, an organic
       pass is an organic rule-in. A pass a cause reaches afterwards lapses.
    """
    regime = require_regime(regime)
    d = validate_declaration(declaration)
    require_callable(ancestry, what="ancestry")
    if d.after_organic_rule_in and regime is Regime.ORGANIC:
        raise ValueError("after_organic_rule_in describes a forced acquisition, not an organic read")
    tolerance = _probability(d.tolerance, what="tolerance")
    at = level(d.alpha, m=d.m, j=d.j)
    kstar = k_star(d.n, tolerance, at)
    if kstar < 1:
        # Behind validate_declaration's equality refusal, and unreachable
        # through it (#442). At k* = 0 zero failures at n do not clear
        # rule-in, so no read, forced or organic, can rule in. A forced run
        # also loses its early stop, which compares the count *after* an
        # append and so can never fire at 0: the run would go on past every
        # non-served attempt with nothing saying so. Refused in both regimes,
        # on the declaration's own numerals, before a row is built or
        # ``ancestry`` is called on one (#479 round 1, N3; round 2, W3, N7).
        # Through the repository the query has already run by now, so this
        # comes back as a failed read (#479 round 3, N10).
        raise ValueError(
            f"k* is {kstar} at n {d.n}: zero failures at n do not clear rule-in, "
            "so no read can rule in, and a forced run's early stop could never fire"
        )
    rows = [_Attempt(*row) for row in attempt_rows]
    position = {a.attempt_id: i for i, a in enumerate(rows)}
    last_seq = _last_seqs(rows)

    # Rows whose descent was asked and could not be told: their run has no
    # commit (#441 round 1, W2). Not knowing is never read as *does not
    # descend*; it is counted, and it blocks a pass through ``commits_known``.
    unknown_descent: set[uuid.UUID] = set()
    # One answer per distinct (cause, commit), this call's own (#443): see the
    # docstring. A raise from ``ancestry`` ends the shaping and this cache
    # with it, so *cannot tell* is never answered, least of all as *does not
    # descend*.
    answered: dict[tuple[str, str], bool] = {}

    def descends(cause: str, a: _Attempt) -> bool | None:
        if not _has_commit(a):
            unknown_descent.add(a.attempt_id)
            return None
        pair = (cause, a.commit_sha)
        if pair not in answered:
            answered[pair] = ancestry(*pair)
        return answered[pair]

    # 1. Scope.
    on_channel = [a for a in rows if a.channel == d.channel]
    if d.re_test_cause is not None:
        in_scope = [(a, descends(d.re_test_cause, a)) for a in on_channel]
        family_rows = [a for a, flag in in_scope if flag is True]
        n_before_cause = sum(flag is False for _, flag in in_scope)
    else:
        family_rows = on_channel
        n_before_cause = 0
    family = [(a, *_routing(a.llm_server, a.requested_provider)) for a in family_rows]

    # 2. Regime.
    wanted = _wanted(regime)

    def touches_cell(a: _Attempt, kind: _Routing, pinned: str | None) -> bool:
        if a.served_provider == d.provider or pinned == d.provider:
            return True
        if kind is _Routing.OTHER:
            # The ``only`` in force, through the key provider variance and
            # joint refusal group by (#471 round 4, G6; ADR 0009). An ``only``
            # in force places the attempt, served or not. That assumes
            # ``only`` is a hard allowlist even where ``allow_fallbacks`` is
            # not false, which has not been observed on OpenRouter (#539).
            _, only = _group_key(a.llm_server, a.requested_provider)
            if only is not None:
                return d.provider in only
            # OTHER is not always a pin: a null request or ``{}`` names no
            # ``only``, and a pin sent to another server was never in force.
            # Served, such an attempt is placed by its provider, above. Not
            # served, nothing places it, so it touches every cell of its
            # family, in either regime: not knowing is never read as *did not
            # touch* (#536 round 1, F1). Read as touching nothing it fell out
            # of every count, and a forced cell beside ten unserved pins sent
            # to groq read as a passed member. The trade: a null or ``{}``
            # one, organic before #473 and so no forced cell's concern, now
            # declines a forced pass. An unserved *organic* attempt still
            # touches no forced cell: it is the organic read's, in its A.
            return a.served_provider is None
        return False

    n_unknown_regime = sum(kind is _Routing.UNKNOWN for _, kind, _ in family)
    n_other_regime = sum(
        kind not in (wanted, _Routing.UNKNOWN) and touches_cell(a, kind, p) for a, kind, p in family
    )
    if regime is Regime.FORCED:
        cell = [a for a, kind, p in family if kind is _Routing.FORCED and p == d.provider]
    else:
        cell = [a for a, kind, _ in family if kind is _Routing.ORGANIC and a.served_provider == d.provider]

    # 3. The walk, on the k* refused above when below 1.
    counted: list[_Attempt] = []
    read: list[_Attempt] = []
    unserved: list[_Attempt] = []
    point: _Attempt | None = None
    early_stop = False
    for a in cell:
        read.append(a)
        if a.served_provider is not None:
            counted.append(a)
            if len(counted) == d.n:
                point = a
                break
        else:
            unserved.append(a)
            if len(unserved) == kstar:
                early_stop = True
                break
    served_cell = [a for a in cell if a.served_provider is not None]
    n_after_rule_in_point = len(served_cell) - len(counted) if point is not None else 0

    if regime is Regime.FORCED:
        share = _share(unserved, len(counted), tolerance, at) if (point or early_stop) else None
    elif point is not None:
        # The dilution amendment's A: every non-served organic attempt on the
        # (model, channel), from the first organic call to the rule-in point.
        organic_unserved = [
            a
            for a, kind, _ in family
            if kind is _Routing.ORGANIC
            and a.served_provider is None
            and position[a.attempt_id] <= position[point.attempt_id]
        ]
        read = read + organic_unserved
        share = _share(organic_unserved, len(counted), tolerance, at)
    else:
        share = None

    # R-g's count, printed beside the cell whether or not it reached n: every
    # non-served attempt of the regime in scope, organic on the whole
    # (model, channel), forced on the cell's own pin. Never a denominator.
    if regime is Regime.FORCED:
        all_unserved = [a for a in cell if a.served_provider is None]
    else:
        all_unserved = [
            a for a, kind, _ in family if kind is _Routing.ORGANIC and a.served_provider is None
        ]
    non_served = dict(Counter(_bucket(a) for a in all_unserved))

    # 4. Rule-out.
    rule_out = None
    run_length = rule_out_run(tolerance, d.alpha)
    streak = 0
    for i, a in enumerate(served_cell, start=1):
        streak = 0 if _clean(a, last_seq) else streak + 1
        if streak == run_length:
            rule_out = RuleOut(
                n=i, run=streak, lower_bound=float(_probability(d.alpha, what="alpha")) ** (1 / streak)
            )
            break

    # The pools, R-d and R-b. R-d reads the pools the router chose from, so a
    # pool under a measurement pin is left out of it: that pool is shaped by
    # our own `only`, and whether OpenRouter filters `available` by it is not
    # observed. Exposure is counted within the read's own regime.
    pools = [(a, kind, _pool(a)) for a, kind, _ in family]
    routed = [pool for _, kind, pool in pools if kind is not _Routing.FORCED and pool is not None]
    pool = Pool(
        providers=tuple(sorted({name for p in routed for name in p})),
        n_pools=len(routed),
        exposure=sum(kind is wanted and pool is not None and d.provider in pool for _, kind, pool in pools),
        n_unread=sum(kind is wanted and pool is None for _, kind, pool in pools),
    )

    # Causes the declaration records, against the attempts read so far.
    between = None  # a cause some of the rows descend from and some do not
    ended_by = None  # a cause after an acquisition that had not reached n
    lapse = None
    acquisition = [a for a in read if a in cell]
    for cause in d.causes:
        # A re-test's own cause needs no exception: R-i has already kept only
        # the rows descending from it, so it reads as recorded before.
        if cause.reaches is not None and (d.channel, d.provider) not in cause.reaches:
            continue
        # Decided over the rows whose descent is known. A row that cannot be
        # told is counted, and blocks the pass, rather than placing the cause.
        flags = [f for f in (descends(cause.sha, a) for a in acquisition) if f is not None]
        if not flags or all(flags):
            continue  # recorded before this acquisition began, or nothing to tell
        if any(flags):
            between = between or cause.sha
        elif point is None:
            ended_by = ended_by or cause.sha
        elif lapse is None:
            lapse = Lapse(cause=cause.sha, permaslug=None)

    # 5. The outcome.
    n = len(counted)
    n_failed = sum(not _clean(a, last_seq) for a in counted)
    # The mix is read over values only. A re-test of a permaslug change names
    # the new one, and a counted row carrying any other makes it mixed (the
    # mixed-cell amendment's re-test), so it joins the values read.
    values = {s for s in map(_permaslug, counted) if s is not None}
    if d.re_test_permaslug is not None and counted:
        values.add(d.re_test_permaslug)
    mixed = tuple(sorted(values))
    if rule_out is not None:
        outcome = Outcome.RULED_OUT
    elif between is not None:
        # Two permaslugs with a recorded cause between them are not a mix: the
        # cause ended the acquisition (the mixed-cell and lapsed-pass amendments).
        outcome = Outcome.ENDED_BY_CAUSE
        ended_by = between
    elif len(mixed) > 1:
        outcome = Outcome.MIXED
    elif early_stop:
        outcome = (
            Outcome.RULE_IN_NO_RESPONSE_UNRESOLVED
            if d.after_organic_rule_in
            else Outcome.NO_RESPONSE_UNRESOLVED
        )
    elif not served_cell and regime is Regime.ORGANIC:
        # R-b's table tells the two zero states apart by exposure. Exposure 0
        # over pools some of which were never written is not a known 0, so
        # neither registered state can be asserted (#441 round 1, W4).
        if pool.exposure > 0:
            outcome = Outcome.OFFERED_NOT_SERVED
        elif pool.n_unread:
            outcome = Outcome.SERVED_NOTHING_POOL_UNREAD
        else:
            outcome = Outcome.NOT_IN_POOL
    elif ended_by is not None:
        outcome = Outcome.ENDED_BY_CAUSE
    elif point is None:
        outcome = Outcome.INCOMPLETE
    elif not bound_below(n_failed, n, tolerance, at):
        outcome = Outcome.FAILED
    elif regime is Regime.ORGANIC:
        outcome = Outcome.ORGANIC_RULE_IN
    else:
        # The share needs no second test here. A forced run that reached its
        # rule-in point has A below k*, and k* is the smallest A whose bound
        # is not below t, so the share clears: *"every unresolved forced share
        # is an early stop"* (the share-timing amendment).
        outcome = Outcome.MEMBER
    if outcome in (Outcome.MEMBER, Outcome.ORGANIC_RULE_IN):
        if lapse is None:
            # Detection after a pass: any row of the model, on any channel, from
            # the acquisition's first counted attempt on, carrying a permaslug
            # other than the passed rows'. A null is no permaslug, so it is
            # never one. Passed rows that are all null carry none to match, so
            # any permaslug seen is other than theirs: the direction that
            # blocks a pin.
            passed_slug = mixed[0] if mixed else None
            start = position[counted[0].attempt_id]
            seen = sorted(
                {
                    s
                    for a in rows[start:]
                    if (s := _permaslug(a)) is not None and s != passed_slug
                }
            )
            if seen:
                lapse = Lapse(cause=None, permaslug=seen[0])
        if lapse is not None:
            outcome = Outcome.LAPSED
    else:
        lapse = None

    # The admissibility vector.
    bypass = {(run_id, slug): count for run_id, slug, count in bypass_rows}
    orphans = {(run_id, slug): count for run_id, slug, count in orphan_rows}
    invariants = _invariants(family, counted)
    deadlines = {(a.outer_deadline_declared, a.outer_deadline_seconds) for a in read}
    admissibility = Admissibility(
        regime_uniform=n_other_regime == 0,
        no_unknown_regime=n_unknown_regime == 0,
        bypass_clean=not bypass,
        # Under a pin the acquisition runs to n served calls and stops, so a
        # served attempt past the rule-in point is the cell extended (R3, R4).
        # Organic traffic goes on landing on the provider for other cells' n,
        # and an organic read licenses nothing in any case.
        n_declared=n == d.n and (regime is Regime.ORGANIC or n_after_rule_in_point == 0),
        cases_match=Counter(a.case_id for a in counted) == Counter(d.case_list[: d.n]),
        invariants_passed=invariants.passed,
        deadline_uniform=len(deadlines) <= 1 and all(declared for declared, _ in deadlines),
        header_carried=all(a.metadata_header in HEADER_CARRIED for a in read),
        commits_known=not unknown_descent,
        orphan_clean=not orphans,
    )
    return PinRead(
        cell=(d.model, d.channel, d.provider),
        regime=regime,
        outcome=outcome,
        rate=None if n == 0 else Fraction(n_failed, n),
        n=n,
        n_failed=n_failed,
        n_unknown_regime=n_unknown_regime,
        level=at,
        admissibility=admissibility,
        invariants=invariants,
        bypass=bypass,
        orphans=orphans,
        share=share,
        non_served=non_served,
        n_served=len(served_cell),
        rule_out=rule_out,
        lapse=lapse,
        ended_by=ended_by if outcome is Outcome.ENDED_BY_CAUSE else None,
        mixed_permaslugs=mixed if outcome is Outcome.MIXED else (),
        identity=_identity(counted),
        pool=pool,
        n_other_regime=n_other_regime,
        n_before_cause=n_before_cause,
        n_after_rule_in_point=n_after_rule_in_point,
        n_no_commit=sum(not _has_commit(a) for a in rows),
        n_descent_unknown=len(unknown_descent),
    )


# --------------------------------------------------------------------------
# The positive control (§7, §8)
# --------------------------------------------------------------------------


class ControlOutcome(Enum):
    """
    §8's outcome table as amended under #477, with *not run* first-class.

    The invariants are read first, as §6 orders, and a reproduction is not
    attempted unless both passed. Broken attribution and attribution that
    could not be checked are kept apart: the first says the log is wrong, the
    second only that it has not been shown right.

    *Regime unknown* is read last and replaces only *agrees* and *disagrees*:
    the verdict is withheld because the family holds an attempt whose routing
    request could not be read, which may have decided it (ADR 0010).
    """

    AGREES = "agrees in rank and direction"
    DISAGREES = "does not reproduce"
    NOT_RUN = "not run"
    ATTRIBUTION_BROKEN = "attribution is broken"
    ATTRIBUTION_UNCHECKED = "attribution not checked"
    REGIME_UNKNOWN = "regime unknown"


@dataclass(frozen=True)
class PositiveControl:
    """
    The control's rows and verdict. ``rates`` maps each named provider to
    ``(failed, calls)`` over the organic calls whose last attempt it served:
    calls on both sides, never attempts, so a retry weighs nothing. ``unserved``
    names the providers no organic call ended on. Agreement is in rank and
    direction only, never in equality of rates (§7), so nothing here compares
    a rate with a number.

    ``n_unknown_regime`` and ``n_other_routing`` count the channel's attempts
    the control read under neither regime, an unknown regime and another
    routing. Both are in no rate. ``n_unknown_regime`` above zero withholds the
    verdict, *regime unknown* where it would be *agrees* or *disagrees*, and
    ``rates`` still says what was withheld (#477, ADR 0010).
    ``n_other_routing`` decides nothing: such a request was read, as a
    different condition, and is counted so it is not dropped unseen (#473, ADR
    0009). The forced rows planted for the ground-truth check are the other
    regime, not another routing, and are in neither count.
    """

    outcome: ControlOutcome
    rates: dict[str, tuple[int, int]]
    unserved: tuple[str, ...]
    invariants: Invariants
    n_unknown_regime: int
    n_other_routing: int


def validate_control(
    channel: Any, reference: Any, comparisons: Collection[Any]
) -> tuple[str | None, str, tuple[str, ...]]:
    """The control's names, canonical, or ``ValueError`` before any query."""
    channel = None if channel is None else canonical_name(channel, what="channel")
    reference = canonical_name(reference, what="reference")
    if isinstance(comparisons, (str, bytes)) or not isinstance(comparisons, Collection):
        raise ValueError(f"comparisons is not a collection of providers: {comparisons!r}")
    others = tuple(canonical_name(c, what="comparison") for c in comparisons)
    if not others or len(set(others)) != len(others) or reference in others:
        raise ValueError(f"comparisons must be distinct, non-empty and exclude the reference: {comparisons!r}")
    return channel, reference, others


def shape_positive_control(
    attempt_rows: Iterable[tuple[Any, ...]],
    *,
    channel: Any,
    reference: Any,
    comparisons: Collection[Any],
) -> PositiveControl:
    """
    §7's control over :func:`pin_read_attempts`'s rows: on **organic** routing,
    the reference provider's failure rate is worse than every comparison's.

    **Not run** is an outcome distinct from a failed reproduction (§8): if no
    organic call ended on one of the named providers, the condition was never
    created, and the control neither passes nor fails. It is never
    retried until the provider shows up, which is the failure mode the table
    exists to close. Failures are structure failures, §7's quantity.

    **An unknown regime withholds the verdict** (#477, ADR 0010). A row whose
    routing request cannot be read is in no rate, but it may have been organic,
    so it could have turned *agrees* into *disagrees* or the reverse. One such
    row anywhere in the ``(model, channel)`` family is enough, the pin read's
    ``no_unknown_regime`` scope. **The trade:** a call that did not end on a
    named provider, because another provider or none served its last attempt,
    withholds it too, though it could not have changed the rates.
    """
    channel, reference, others = validate_control(channel, reference, comparisons)
    rows = [_Attempt(*row) for row in attempt_rows]
    last_seq = _last_seqs(rows)
    family = [(a, *_routing(a.llm_server, a.requested_provider)) for a in rows if a.channel == channel]
    named = (reference, *others)
    organic = [a for a, kind, _ in family if kind is _Routing.ORGANIC and a.served_provider in named]
    invariants = _invariants(family, organic)
    # §7's finding is a structure-failure rate, so the control counts only
    # STRUCTURE_PROBLEM, charged to its call's last attempt. A transport
    # failure is the pin read's to count, and not what 2026-08-25 observed.
    # Both sides count calls, each under the provider that served its last
    # attempt: STRUCTURE_PROBLEM never retries, so it can only be a call's
    # last attempt, and a denominator of attempts would let a provider's
    # transport retries deflate its rate (#441 round 1, W3).
    finals = [a for a in organic if a.seq == last_seq[a.call_id]]
    rates = {
        name: (
            sum(
                a.status == CallStatus.STRUCTURE_PROBLEM.value
                for a in finals
                if a.served_provider == name
            ),
            sum(a.served_provider == name for a in finals),
        )
        for name in named
    }
    missing = tuple(name for name in named if rates[name][1] == 0)
    n_unknown_regime = sum(kind is _Routing.UNKNOWN for _, kind, _ in family)
    # The ground-truth check first. *Not run* is read before the chain check is
    # required to have passed: with no organic row of a named provider there
    # is no chain to check, and the condition was simply never created. An
    # unknown regime is read last, so it replaces a verdict and nothing else.
    if Invariant.FAILED in (invariants.pin, invariants.chain):
        outcome = ControlOutcome.ATTRIBUTION_BROKEN
    elif invariants.pin is not Invariant.PASSED:
        outcome = ControlOutcome.ATTRIBUTION_UNCHECKED
    elif missing:
        outcome = ControlOutcome.NOT_RUN
    elif invariants.chain is not Invariant.PASSED:
        outcome = ControlOutcome.ATTRIBUTION_UNCHECKED
    elif n_unknown_regime:
        outcome = ControlOutcome.REGIME_UNKNOWN
    else:
        worse = all(
            Fraction(*rates[reference]) > Fraction(*rates[other]) for other in others
        )
        outcome = ControlOutcome.AGREES if worse else ControlOutcome.DISAGREES
    return PositiveControl(
        outcome=outcome,
        rates=rates,
        unserved=missing,
        invariants=invariants,
        n_unknown_regime=n_unknown_regime,
        n_other_routing=sum(kind is _Routing.OTHER for _, kind, _ in family),
    )


# --------------------------------------------------------------------------
# The acceptable set (R-d, and R4's pressure point as amended)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class AcceptableSet:
    """
    One family's members, and the observed ceiling on k.

    ``members`` are the cells whose pin read :attr:`PinRead.passed`, which
    only a forced read can. ``max_k`` is the number of distinct providers
    observed across the family's pools (R-d), printed always, so a pin with no
    choice is never presented as a choice. At 1 the k>1 reframing buys nothing.
    """

    family: tuple[str, str | None]
    members: tuple[str, ...]
    max_k: int

    @property
    def no_alternative_observed(self) -> bool:
        return self.max_k == 1


def acceptable_set(pin_reads: Iterable[PinRead]) -> AcceptableSet:
    """
    The acceptable set of one ``(model, channel)``, from its cells' pin reads,
    one read per cell, or ``ValueError``.
    """
    reads = list(pin_reads)
    if not reads:
        raise ValueError("an acceptable set is read over at least one pin read")
    families = {r.cell[:2] for r in reads}
    if len(families) != 1:
        raise ValueError(f"pin reads span more than one (model, channel): {sorted(families, key=str)}")
    # One read per cell. Two reads of one cell, a slot-0 read and its re-test
    # or a forced and an organic read, would list one provider twice among the
    # members, or let the set rest on whichever read came last. Which read is
    # the cell's current one is the caller's to say (#441 round 2, W8).
    cells = Counter(r.cell for r in reads)
    twice = sorted(cell[2] for cell, count in cells.items() if count > 1)
    if twice:
        raise ValueError(f"more than one pin read of one cell, for provider(s) {twice}; pass each cell's current read once")
    providers = {p for r in reads for p in r.pool.providers}
    return AcceptableSet(
        family=reads[0].cell[:2],
        members=tuple(sorted(r.cell[2] for r in reads if r.passed)),
        max_k=len(providers),
    )


# --------------------------------------------------------------------------
# Failure rate against difficulty (#7 read 7)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class DifficultyPoint:
    case_id: str
    quote_tokens: int
    n_served: int
    n_failed: int


@dataclass(frozen=True)
class FailureByDifficulty:
    """
    Served attempts and their failures per case, **pooled** across every model,
    channel and provider of one regime, with each case's difficulty: the token
    count of its supporting quote **at the pinned tree** (§4, as the case-text
    amendment fixes it).

    ``points`` are in difficulty order, then by case id. Nothing is binned or
    fitted: a binning would be a choice made after the rows exist, and §4
    fixed the variable so it could not be chosen to suit a gradient.

    Excluded, each attempt once, under the first ground in this order:
    ``n_unattributed`` (no call row: a bypass, or an attempt whose call row
    has not landed, and neither has a case to place),
    ``n_unknown_regime``, ``n_other_regime``, ``n_not_served`` (no provider
    served it, so it is in no rate, R-g), ``n_no_case`` (a call with no case,
    such as the product path's), and ``n_unresolved_case`` (an id the pinned
    tree does not hold, a ``synthetic:`` probe input among them).
    """

    regime: Regime
    tree: str
    points: tuple[DifficultyPoint, ...]
    n_unattributed: int
    n_unknown_regime: int
    n_other_regime: int
    n_not_served: int
    n_no_case: int
    n_unresolved_case: int


class _Served(NamedTuple):
    """
    One row of :func:`difficulty_attempts`. It carries the fields
    :func:`_clean` and :func:`_last_seqs` read, and nothing invented to look
    like a pin read's row.
    """

    call_id: uuid.UUID | None  # the call row's, so None when there is no call row
    seq: int
    case_id: str | None
    status: str | None
    llm_server: str | None
    requested_provider: Any
    served_provider: str | None
    http_status: int | None
    error_type: str | None


def difficulty_attempts(run_ids: Collection[uuid.UUID]) -> Select:
    """
    Every attempt in the scope's runs, with what attribution reads. An outer
    join, so an attempt written outside any call reaches the shaping and is
    counted there rather than dropped by the join.

    **The id selected is the call row's, ``llm_call.call_id``, not the
    attempt's.** ``llm_attempt.call_id`` has no foreign key (departure 3a), so
    an attempt can name a call whose row never landed. Its call columns are
    then NULL because the join missed, not because the recorder wrote NULL,
    and a NULL ``requested_provider`` read as a recorded one is a call that
    sent no provider object, a routing it never asked for (#471 round 1, G1;
    ADR 0009). Selecting the call row's id makes such an orphan arrive with no
    id, so the shaping counts it with the bypasses under ``n_unattributed``
    before it reads any call column, which is how ``reads.py`` derives
    ``unattributed``.
    """
    attempt = LlmAttempt.__table__.c
    call = LlmCall.__table__.c
    return (
        select(
            call.call_id,
            attempt.seq,
            call.case_id,
            call.status,
            call.llm_server,
            call.requested_provider,
            attempt.served_provider,
            attempt.http_status,
            attempt.error_type,
        )
        .select_from(LlmAttempt.__table__.outerjoin(LlmCall.__table__, call.call_id == attempt.call_id))
        .where(attempt.run_id.in_(list(run_ids)))
        .order_by(call.case_id, call.call_id, attempt.seq)
    )


def shape_failure_by_difficulty(
    rows: Iterable[tuple[Any, ...]],
    *,
    regime: Regime,
    cases: Any,
    count_tokens: Callable[[str], int],
) -> FailureByDifficulty:
    """
    ``cases`` is the pinned tree's (:func:`src.eval.pinned.load_pinned_cases`),
    and case ids resolve against it alone. ``count_tokens`` is the tokenizer
    *quote token count* is measured with. The pre-registration names the
    variable and not the tokenizer, so this read takes it rather than choose
    one. ``regime`` has no default, for the pin read's reason.
    """
    regime = require_regime(regime)
    require_pinned_cases(cases)
    require_callable(count_tokens, what="count_tokens")
    wanted = _wanted(regime)
    rows = [_Served(*row) for row in rows]
    attempts = [a for a in rows if a.call_id is not None]
    n_unattributed = len(rows) - len(attempts)
    last_seq = _last_seqs(attempts)
    counts: dict[str, list[int]] = {}
    n_unknown = n_other = n_not_served = n_no_case = n_unresolved = 0
    for a in attempts:
        kind, _ = _routing(a.llm_server, a.requested_provider)
        if kind is _Routing.UNKNOWN:
            n_unknown += 1
        elif kind is not wanted:
            n_other += 1
        elif a.served_provider is None:
            n_not_served += 1
        elif a.case_id is None:
            n_no_case += 1
        elif a.case_id not in cases.cases:
            n_unresolved += 1
        else:
            tally = counts.setdefault(a.case_id, [0, 0])
            tally[0] += 1
            tally[1] += not _clean(a, last_seq)
    points = []
    for case_id, (served, failed) in counts.items():
        tokens = count_tokens(cases.cases[case_id].supporting_quote)
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            raise ValueError(f"count_tokens returned {tokens!r} for {case_id}, not a count")
        points.append(DifficultyPoint(case_id=case_id, quote_tokens=tokens, n_served=served, n_failed=failed))
    points.sort(key=lambda p: (p.quote_tokens, p.case_id))
    return FailureByDifficulty(
        regime=regime,
        tree=cases.tree,
        points=tuple(points),
        n_unattributed=n_unattributed,
        n_unknown_regime=n_unknown,
        n_other_regime=n_other,
        n_not_served=n_not_served,
        n_no_case=n_no_case,
        n_unresolved_case=n_unresolved,
    )
