"""
The analysis reads as methods: each joins one statement builder to one shaping
function and hands both to the call log's ``read``.

These ten were methods of :class:`~src.call_log.repos.call_log.AsyncCallLog` and
:class:`~src.call_log.repos.call_log.SyncCallLog` until #587. The log is to move to
``ai-common`` and the analysis stays, so the log offers one public ``read`` and
knows nothing of what is asked. **What a read promises is therefore the log's**:
one snapshot for every statement, a failure counted in the log's ledger and
returned as ``None``, an interrupt counted and raised, nothing booked while the
log is disabled.

**A malformed parameter raises, before any query.** ``attempts_per_call``
raises ``ValueError`` on an ``llm_server`` that is not a name,
``joint_refusal`` on a malformed candidate set, and the reads of #430
(:mod:`src.log_analysis.pin_read`) on a malformed declaration, regime, scope or
name. That is the caller's bug, raised where it was made, and reads are not on
a judged call's path. The pin read's ``regime`` has no default, so omitting it
is a ``TypeError`` at the call site.

Two classes, written out twice, for the log's own reason: the bodies differ only
by ``await`` and by the pin read's ``off_loop`` (#443), and either alternative
hides which path a reader is on.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from src.call_log.repos import AsyncCallLog, SyncCallLog
import src.call_log_run  # noqa: F401 — registers the settings the log's gate reads (#588)
from src.log_analysis import pin_read as pins
from src.log_analysis import reads


def _git_is_ancestor(ancestor: str, descendant: str) -> bool:
    """Deferred, so importing the analysis runs no git and loads nothing more."""
    from src.eval.pinned import git_is_ancestor

    return git_is_ancestor(ancestor, descendant)


class AsyncLogAnalysis:
    """The reads on :class:`~src.call_log.repos.call_log.AsyncCallLog`. Every method is a coroutine."""

    def __init__(self, log: AsyncCallLog | None = None) -> None:
        self._log = AsyncCallLog() if log is None else log

    # --- the descriptive acceptance reads (#429) ---------------------------
    # Each is a statement builder and a shaping function from `reads`, joined
    # here. **A failed read returns ``None``** (`AsyncCallLog.read` says why).

    async def attempts_per_call(self, *, llm_server: Any) -> reads.AttemptsPerCall | None:
        """Raises ``ValueError`` on an ``llm_server`` that is not a name, before any query."""
        server = reads.canonical_name(llm_server, what="llm_server")
        return await self._log.read(
            lambda: [reads.attempts_per_call()],
            lambda rows: reads.shape_attempts_per_call(rows, llm_server=server),
            what="attempts per call",
        )

    async def bypass_by_entry_point(self) -> reads.Bypass | None:
        return await self._log.read(
            lambda: [reads.bypass_by_entry_point()], reads.shape_bypass, what="bypass count"
        )

    async def true_cost_per_run(self) -> dict[uuid.UUID, reads.RunCost] | None:
        return await self._log.read(
            reads.true_cost_per_run, reads.shape_true_cost, what="true cost per run"
        )

    async def joint_refusal(
        self, *, candidate_sets: Mapping[Any, Iterable[Collection[str]]]
    ) -> reads.JointRefusal | None:
        """Raises ``ValueError`` on a malformed candidate set, before any query."""
        named = reads.validate_candidate_sets(candidate_sets)
        return await self._log.read(
            lambda: [reads.joint_refusal()],
            lambda rows: reads.shape_joint_refusal(rows, candidate_sets=named),
            what="joint refusal",
        )

    async def provider_variance(self) -> reads.ProviderVariance | None:
        return await self._log.read(
            lambda: [reads.provider_variance()],
            reads.shape_provider_variance,
            what="provider variance",
        )

    async def generation_id_agreement(self) -> reads.IdAgreement | None:
        return await self._log.read(
            lambda: [reads.generation_id_agreement()],
            reads.shape_generation_id_agreement,
            what="generation-id agreement",
        )

    async def identity_floor(self) -> reads.IdentityFloor | None:
        return await self._log.read(
            lambda: [reads.identity_floor()], reads.shape_identity_floor, what="identity floor"
        )

    # --- the pin read and the reads that share its case resolution (#430) ---
    # Each validates its parameters before any query, so a caller's bug raises
    # to the caller, and a failed read is `None` and counted, as above.

    async def pin_read(
        self,
        *,
        declaration: pins.PinDeclaration,
        regime: pins.Regime,
        run_ids: Collection[uuid.UUID],
        ancestry: Callable[[str, str], bool] | None = None,
    ) -> pins.PinRead | None:
        """
        One acceptance cell under one regime. ``regime`` has **no default**:
        forced and organic never pool, so omitting it is a ``TypeError`` at
        the call site. ``ancestry`` defaults to git's, read in the shaping, so
        a git that cannot answer costs the read and not the caller.

        **The shaping runs in a worker thread**, through ``asyncio.to_thread``,
        and not on the event loop (#443). Its ``ancestry`` calls block: git's
        is a subprocess, measured at triage at 2.1 ms a call (300 calls in
        0.64 s, load average 1.42, 2026-12-01). The shaping asks once per
        distinct ``(cause, commit_sha)``, which keeps that to a few calls, but
        this process runs concurrent panelists on its loop, and a blocking
        call there makes them take turns with no error to say so
        (``docs/design/llm-call-log.md``, trap 1). A caller's ``ancestry``
        therefore runs off the calling thread. A shaping that raises in the
        thread still costs the read, counted, as on the loop. Only this read
        is shaped off the loop, because only its blocking is measured. The
        difficulty read also runs a callable the caller injects,
        ``count_tokens``, and still shapes on the loop: whether that blocks
        has not been measured, and #443 did not change it.
        :class:`SyncLogAnalysis` has no loop to block and shapes in place.

        A caller that cancels this read while it shapes, on a deadline say,
        ends the await and not the thread: git's subprocesses run on to an
        answer, or a raise, that nobody reads or logs. Before #443 the shaping could not be
        interrupted halfway. That is accepted, as this read has no production
        caller yet. The read itself is counted as failed, once, when the cancel
        ends the await, and the cancel propagates (#526); until then it was
        counted neither ran nor failed.

        A git that hangs holds its worker, cancelled or not, for
        ``src.eval.pinned.GIT_TIMEOUT_SECONDS`` (#482). It is then killed and
        raises, which ends the shaping, so one hang costs one bound and, with
        nobody having cancelled, the read, counted as failed. The bound matters
        past this read. The worker is one of the loop's shared executor, which
        ``getaddrinfo`` also uses. ``asyncio.run``'s shutdown waits for it up
        to 300 s (``THREAD_JOIN_TIMEOUT``, Python 3.13), then warns and
        returns, and the interpreter's exit joins it with no bound. All of that
        still holds for what the timeout does not reach: a caller's own
        ``ancestry``, and the two hangs ``src.eval.pinned._git`` names.
        """
        regime = pins.require_regime(regime)
        declared = pins.validate_declaration(declaration)
        scope = pins.require_run_ids(run_ids)
        is_ancestor = (
            _git_is_ancestor if ancestry is None else pins.require_callable(ancestry, what="ancestry")
        )
        return await self._log.read(
            lambda: [
                pins.pin_read_attempts(declared.model, scope),
                pins.scope_bypass(scope),
                pins.scope_orphans(scope),
            ],
            lambda attempts, bypass, orphans: pins.shape_pin_read(
                attempts, bypass, orphans, declaration=declared, regime=regime, ancestry=is_ancestor
            ),
            what="pin read",
            off_loop=True,
        )

    async def positive_control(
        self,
        *,
        model: Any,
        channel: Any,
        reference: Any,
        comparisons: Collection[Any],
        run_ids: Collection[uuid.UUID],
    ) -> pins.PositiveControl | None:
        """§7's control on organic rows; *not run* is its own outcome (§8)."""
        name = reads.canonical_name(model, what="model")
        channel, reference, others = pins.validate_control(channel, reference, comparisons)
        scope = pins.require_run_ids(run_ids)
        return await self._log.read(
            lambda: [pins.pin_read_attempts(name, scope)],
            lambda rows: pins.shape_positive_control(
                rows, channel=channel, reference=reference, comparisons=others
            ),
            what="positive control",
        )

    async def failure_rate_against_difficulty(
        self,
        *,
        regime: pins.Regime,
        run_ids: Collection[uuid.UUID],
        cases: Any,
        count_tokens: Callable[[str], int],
    ) -> pins.FailureByDifficulty | None:
        """
        #7's read 7, pooled across cells of one regime, cases resolved only in
        ``cases``' pinned tree. ``regime`` has no default, as for the pin read.
        """
        regime = pins.require_regime(regime)
        scope = pins.require_run_ids(run_ids)
        pins.require_pinned_cases(cases)
        pins.require_callable(count_tokens, what="count_tokens")
        return await self._log.read(
            lambda: [pins.difficulty_attempts(scope)],
            lambda rows: pins.shape_failure_by_difficulty(
                rows, regime=regime, cases=cases, count_tokens=count_tokens
            ),
            what="failure rate against difficulty",
        )


class SyncLogAnalysis:
    """The reads on :class:`~src.call_log.repos.call_log.SyncCallLog`."""

    def __init__(self, log: SyncCallLog | None = None) -> None:
        self._log = SyncCallLog() if log is None else log

    # --- the descriptive acceptance reads (#429); see AsyncLogAnalysis ----

    def attempts_per_call(self, *, llm_server: Any) -> reads.AttemptsPerCall | None:
        """Raises ``ValueError`` on an ``llm_server`` that is not a name, before any query."""
        server = reads.canonical_name(llm_server, what="llm_server")
        return self._log.read(
            lambda: [reads.attempts_per_call()],
            lambda rows: reads.shape_attempts_per_call(rows, llm_server=server),
            what="attempts per call",
        )

    def bypass_by_entry_point(self) -> reads.Bypass | None:
        return self._log.read(
            lambda: [reads.bypass_by_entry_point()], reads.shape_bypass, what="bypass count"
        )

    def true_cost_per_run(self) -> dict[uuid.UUID, reads.RunCost] | None:
        return self._log.read(
            reads.true_cost_per_run, reads.shape_true_cost, what="true cost per run"
        )

    def joint_refusal(
        self, *, candidate_sets: Mapping[Any, Iterable[Collection[str]]]
    ) -> reads.JointRefusal | None:
        """Raises ``ValueError`` on a malformed candidate set, before any query."""
        named = reads.validate_candidate_sets(candidate_sets)
        return self._log.read(
            lambda: [reads.joint_refusal()],
            lambda rows: reads.shape_joint_refusal(rows, candidate_sets=named),
            what="joint refusal",
        )

    def provider_variance(self) -> reads.ProviderVariance | None:
        return self._log.read(
            lambda: [reads.provider_variance()],
            reads.shape_provider_variance,
            what="provider variance",
        )

    def generation_id_agreement(self) -> reads.IdAgreement | None:
        return self._log.read(
            lambda: [reads.generation_id_agreement()],
            reads.shape_generation_id_agreement,
            what="generation-id agreement",
        )

    def identity_floor(self) -> reads.IdentityFloor | None:
        return self._log.read(
            lambda: [reads.identity_floor()], reads.shape_identity_floor, what="identity floor"
        )


    # --- the pin read and the reads that share its case resolution (#430) ---
    # See AsyncLogAnalysis. Each validates its parameters before any query, so a caller's bug raises
    # to the caller, and a failed read is `None` and counted, as above.

    def pin_read(
        self,
        *,
        declaration: pins.PinDeclaration,
        regime: pins.Regime,
        run_ids: Collection[uuid.UUID],
        ancestry: Callable[[str, str], bool] | None = None,
    ) -> pins.PinRead | None:
        """
        One acceptance cell under one regime. ``regime`` has **no default**:
        forced and organic never pool, so omitting it is a ``TypeError`` at
        the call site. ``ancestry`` defaults to git's, read in the shaping, so
        a git that cannot answer costs the read and not the caller.
        """
        regime = pins.require_regime(regime)
        declared = pins.validate_declaration(declaration)
        scope = pins.require_run_ids(run_ids)
        is_ancestor = (
            _git_is_ancestor if ancestry is None else pins.require_callable(ancestry, what="ancestry")
        )
        return self._log.read(
            lambda: [
                pins.pin_read_attempts(declared.model, scope),
                pins.scope_bypass(scope),
                pins.scope_orphans(scope),
            ],
            lambda attempts, bypass, orphans: pins.shape_pin_read(
                attempts, bypass, orphans, declaration=declared, regime=regime, ancestry=is_ancestor
            ),
            what="pin read",
        )

    def positive_control(
        self,
        *,
        model: Any,
        channel: Any,
        reference: Any,
        comparisons: Collection[Any],
        run_ids: Collection[uuid.UUID],
    ) -> pins.PositiveControl | None:
        """§7's control on organic rows; *not run* is its own outcome (§8)."""
        name = reads.canonical_name(model, what="model")
        channel, reference, others = pins.validate_control(channel, reference, comparisons)
        scope = pins.require_run_ids(run_ids)
        return self._log.read(
            lambda: [pins.pin_read_attempts(name, scope)],
            lambda rows: pins.shape_positive_control(
                rows, channel=channel, reference=reference, comparisons=others
            ),
            what="positive control",
        )

    def failure_rate_against_difficulty(
        self,
        *,
        regime: pins.Regime,
        run_ids: Collection[uuid.UUID],
        cases: Any,
        count_tokens: Callable[[str], int],
    ) -> pins.FailureByDifficulty | None:
        """
        #7's read 7, pooled across cells of one regime, cases resolved only in
        ``cases``' pinned tree. ``regime`` has no default, as for the pin read.
        """
        regime = pins.require_regime(regime)
        scope = pins.require_run_ids(run_ids)
        pins.require_pinned_cases(cases)
        pins.require_callable(count_tokens, what="count_tokens")
        return self._log.read(
            lambda: [pins.difficulty_attempts(scope)],
            lambda rows: pins.shape_failure_by_difficulty(
                rows, regime=regime, cases=cases, count_tokens=count_tokens
            ),
            what="failure rate against difficulty",
        )
