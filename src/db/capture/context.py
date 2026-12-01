"""
Which run, which call, which case — and how the socket gets to know.

Three scopes, each with a different lifetime and a different owner:

- **The run** is the process. Built once, lazily, by the first call or attempt
  row that needs it, so no entry point has to remember to open one and a script
  that never calls a model never writes a row.
- **The case** is set by whoever is iterating cases — a probe, the judge driver
  — and read by every call underneath it. It is a `contextvar` rather than an
  argument because the five stage functions take a question and an answer, not a
  case id, and threading one through five signatures to reach a log would put
  the log into the judge's API. The caller sets it with :func:`with_case`
  around each stage coroutine (#435); :data:`UNATTRIBUTED` counts the judge
  calls made without one.
- **The outer deadline** is declared by whoever imposes it, with
  :func:`deadline_in_force`, because the wrapper cannot see a ``wait_for``
  above it (#385, #435) — and declared ``None`` by every judged entry point
  that imposes none, so that *undeclared* means only *forgotten*;
  :data:`UNDECLARED_DEADLINES` counts the judge calls made without one.
- **The call** is set by the wrapper for the duration of one model call, and
  **read by the socket patch**, which otherwise sees an HTTP request with no
  idea what produced it.

``contextvars`` are the right primitive here rather than a convenience. Each
asyncio task gets its own copy of the context at creation, so eight panelists
running concurrently each see their own call id with no locking and no leakage
between them; the same mechanism works unchanged on the synchronous product
path, where there is one context and nothing to isolate.

**An attempt row with a null call id is a feature.** It means a request was made
outside any wrapper — the bypass trap 8 worries about — and this way the log
reports it instead of missing it.
"""
from __future__ import annotations

import inspect
import math
import numbers
import os
import socket
import sys
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Coroutine, Iterator, TypeVar

# `src/db/capture/context.py` -> capture -> db -> src -> the repository.
_REPO_ROOT = Path(__file__).resolve().parents[3]

_T = TypeVar("_T")


class CallTally:
    """
    What the socket saw during one call: the call's half of the header condition.

    **The one mutable thing a ``CallContext`` holds, and it is owned by one
    call.** A context is built per call by ``new_call_context``, so each call
    gets its own tally and two concurrent calls never share one. What does share
    it is everything *inside* one call, which is correct: a call's retries are
    that call's attempts.

    ``matched`` counts requests the socket captured while the call was active —
    ``llm_call.seam_matched`` — and doubles as ``seq``: the n-th match is
    attempt n. It starts at a real 0, so a call no request reached writes 0
    and not a missing value (#34). ``request_timeouts`` is the distinct
    ``request.extensions["timeout"]`` dicts seen across those attempts (#385);
    empty means no matched request, not *no limit*.

    ``write_seconds`` is the time the socket spent *after* a response or a
    raise, building and writing its rows, while this call's timer was running
    (#432, review round 2 of #448). The socket writes inline, inside the
    caller's ``ainvoke``, so without it ``llm_call.call_seconds`` would carry
    every attempt write, against design §The timed region excludes the write;
    the recorder subtracts it.

    The lock is for the sync client, which may run on several threads; asyncio
    needs none, and a few integer operations are not worth a second code path.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.matched = 0
        self.request_timeouts: list[dict] = []
        self.write_seconds = 0.0

    def count_match(self) -> int:
        """Count one matched request and return its ``seq``."""
        with self._lock:
            self.matched += 1
            return self.matched

    def spent_writing(self, seconds: float) -> None:
        """Add the socket's own seconds for one attempt's row."""
        with self._lock:
            self.write_seconds += seconds

    def saw_timeout(self, timeout: dict) -> None:
        """Publish one request's effective timeout, once per distinct value."""
        with self._lock:
            if timeout not in self.request_timeouts:
                self.request_timeouts.append(dict(timeout))


@dataclass(frozen=True)
class Deadline:
    """
    The outer deadline a caller declared for the calls underneath it (#385).

    **Three states, from two fields**, written as the two ``llm_call`` columns
    of the same meaning: declared with a bound (``True``, a positive number),
    declared none (``True``, ``None``), and undeclared (``False``, ``None``).
    *Undeclared* is the default and is never read as *no deadline*: a probe
    that forgot to declare the ``wait_for`` that cut its calls short must not
    publish them as unbounded.
    """

    declared: bool
    seconds: float | None


UNDECLARED = Deadline(declared=False, seconds=None)


@dataclass(frozen=True)
class CallContext:
    """
    What is in flight right now, as the socket will see it.

    Frozen, and replaced rather than mutated: a `contextvar` holding a mutable
    object would let one task's edit reach another's view of it, which is the
    one property the choice of `contextvars` was making. ``tally`` is the stated
    exception, and it is not one in substance: it is created with the context,
    so it is never shared between two calls (see :class:`CallTally`).
    """

    run_id: uuid.UUID
    call_id: uuid.UUID
    stage: str | None
    case_id: str | None
    deadline: Deadline = UNDECLARED
    tally: CallTally = field(default_factory=CallTally, compare=False, repr=False)


_current_call: ContextVar[CallContext | None] = ContextVar(
    "clause_and_effect_current_call", default=None
)
_current_case: ContextVar[str | None] = ContextVar(
    "clause_and_effect_current_case", default=None
)
_current_deadline: ContextVar[Deadline] = ContextVar(
    "clause_and_effect_current_deadline", default=UNDECLARED
)


def current_call() -> CallContext | None:
    """
    The call this code is running inside, or ``None``.

    **``None`` is a real answer and the socket must record it as one**: a
    request made outside any wrapper writes an attempt row with a null
    ``call_id``, which is how a bypassed wrapper reports itself.
    """
    return _current_call.get()


def current_case() -> str | None:
    """The case id set by whoever is iterating cases, if anyone is."""
    return _current_case.get()


@contextmanager
def case_context(case_id: str | None) -> Iterator[None]:
    """
    Name the case every model call underneath this belongs to.

    ``None`` is allowed and clears it — the product path has no case, and design
    §Schema says that is not a gap.

    **Not the form a judge or probe call site uses**: around a ``gather`` it
    stamps every case with the first's id. :func:`with_case` is, and says why.
    """
    token = _current_case.set(case_id)
    try:
        yield
    finally:
        _current_case.reset(token)


async def with_case(case_id: str, coro: Coroutine[object, object, _T]) -> _T:
    """
    Await ``coro`` with ``case_id`` as the case of every model call inside it.

    **The form every case-iterating call site uses, and the only one** (#21).
    A coroutine does not snapshot the context when it is created; the Task
    that ``asyncio.gather`` wraps it in copies whatever is current *then*.
    Measured on #21, two cases each:

    - ``with case_context(...)`` around the comprehension element sets nothing
      — ``[('c1', None), ('c2', None)]`` — because the coroutine has not run
      by the time the block exits;
    - one ``with`` around the whole gather stamps every case with the first's
      id — ``[('c1', 'c1'), ('c2', 'c1')]`` — silently wrong;
    - this wrapper per coroutine — ``[('c1', 'c1'), ('c2', 'c2')]``.

    It works because the context is set *inside* the coroutine this function
    returns, so it is set in whichever Task ends up running it, and the stage
    coroutine is awaited directly in that same Task. A stage that gathers in
    turn (``stage_a_twocall.decompose``) hands the case on, because its child
    Tasks copy a context that already holds it.

    **Used at every site, including the three inside** ``judge.probe_case``
    where a per-case Task already exists and a bare ``with`` would do. Nesting
    is harmless — the contextvar is set to the same value — and one shape is
    what keeps the static test that enforces it (``tests/test_case_attribution``)
    a single clause.

    A golden case is named by its ``case_id``; an input that is not one is
    named ``synthetic:<name>`` (#21). Golden ids mint as ``gdpr_art{n}_case{i}``
    (``src/eval/dataset.py``), so whether an id resolves in the golden set is
    decidable from the string.

    Raises:
        TypeError: when ``coro`` is not a coroutine — a Task or Future, say.
            One of those copied its context when it was scheduled, before this
            set the case, so its calls would write a null ``case_id`` under a
            wrap that reads as attributing them (#458). Raised at the wrap, so
            the mistake is found at its site and not later as null rows.
    """
    if not inspect.iscoroutine(coro):
        raise TypeError(
            f"with_case({case_id!r}, ...) needs an unscheduled coroutine, got "
            f"{type(coro).__name__}: a Task copied its context when it was "
            f"created, so the case set here would not reach it."
        )
    with case_context(case_id):
        return await coro


class ForgottenContext:
    """
    How many judge calls were made with one of this module's contextvars
    never set, by stage (#21, #435). Two instances, one per contextvar:
    :data:`UNATTRIBUTED` for the case, :data:`UNDECLARED_DEADLINES` for the
    outer deadline.

    **Why it exists.** Each contextvar's default is a legitimate row value —
    ``None`` is the product path's ``case_id``, and *undeclared* is what every
    product row writes — so a judge call whose caller forgot :func:`with_case`
    or :func:`deadline_in_force` writes a row that a product call could have
    written. The table cannot tell the two apart; this count, kept where the
    judge's adapter can see the difference, can. ``stage_call`` feeds both,
    and only ``stage_call``: the product path never passes through the judge's
    adapter, so it is never counted.

    **A sibling of the contextvars, not a widened** ``WriteLedger``. The ledger
    answers *are these all the rows?* — ``attempted == written + failed`` — and
    a misattributed row that landed has no place in that sum. This answers *do
    the rows say what they claim?*, a different fact with a different reader,
    and it sits here because what it counts is that this module's contextvar
    was never set.

    **First of a stage is the caller's to warn about; the rest are counted.**
    :meth:`record` says which, so the warning volume is bounded by the number
    of stages however many sites forgot. Keying on stage collapses sites —
    seven call sites in scope call ``tag_claims`` — which is accepted: the
    static test names the site, and this only has to make the forgetting loud.

    Locked for the reason :class:`RunRegistry`'s counters are: a few integer
    operations, from whatever thread or task.
    """

    def __init__(self, all_set: str, forgotten: str) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}
        self._all_set = all_set
        self._forgotten = forgotten

    def record(self, stage: str) -> bool:
        """Count one call made without the contextvar. ``True`` when it is its stage's first."""
        with self._lock:
            self._counts[stage] = self._counts.get(stage, 0) + 1
            return self._counts[stage] == 1

    def by_stage(self) -> dict[str, int]:
        """The counts so far, by stage; empty when every call had it set."""
        with self._lock:
            return dict(self._counts)

    def report(self) -> str:
        """The register's line of the seam's exit report."""
        counts = self.by_stage()
        if not counts:
            return self._all_set
        n = sum(counts.values())
        per_stage = ", ".join(f"{stage}: {k}" for stage, k in sorted(counts.items()))
        return self._forgotten.format(
            n=n, calls="call" if n == 1 else "calls", per_stage=per_stage,
        )

    def reset(self) -> None:
        with self._lock:
            self._counts = {}


# One of each per process, reset at the run boundary with `RUN` and the ledger.
UNATTRIBUTED = ForgottenContext(
    "Call log: every judge call named its case.",
    "Call log: {n} judge {calls} named no case ({per_stage}), "
    "written with a null case_id.",
)
UNDECLARED_DEADLINES = ForgottenContext(
    "Call log: every judge call declared its outer deadline.",
    "Call log: {n} judge {calls} declared no outer deadline ({per_stage}), "
    "written as undeclared.",
)


def reset_forgotten() -> None:
    """Forget both registers' counts. At the seam's run boundary, and for tests."""
    UNATTRIBUTED.reset()
    UNDECLARED_DEADLINES.reset()


def current_deadline() -> Deadline:
    """The outer deadline declared around this code, or :data:`UNDECLARED`."""
    return _current_deadline.get()


@contextmanager
def deadline_in_force(seconds: float | None) -> Iterator[None]:
    """
    Declare the outer deadline every model call underneath this runs under.

    **The wrapper cannot see an outer deadline, so the caller says it** (#385).
    ``probe_a2_panel`` cuts each cell off with an ``asyncio.wait_for`` several
    frames above :func:`~src.llm.call.llm_call`, around ``with_case``, the
    stage and ``stage_call``; nothing the wrapper can read says so, and a call that deadline cut short would otherwise be a
    ``TRANSPORT_PROBLEM`` with no bound beside it. Enter this around the
    ``wait_for`` with the same number, and the call rows carry it.

    ``None`` declares *no outer deadline*, which is a statement; not entering
    this at all leaves the calls *undeclared*, which is the absence of one.
    The two are different rows (:class:`Deadline`).

    **Where each is entered** (#435 review round 1). Every judged entry point
    declares ``None`` once, at its root, beside ``call_log_run`` — a true
    statement, not an added deadline — so that *undeclared* means only
    *forgotten*, which :data:`UNDECLARED_DEADLINES` counts and the pin read
    refuses. A bound is declared lexically around the ``wait_for`` that
    imposes it, with the same expression, and overrides the root's ``None``
    for the calls inside. ``None`` is never declared below the root: in a
    function some caller wraps in a ``wait_for``, it would overwrite that
    caller's bound. ``tests/test_case_attribution.py`` holds all three.

    **The declared bound, not the remaining budget.** A call made late under a
    90 s declaration records 90. What was left when it started is not what
    anybody chose, and comparing cells by it would compare scheduling.

    A contextvar, so a declaration made before a ``gather`` or a ``wait_for``
    reaches every call they run: their Tasks copy it.

    Raises:
        ValueError: on a bound that is not a positive finite number — at the
            declaration, so a bad value is found on the first run and before a
            model call is paid for. Zero and negatives are #385's; NaN and
            infinity are refused too, because *no bound* is spelled ``None``
            and a second spelling of it would be a state the columns lack.
            So is anything that is not a real number, ``bool`` included,
            which Python counts as one and which would otherwise record
            ``True`` as a 1-second bound (#458).
    """
    if seconds is None:
        deadline = Deadline(declared=True, seconds=None)
    else:
        if (
            isinstance(seconds, bool)
            or not isinstance(seconds, numbers.Real)
            or not (math.isfinite(seconds) and seconds > 0)
        ):
            raise ValueError(
                f"deadline_in_force({seconds!r}): a declared deadline must be a "
                f"positive, finite number of seconds; declare None for no deadline."
            )
        deadline = Deadline(declared=True, seconds=float(seconds))
    token = _current_deadline.set(deadline)
    try:
        yield
    finally:
        _current_deadline.reset(token)


@contextmanager
def call_context(context: CallContext) -> Iterator[None]:
    """
    Publish one call to the socket for the duration of the model invocation.

    ``reset`` in a ``finally`` rather than setting back to ``None``: the two
    differ when contexts nest, and the token restores whatever was there before
    rather than asserting that nothing was.
    """
    token = _current_call.set(context)
    try:
        yield
    finally:
        _current_call.reset(token)


class RunRegistry:
    """
    The process's run row, built once and written on first use.

    **Built lazily and written even more lazily.** Constructing the row shells
    out to git, so a process that never calls a model never pays for it; and the
    row is only *written* when a call or an attempt is about to be recorded —
    by the recorder or by the socket patch's writers (#432) — so a run that
    recorded nothing leaves nothing behind.

    ``written`` is set only after a successful insert. A failed one leaves the
    flag down so the next call retries — which matters because ``llm_call.run_id``
    is a foreign key, and every call row in a run whose run row never landed
    would fail too.

    **The concurrent case needs no lock.** Two panelists starting at once can
    both find ``written`` false and both insert; the statement is
    ``ON CONFLICT DO NOTHING``, so the second is a no-op. A lock would not help
    anyway — it cannot be held across the ``await`` that does the writing.

    **The seam counters are the run's half of the header condition** (#15):
    ``seam_matched`` counts every request the socket captured in this process,
    inside a call or not, and ``seam_unmatched`` every request it saw and passed
    through. They are in-process counts that the entry-point seam
    (:mod:`src.call_log_run`) writes at ``finish_run`` into the ``llm_run``
    columns of the same names. Those *do*
    take a lock — they are plain increments, held for nothing but the
    increment, and the sync client may be on any thread. ``attempts_written``
    counts the attempt rows the repository reported landed, under the same lock;
    the seam's exit report sets it against ``seam_matched`` (#433), so a
    matched request whose row was lost is a number rather than a subtraction
    nobody does. It is not written to ``llm_run``: ``COUNT(llm_attempt)`` is
    that column, and a stored copy could only disagree with it. ``unattributed`` is the
    ``seq`` of an attempt outside any call: its order among this run's
    unattributed attempts, the only order the socket can give a request it
    cannot attribute.

    **Building the row does take a lock, and not that one.** Since #432 the
    socket asks for the row from whatever thread a sync ``httpx.Client`` runs
    on, and two threads that both found no row would each build one, each with
    its own ``uuid4``: two ``run_id`` on the attempts, and one run opened (the
    first to insert wins). Measured by rev-agent-432 on #432's pull request:
    two threads behind a barrier and a 50 ms build gave two ``run_id``, 5 runs
    of 5. So :meth:`row` takes ``_build_lock`` on every call and checks under
    it, with no unlocked fast path, for the reason :mod:`src.db.engine` gives
    for its own lazy builds: a double-checked lock makes each check redundant
    alone and so untestable alone. It is a lock of its own because the build
    runs git, and holding the counters' lock across a subprocess would stall
    every count in the process behind it.
    """

    def __init__(self) -> None:
        self._row = None
        self.written = False
        self._build_lock = threading.Lock()
        self._lock = threading.Lock()
        self.seam_matched = 0
        self.seam_unmatched = 0
        self.attempts_written = 0
        self.unattributed = 0

    def count_matched(self, *, attributed: bool) -> int | None:
        """
        Count one captured request. Returns the next unattributed ``seq`` when
        the request belongs to no call, ``None`` when the call's tally gives it.
        """
        with self._lock:
            self.seam_matched += 1
            if attributed:
                return None
            self.unattributed += 1
            return self.unattributed

    def count_unmatched(self) -> None:
        """Count one request the socket saw and passed through untouched."""
        with self._lock:
            self.seam_unmatched += 1

    def count_attempt_written(self) -> None:
        """Count one attempt row the repository reported written."""
        with self._lock:
            self.attempts_written += 1

    def row(self):
        """The ``LlmRun`` for this process, built once, on first ask, by one thread."""
        with self._build_lock:
            if self._row is None:
                self._row = _build_run_row()
            return self._row

    def reset(self) -> None:
        """Forget the run. For tests, and for a process starting a second run."""
        with self._build_lock:
            self._row = None
        self.written = False
        with self._lock:
            self.seam_matched = 0
            self.seam_unmatched = 0
            self.attempts_written = 0
            self.unattributed = 0


def _build_run_row():
    """
    One row describing this process: where it ran, from what code, and when.

    Imported inside the function for the same reason everything heavy in this
    package is: ``chunk_store`` costs 0.181s and the models pull SQLAlchemy, and
    a process that logs nothing should pay neither.
    """
    from src.clause_and_effect.chunking.chunk_store import git_state
    from src.db.models import LlmRun

    commit, dirty_paths = git_state(_REPO_ROOT)
    return LlmRun(
        run_id=uuid.uuid4(),
        entry_point=_entry_point(),
        commit_sha=commit,
        # The paths, not a boolean — departure 1. An empty list is a clean tree
        # and `["<git unavailable>"]` reads as dirty, which is what `git_state`
        # intends: an unverifiable tree should never look reproducible.
        git_dirty_paths=dirty_paths,
        started_at=datetime.now(timezone.utc),
        hostname=socket.gethostname(),
    )


def _entry_point() -> str:
    """
    What was run, as a name rather than a path.

    ``sys.argv[0]`` is the script; under ``python -m`` it is the module's file
    and under an interactive interpreter it is empty, which is why the fallback
    exists rather than letting a ``NOT NULL`` column decide. The basename and
    not the full path: the path is this machine's, and `hostname` already
    records which machine that was.
    """
    argv0 = sys.argv[0] if sys.argv else ""
    return os.path.basename(argv0) or "<interactive>"


# One registry per process, for the same reason the engines are process-wide:
# every writer in the process belongs to one run.
RUN = RunRegistry()


def reset_run() -> None:
    """Forget the process's run. For tests."""
    RUN.reset()