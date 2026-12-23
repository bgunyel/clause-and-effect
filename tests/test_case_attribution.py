"""
Case attribution and the deadline in force (#435): ``with_case``,
``deadline_in_force``, the two forgotten-context registers, and the static net
that holds both at every call site in scope.

**Observed at the call row.** Each test drives :func:`src.call_log.call.llm_call`
(or the judge's :func:`~src.eval.sufficiency.llm.stage_call` over it) with a
fake runnable, and reads what reached the repository boundary, which is a list.
The log is enabled through the gate's own inputs, as ``test_db_capture``'s
``wrapper`` fixture does, so nothing here can reach a database.

Expected values are literals: the case ids, the deadline columns, the warning
text and the report line.
"""
import asyncio
import collections
import logging
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.call_log import engine as engine_module
from src.call_log.capture import context as context_module
from src.call_log.capture import recorder
from src.call_log.capture.context import (
    deadline_in_force, reset_run, with_case, with_deadline, without_deadline,
)
from src.call_log.models import LlmRun
from src.call_log.call import llm_call, llm_call_sync

RUN_ID = uuid.UUID("77777777-7777-4777-8777-777777777777")
WHEN = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
MODEL_PARAMS = {"model": "deepseek-v4-flash-0731", "model_provider": "openrouter"}


@pytest.fixture(autouse=True)
def _clean_run():
    reset_run()
    yield
    reset_run()


@pytest.fixture
def rows(monkeypatch):
    """Enable the log through the gate's inputs and collect call rows in a list."""
    collected = []

    async def record_call(row):
        collected.append(row)
        return True

    def record_call_sync(row):
        collected.append(row)
        return True

    monkeypatch.setattr(engine_module, "_under_pytest", lambda: False)
    monkeypatch.setattr(
        engine_module, "get_settings",
        lambda: SimpleNamespace(DB_URL=SimpleNamespace(get_secret_value=lambda: "postgresql://h/d")),
    )
    monkeypatch.setattr(recorder, "record_call", record_call)
    monkeypatch.setattr(recorder, "record_call_sync", record_call_sync)
    monkeypatch.setattr(
        context_module, "_build_run_row",
        lambda: LlmRun(
            run_id=RUN_ID, entry_point="probe.py", commit_sha="c6cf492",
            git_dirty_paths=[], started_at=WHEN, hostname="workstation",
        ),
    )
    return collected


class _Runnable:
    """A built runnable that yields to the loop once, so gathered calls interleave."""

    async def ainvoke(self, prompt):
        await asyncio.sleep(0)
        message = SimpleNamespace(content="{}", response_metadata={}, usage_metadata={})
        return {"raw": message, "parsed": object(), "parsing_error": None}

    def invoke(self, prompt):
        message = SimpleNamespace(content="{}", response_metadata={}, usage_metadata={})
        return {"raw": message, "parsed": object(), "parsing_error": None}


async def _one(prompt: str, stage: str = "A2"):
    return await llm_call(
        _Runnable(), prompt, model_params=MODEL_PARAMS, stage=stage, metadata={"prompt": prompt},
    )


# --------------------------------------------------------------------------
# with_case
# --------------------------------------------------------------------------


def test_gathered_calls_under_with_case_each_carry_their_own_case(rows):
    """
    The shape #21 measured: a ``with`` around a gather stamps every case with
    the first's id; ``with_case`` per coroutine gives each its own.
    """
    async def main():
        await asyncio.gather(
            with_case("gdpr_art5_case1", _one("p1")),
            with_case("gdpr_art6_case2", _one("p2")),
            with_case("synthetic:a2_examples_3", _one("p3")),
        )

    asyncio.run(main())

    assert {row.call_metadata["prompt"]: row.case_id for row in rows} == {
        "p1": "gdpr_art5_case1",
        "p2": "gdpr_art6_case2",
        "p3": "synthetic:a2_examples_3",
    }
    assert len({row.call_id for row in rows}) == 3


def test_with_case_returns_the_coroutine_s_own_value_and_clears_after(rows):
    async def main():
        result = await with_case("gdpr_art5_case1", _one("p1"))
        return result, context_module.current_case()

    result, after = asyncio.run(main())

    assert rows[0].case_id == "gdpr_art5_case1"
    assert result.cost is None
    assert after is None


def test_with_case_re_raises_and_still_clears(rows):
    class Boom(Exception):
        pass

    async def fails():
        raise Boom()

    async def main():
        with pytest.raises(Boom):
            await with_case("gdpr_art5_case1", fails())
        return context_module.current_case()

    assert asyncio.run(main()) is None


def test_with_case_refuses_a_task_that_already_copied_its_context(rows):
    """
    A Task snapshots the context when it is created, so a case set by
    ``with_case`` afterwards would not reach it and its row would read null
    under a wrap that looks right (#458). Refused at the call itself, not when
    its result is awaited (#435 review round 2): under
    ``gather(..., return_exceptions=True)`` a refusal raised on await became a
    list element while the Task ran on.
    """
    async def main():
        task = asyncio.ensure_future(_one("early"))
        with pytest.raises(TypeError):
            with_case("gdpr_art5_case1", task)
        await task

    asyncio.run(main())

    assert [r.case_id for r in rows] == [None]


# --------------------------------------------------------------------------
# deadline_in_force
# --------------------------------------------------------------------------


def _call(flavour: str, runnable=None):
    runnable = runnable or _Runnable()
    if flavour == "async":
        return asyncio.run(llm_call(runnable, "p", model_params=MODEL_PARAMS, stage="A2"))
    return llm_call_sync(runnable, "p", model_params=MODEL_PARAMS, stage="generate")


@pytest.mark.parametrize("flavour", ["async", "sync"])
def test_an_undeclared_deadline_reaches_the_row_as_undeclared(rows, flavour):
    _call(flavour)

    assert (rows[0].outer_deadline_declared, rows[0].outer_deadline_seconds) == (False, None)


@pytest.mark.parametrize("flavour", ["async", "sync"])
def test_a_deadline_declared_none_reaches_the_row_as_declared_with_no_bound(rows, flavour):
    with deadline_in_force(None):
        _call(flavour)

    assert (rows[0].outer_deadline_declared, rows[0].outer_deadline_seconds) == (True, None)


@pytest.mark.parametrize("flavour", ["async", "sync"])
def test_a_declared_bound_reaches_the_row_as_that_bound(rows, flavour):
    with deadline_in_force(90):
        _call(flavour)

    assert (rows[0].outer_deadline_declared, rows[0].outer_deadline_seconds) == (True, 90.0)


@pytest.mark.parametrize(
    "seconds", [0, -1, -0.5, float("nan"), float("inf"), True, False, "90", 10**400],
)
def test_a_bound_that_is_not_a_positive_finite_number_raises_before_any_call(rows, seconds):
    """
    #385: a declaration of 0 or less raises at the declaration, so the bug is
    found on the first run and before a model call is paid for. NaN and
    infinity too: *no bound* is spelled ``None``, and a second spelling of it
    would be a fourth state the three-state columns cannot hold. A ``bool``,
    which Python counts as a number, and a string are refused as ``ValueError``
    too, so a bound is either recorded as what it says or refused (#458). So is
    an ``int`` past the float range, which ``float()`` refuses with
    ``OverflowError`` (#435 review round 2).
    """
    invoked = []

    class Spy(_Runnable):
        async def ainvoke(self, prompt):
            invoked.append(prompt)
            return await super().ainvoke(prompt)

    with pytest.raises(ValueError):
        with deadline_in_force(seconds):
            _call("async", Spy())

    assert invoked == []
    assert rows == []


def test_the_declared_bound_is_recorded_and_not_the_remaining_budget(rows):
    """
    The wrapper cannot see how much of the budget is left, and must not try:
    a call made late under a 90 s declaration records 90, not what remained.
    """
    async def main():
        with deadline_in_force(90):
            await asyncio.sleep(0.01)
            await _one("late")

    asyncio.run(main())

    assert rows[0].outer_deadline_seconds == 90.0


def test_an_inner_declaration_is_undone_on_exit(rows):
    with deadline_in_force(90):
        with deadline_in_force(30):
            _call("sync")
        _call("sync")
    _call("sync")

    assert [(r.outer_deadline_declared, r.outer_deadline_seconds) for r in rows] == [
        (True, 30.0), (True, 90.0), (False, None),
    ]


def test_gathered_calls_inherit_the_declaration_they_were_gathered_under(rows):
    """``asyncio.wait_for`` and ``gather`` run the call in a Task that copies the context."""
    async def main():
        with deadline_in_force(240):
            await asyncio.wait_for(
                asyncio.gather(with_case("gdpr_art5_case1", _one("p1")),
                               with_case("gdpr_art6_case2", _one("p2"))),
                timeout=240,
            )

    asyncio.run(main())

    assert [(r.outer_deadline_declared, r.outer_deadline_seconds) for r in rows] == [
        (True, 240.0), (True, 240.0),
    ]


# --------------------------------------------------------------------------
# with_deadline: a bound imposed and declared in one act
# --------------------------------------------------------------------------


def test_with_deadline_records_its_bound_wherever_its_coroutine_is_awaited(rows):
    """
    N1 of #435 review round 2, at run time. Built inside a root's ``None``
    and awaited after it, or built and awaited outside any declaration, the
    call records the bound ``with_deadline`` imposed: the declaration is made
    where the coroutine runs, not where it was written.
    """
    async def main():
        with deadline_in_force(None):
            pending = with_deadline(120, _one("built inside, awaited after"))
        await pending
        await with_deadline(30, _one("outside any declaration"))

    asyncio.run(main())

    assert [(r.call_metadata["prompt"], r.outer_deadline_declared, r.outer_deadline_seconds)
            for r in rows] == [
        ("built inside, awaited after", True, 120.0),
        ("outside any declaration", True, 30.0),
    ]


def test_with_deadline_imposes_the_deadline_it_declares():
    class Slow(_Runnable):
        async def ainvoke(self, prompt):
            await asyncio.sleep(5)

    async def main():
        await with_deadline(0.01, llm_call(Slow(), "p", model_params=MODEL_PARAMS, stage="A2"))

    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(main())


@pytest.mark.parametrize("seconds", [None, 0, -1, float("inf"), True, "90", 10**400])
def test_with_deadline_refuses_a_bad_bound_at_the_call_and_closes_the_coroutine(seconds):
    async def never():
        raise AssertionError("ran")

    coro = never()

    with pytest.raises(ValueError):
        with_deadline(seconds, coro)

    assert coro.cr_frame is None  # closed, so never reported as never awaited


def test_with_deadline_says_where_no_deadline_is_declared():
    """``None`` is refused with the message that names the root's declaration, not as a non-number."""
    async def never():
        pass

    coro = never()

    with pytest.raises(ValueError, match=r"declare no deadline at the root with without_deadline"):
        with_deadline(None, coro)


def test_a_refusal_closes_the_coroutines_the_refused_one_holds():
    """
    #459: ``with_deadline(0, with_case("c", stage(...)))`` used to close the
    outer coroutine only, and Python then reported the stage's as never
    awaited. Every unstarted coroutine held as an argument is closed with it.
    """
    async def stage():
        raise AssertionError("ran")

    inner = stage()

    with pytest.raises(ValueError):
        with_deadline(0, with_case("c", inner))

    assert inner.cr_frame is None


async def _run_one(c):
    return c


async def _run_all(*cs):
    return cs


@pytest.mark.parametrize("hold", [
    lambda wc: _run_one(wc),  # the control: held directly in a local
    lambda wc: _run_all(wc),  # in a `*args` tuple (#460 item 8, measured)
    lambda wc: _run_one([wc]),
    lambda wc: _run_one({wc}),
    lambda wc: _run_one({"k": wc}),
    lambda wc: _run_one({wc: "k"}),  # a key (#499 review round 7)
    lambda wc: _run_one([("k", {"k": wc})]),  # containers inside containers
], ids=["local", "tuple", "list", "set", "dict-value", "dict-key", "nested"])
def test_a_refusal_closes_the_coroutines_held_inside_containers(hold):
    """
    #460 item 8: ``with_deadline(0, run_all(with_case("c", stage())))``
    reported both coroutines as never awaited, because only a coroutine held
    directly in a frame's locals was closed. Tuples, lists, sets and dict
    values are looked inside too, transitively.
    """
    async def stage():
        raise AssertionError("ran")

    inner = stage()
    wrapped = with_case("c", inner)

    with pytest.raises(ValueError):
        with_deadline(0, hold(wrapped))

    assert (wrapped.cr_frame, inner.cr_frame) == (None, None)


@pytest.mark.parametrize("refuse", [
    lambda pending: with_deadline(60, pending),
    lambda pending: with_case(pending, "gdpr_art5_case1"),  # the swapped-argument path
], ids=["with_deadline", "with_case"])
def test_a_refused_argument_that_is_not_a_coroutine_is_not_looked_inside(refuse):
    """
    #499 review round 1: ``with_deadline(60, pending)``, ``pending`` a list of
    coroutines the caller still holds, closed ``pending[0]`` once the walk
    into containers (#460 item 8) ran from the argument itself. Only what a
    refused *coroutine* holds is looked inside.
    """
    async def stage():
        raise AssertionError("ran")

    pending = [stage()]

    with pytest.raises(TypeError):
        refuse(pending)

    assert inspect.getcoroutinestate(pending[0]) == "CORO_CREATED"
    pending[0].close()


def test_a_refusal_leaves_what_a_closure_captured_alone():
    """
    #499 review round 2: on 3.13 an unstarted frame's locals include its free
    variables, and walking them closed a ``pending`` list the refused
    ``runner()`` had captured, never been handed. Only parameters are walked.
    """
    async def stage():
        raise AssertionError("ran")

    pending = [stage(), stage()]

    async def runner():
        return await asyncio.gather(*pending)

    with pytest.raises(ValueError):
        with_deadline(0, runner())

    assert [inspect.getcoroutinestate(c) for c in pending] == ["CORO_CREATED", "CORO_CREATED"]
    for c in pending:
        c.close()


class _Batch(dict):
    async def run(self):
        return await asyncio.gather(*self.values())


@pytest.mark.parametrize("make", [
    lambda c: _Batch(a=c).run(),
    lambda c: _gather_list(collections.deque([c])),
], ids=["dict-subclass-as-self", "deque"])
def test_a_refusal_looks_inside_the_named_container_types_only(make):
    """
    #499 review round 3: ``_Batch(dict)``, passed as ``self``, had its
    coroutines closed; a subclass may run code when iterated, and is an
    object, not a container handed over. Exact types only, as the docstring
    names them; a deque is not one either.
    """
    async def stage():
        raise AssertionError("ran")

    held = stage()

    with pytest.raises(ValueError):
        with_deadline(0, make(held))

    assert inspect.getcoroutinestate(held) == "CORO_CREATED"
    held.close()


async def _every_kind(a, /, b, *args, k, **kw):
    return a, b, args, k, kw


async def _captures(c):
    return await (lambda: c)()  # a parameter that is also a closure's cell


async def _gather_list(cs):
    return cs


_PENDING_DEFAULT: list = []


async def _defaulted(cs=_PENDING_DEFAULT):
    return cs


@pytest.mark.parametrize("hand, count", [
    (lambda c: _every_kind(c[0], c[1], c[2], k=c[3], z=c[4]), 5),
    (lambda c: _captures(c[0]), 1),
    # A list passed as an argument was handed to run, and is closed (#460 item 8).
    (lambda c: _gather_list(list(c)), 2),
    # The trade: a default is in the frame as though passed, and nothing on
    # the coroutine reaches the function whose default it is.
    (lambda c: (_PENDING_DEFAULT.extend(c), _defaulted())[1], 1),
], ids=["every-parameter-kind", "parameter-in-a-cell", "a-list-argument", "a-default"])
def test_a_refusal_closes_what_every_kind_of_parameter_holds(hand, count):
    async def stage():
        raise AssertionError("ran")

    held = [stage() for _ in range(count)]

    try:
        with pytest.raises(ValueError):
            with_deadline(0, hand(held))
    finally:
        _PENDING_DEFAULT.clear()

    assert [inspect.getcoroutinestate(c) for c in held] == ["CORO_CLOSED"] * count


def test_with_deadline_refuses_a_task_at_the_call(rows):
    async def main():
        task = asyncio.ensure_future(_one("early"))
        with pytest.raises(TypeError):
            with_deadline(30, task)
        await task

    asyncio.run(main())

    assert [(r.outer_deadline_declared, r.outer_deadline_seconds) for r in rows] == [(False, None)]


# --------------------------------------------------------------------------
# without_deadline: the root's declaration, as a coroutine wrapper
# --------------------------------------------------------------------------


def test_without_deadline_declares_none_wherever_its_coroutine_runs(rows):
    """
    R3-1 of #435 review round 3, at run time: the root's ``main()`` built in
    one place and run in another is declared, because the declaration is made
    inside the coroutine ``without_deadline`` returns.
    """
    async def main():
        coros = [without_deadline(_one("appended, run later"))]
        await asyncio.gather(*coros)
        await without_deadline(with_deadline(30, _one("a bound below the root")))

    asyncio.run(main())

    assert [(r.call_metadata["prompt"], r.outer_deadline_declared, r.outer_deadline_seconds)
            for r in rows] == [
        ("appended, run later", True, None),
        ("a bound below the root", True, 30.0),
    ]


def test_without_deadline_refuses_a_task_at_the_call(rows):
    async def main():
        task = asyncio.ensure_future(_one("early"))
        with pytest.raises(TypeError):
            without_deadline(task)
        await task

    asyncio.run(main())

    assert [(r.outer_deadline_declared, r.outer_deadline_seconds) for r in rows] == [(False, None)]


# --------------------------------------------------------------------------
# Nested declarations: never looser than the bound already in force
# --------------------------------------------------------------------------


def _deadline_of(rows):
    return [(r.call_metadata["prompt"], r.outer_deadline_declared, r.outer_deadline_seconds)
            for r in rows]


@pytest.mark.parametrize("outer, inner, recorded", [
    (30, 120, 30.0),
    (120, 30, 30.0),
    (60, 60, 60.0),
])
def test_a_nested_bound_records_the_tighter_of_the_two(rows, outer, inner, recorded):
    """
    R5-1 of #435 review round 5: the call is cut off by whichever bound fires
    first, so the row records the tighter one, in either nesting order.
    """
    asyncio.run(with_deadline(outer, with_deadline(inner, _one("nested"))))

    assert _deadline_of(rows) == [("nested", True, recorded)]


def test_a_bound_survives_a_cell_that_declares_its_own_looser_one(rows):
    """The review's probe: ``without_deadline(with_deadline(30, cell()))``, ``cell`` declaring 120."""
    async def cell():
        return await with_deadline(120, _one("leaf"))

    asyncio.run(without_deadline(with_deadline(30, cell())))

    assert _deadline_of(rows) == [("leaf", True, 30.0)]


def test_no_deadline_inside_a_bound_records_the_bound(rows):
    """``without_deadline`` below a bound cannot claim *no deadline*; and the root's *none* stands alone."""
    async def main():
        await with_deadline(90, without_deadline(_one("none inside a bound")))
        await without_deadline(_one("none at the root"))

    asyncio.run(main())

    assert _deadline_of(rows) == [
        ("none inside a bound", True, 90.0),
        ("none at the root", True, None),
    ]


def test_the_tighter_bound_is_undone_with_its_declaration(rows):
    with deadline_in_force(30):
        with deadline_in_force(120):
            _call("sync")
        with deadline_in_force(None):
            _call("sync")
    with deadline_in_force(120):
        _call("sync")

    assert [(r.outer_deadline_declared, r.outer_deadline_seconds) for r in rows] == [
        (True, 30.0), (True, 30.0), (True, 120.0),
    ]


# --------------------------------------------------------------------------
# with_case refuses a case id that names no case
# --------------------------------------------------------------------------


@pytest.mark.parametrize("case_id", ["", None, 5, SimpleNamespace(case_id="gdpr_art5_case1")])
def test_with_case_refuses_a_case_id_that_is_not_a_non_empty_str(case_id):
    """
    R5-2 of #435 review round 5. ``""`` passes ``stage_call``'s ``is None``
    test while naming no case; ``None`` reads as the product path's; and a
    ``TestCase`` passed for its ``case_id`` reaches the row write, which fails
    and loses the call row. Refused at the call, with the coroutine closed.
    """
    async def stage():
        raise AssertionError("ran")

    coro = stage()

    with pytest.raises(TypeError, match="needs a non-empty str case id"):
        with_case(case_id, coro)

    assert coro.cr_frame is None


def test_with_case_closes_both_arguments_when_they_are_swapped():
    async def stage():
        raise AssertionError("ran")

    coro = stage()

    with pytest.raises(TypeError):
        with_case(coro, "gdpr_art5_case1")

    assert coro.cr_frame is None


# --------------------------------------------------------------------------
# The two forgotten-context registers
# --------------------------------------------------------------------------


@pytest.fixture
def judged(rows):
    """
    ``stage_call`` over the same fake, with the registers fresh before and
    after. Declared ``None`` unless the test says otherwise, as every judged
    entry point is at its root.
    """
    from src.call_log.capture.context import reset_forgotten
    from src.eval.sufficiency.llm import stage_call

    reset_forgotten()

    async def call(stage: str, case_id: str | None = None, declared: bool = True):
        coro = stage_call(_Runnable(), "p", model_params=MODEL_PARAMS, stage=stage)
        if case_id is not None:
            coro = with_case(case_id, coro)
        if not declared:
            return await coro
        with deadline_in_force(None):
            return await coro

    yield call
    reset_forgotten()


def judge_records(caplog):
    return [
        (r.levelname, r.getMessage())
        for r in caplog.records if r.name == "src.eval.sufficiency.llm"
    ]


def test_an_unattributed_stage_call_warns_once_per_stage_and_counts_the_rest(judged, caplog):
    from src.call_log.capture.context import UNATTRIBUTED, UNDECLARED_DEADLINES

    async def main():
        for stage in ("A2", "A2", "B", "A2"):
            await judged(stage)

    with caplog.at_level(logging.INFO, logger="src.eval.sufficiency.llm"):
        asyncio.run(main())

    assert judge_records(caplog) == [
        ("WARNING", "stage A2: a judge call was made with no case set; wrap the "
                    "stage's coroutine in with_case(case_id, ...). Further "
                    "unattributed A2 calls are counted, not logged."),
        ("WARNING", "stage B: a judge call was made with no case set; wrap the "
                    "stage's coroutine in with_case(case_id, ...). Further "
                    "unattributed B calls are counted, not logged."),
    ]
    assert UNATTRIBUTED.by_stage() == {"A2": 3, "B": 1}
    assert UNDECLARED_DEADLINES.by_stage() == {}


def test_an_undeclared_stage_call_warns_once_per_stage_and_counts_the_rest(judged, caplog):
    """
    The deadline's backstop (#435 review round 1): every judged entry point
    declares at its root, so an undeclared judge call is a forgotten
    declaration, and the run says so.
    """
    from src.call_log.capture.context import UNATTRIBUTED, UNDECLARED_DEADLINES

    async def main():
        for stage in ("C", "A2", "C"):
            await judged(stage, "gdpr_art5_case1", declared=False)

    with caplog.at_level(logging.INFO, logger="src.eval.sufficiency.llm"):
        asyncio.run(main())

    assert judge_records(caplog) == [
        ("WARNING", "stage C: a judge call was made under no declared outer "
                    "deadline; run main() under without_deadline(...) at the entry "
                    "point, or impose the deadline with with_deadline(seconds, ...). "
                    "Further undeclared C calls are counted, not logged."),
        ("WARNING", "stage A2: a judge call was made under no declared outer "
                    "deadline; run main() under without_deadline(...) at the entry "
                    "point, or impose the deadline with with_deadline(seconds, ...). "
                    "Further undeclared A2 calls are counted, not logged."),
    ]
    assert UNDECLARED_DEADLINES.by_stage() == {"C": 2, "A2": 1}
    assert UNATTRIBUTED.by_stage() == {}


def test_a_case_wrapped_declared_stage_call_is_neither_warned_nor_counted(judged, rows, caplog):
    from src.call_log.capture.context import UNATTRIBUTED, UNDECLARED_DEADLINES

    async def main():
        await judged("A2", "gdpr_art5_case1")
        await with_deadline(90, judged("C", "synthetic:a2_examples_1", declared=False))

    with caplog.at_level(logging.INFO, logger="src.eval.sufficiency.llm"):
        asyncio.run(main())

    assert judge_records(caplog) == []
    assert UNATTRIBUTED.by_stage() == {}
    assert UNDECLARED_DEADLINES.by_stage() == {}
    assert (UNATTRIBUTED.total(), UNDECLARED_DEADLINES.total()) == (2, 2)
    assert [r.case_id for r in rows] == ["gdpr_art5_case1", "synthetic:a2_examples_1"]


def test_the_product_path_is_never_counted(judged):
    """``llm_call_sync`` does not pass through the judge's adapter, so it cannot be seen."""
    from src.call_log.capture.context import UNATTRIBUTED, UNDECLARED_DEADLINES

    _call("sync")
    _call("async")

    assert UNATTRIBUTED.by_stage() == {}
    assert UNDECLARED_DEADLINES.by_stage() == {}
    assert (UNATTRIBUTED.total(), UNDECLARED_DEADLINES.total()) == (0, 0)


@pytest.mark.parametrize("register, made, forgotten, line", [
    ("UNATTRIBUTED", {}, {}, "Call log: no judge call was made, so no case was checked."),
    ("UNATTRIBUTED", {"A2": 2}, {}, "Call log: every judge call named its case (2 of 2)."),
    ("UNATTRIBUTED", {"A2": 1, "C": 5}, {"A2": 3, "B": 1},
     "Call log: 4 of 10 judge calls named no case (A2: 3, B: 1), written with a null case_id."),
    ("UNATTRIBUTED", {}, {"C": 1},
     "Call log: 1 of 1 judge call named no case (C: 1), written with a null case_id."),
    ("UNDECLARED_DEADLINES", {}, {},
     "Call log: no judge call was made, so no outer deadline was checked."),
    ("UNDECLARED_DEADLINES", {"B": 7}, {},
     "Call log: every judge call declared its outer deadline (7 of 7)."),
    ("UNDECLARED_DEADLINES", {}, {"B": 2, "A1": 1},
     "Call log: 3 of 3 judge calls declared no outer deadline (A1: 1, B: 2), "
     "written as undeclared."),
])
def test_the_registers_report_lines(register, made, forgotten, line):
    """
    Every call is counted and the forgotten ones by stage; a run that made no
    judge call says so rather than that every one was in order (#435 review
    round 2).
    """
    from src.call_log.capture import context
    from src.call_log.capture.context import reset_forgotten

    reset_forgotten()
    for counts, was_forgotten in ((made, False), (forgotten, True)):
        for stage, n in counts.items():
            for _ in range(n):
                getattr(context, register).observe(stage, forgotten=was_forgotten)

    assert getattr(context, register).report() == line
    reset_forgotten()


def test_the_first_forgotten_call_of_a_stage_is_counted_as_well_as_logged():
    """``observe`` counts every call, and answers *first* only for a stage's first forgotten one."""
    from src.call_log.capture.context import UNATTRIBUTED, reset_forgotten

    reset_forgotten()
    answers = [
        UNATTRIBUTED.observe("A2", forgotten=False),
        UNATTRIBUTED.observe("A2", forgotten=True),
        UNATTRIBUTED.observe("A2", forgotten=True),
        UNATTRIBUTED.observe("B", forgotten=True),
    ]

    assert answers == [False, True, False, True]
    assert (UNATTRIBUTED.total(), UNATTRIBUTED.by_stage()) == (4, {"A2": 2, "B": 1})
    reset_forgotten()


# --------------------------------------------------------------------------
# The static net: every stage call site in scope is case-wrapped (#21), and
# every model call in scope runs under a declared outer deadline (#385)
# --------------------------------------------------------------------------
#
# Two phases, one scope.
#
# **Phase 1 derives the stage entry points**: the module-level functions whose
# own body makes a direct `stage_call(` call. There is no list: a sixth stage
# is covered the day it calls `stage_call`. The derivation is deliberately
# **non-transitive** — "functions that call a stage function" closes upward
# through `stage_a_twocall.decompose` → `judge.probe_case` → `judge.main` with
# no fixed point below the entry point, where wrapping means nothing. So
# `stage_a_twocall.decompose` is not an entry point; its two calls are *sites*,
# caught by clause 2, and the wrap there is where case identity, unpacked away
# from the stages for blinding, is re-attached for the log.
#
# Phase 1 reads every module under `src/` and `scripts/`, so what it cannot
# name is reported over all of them, not only the governed scope: a
# `stage_call` call outside a module-level function's own body, and
# `stage_call` named other than as a callee — `stage_call.__call__(...)`,
# `partial(stage_call, ...)` — which a call-keyed derivation does not read as
# one (#499 review round 2). The six lookup rules of clause 4 stay in the
# governed scope: outside it they refuse benign uses (`Model.__table__` in
# `src/call_log/repos/`, the capture layer's frame reads), so a stage under `src/`
# but outside `src/eval/` that reaches `stage_call` by a computed name,
# `getattr(llm, 'stage_call')`, is one phase 1 cannot name, and is open.
#
# **Clause 2**: a call to an entry point may appear only as the coroutine
# argument of a call to `with_case` — its second positional argument, or
# `coro=`. An argument, not a block body, so it is one structural property.
# `decompose` names two functions (`stage_a` and `stage_a_twocall`); names are
# resolved to their defining module, so the two are told apart, and both are
# stage calls either way.
#
# **Clause 3**: nothing in scope calls `llm_call` or `llm_call_sync` except
# `src/eval/sufficiency/llm.py`. This is **not a second net; it is the premise
# under which phase 1 is exhaustive**, because phase 1 keys on the one name
# `stage_call`. Delete it and the derivation silently narrows. Both count
# calls, so neither the two wrappers nor `stage_call` may be named in scope
# other than as a call's callee, outside that adapter (#460 item 6):
# `functools.partial(llm_call, ...)`, `g = stage_call` and
# `stage_call.__call__(...)` are calls no clause reads. Every clause that
# reads a use reads the inner part of a dotted name as one too (#499 review
# round 1), so a stage called as `tag_claims.__call__(...)` is a reference.
#
# **The deadline clauses (#435 review rounds 1–3, ADR 0007).** A declaration
# in scope takes one form: a coroutine wrapper that declares inside the
# coroutine it returns — `with_deadline(seconds, coro)` for a bound, which it
# also imposes, and `without_deadline(coro)` for none, at a root. A `with`
# block declares for the code written inside it, and a contextvar is read where
# a coroutine runs; three spellings of a coroutine built in a block and run
# after it were each measured green against a check of the block. A wrapper
# has no outside for a coroutine to escape to. Three properties:
#
# - **Clause 4, no other form.** No outer-deadline primitive is named in
#   scope, and neither is `deadline_in_force`. Primitives are recognised by
#   **the object a name resolves to**, not its spelling, so
#   `asyncio.timeouts.timeout` is `asyncio.timeout`: `wait_for`, `timeout`,
#   `timeout_at` and `Timeout`; anyio's `fail_after`, `move_on_after`,
#   `fail_at` and `move_on_at`; and, when given a timeout or a deadline (a
#   keyword, in every signature here), `asyncio.wait`, `asyncio.as_completed`
#   and anyio's `CancelScope`. A reference that is not a call —
#   `partial(asyncio.wait, timeout=5)` — is refused, since its arguments
#   cannot be read, and so is a call to one of the last three that carries a
#   `**` splat (#460 item 7); a `*` splat cannot carry a keyword. Every
#   primitive, not only those that reach a stage: a reachability question
#   would be one more derivation to be wrong.
#
#   **A module the net reads is reached by a dotted name**, since only a
#   dotted name says which attribute is read (#460 item 2 and its review).
#   That is an `asyncio` or `anyio` module or a submodule of either, any
#   module under `src/` or `scripts/` and the packages above one, `src`
#   itself among them — where the stages and the wrappers are —
#   `importlib`, `sys` and `builtins`, which hold the lookup tools, and
#   `__main__` and `__mp_main__`, the script's own namespace under the name it
#   runs as, which no resolver can place: importing either is refused
#   outright (#499 review round 3). Refused, by six rules rather than a list
#   of tools (#499 review round 1). The rules that name an attribute read it
#   in every spelling: `x.a`, `from x import a`, `getattr`, `hasattr`,
#   `setattr` or `delattr(x, "a")` through any spelling of the tool the
#   resolver reads, and `vars(x)["a"]` or `x.__dict__["a"]` — one triple,
#   (owner, attribute, read or write), that `_attribute_accesses` builds, so
#   a rule cannot read fewer spellings than another (#499 review round 5,
#   class F; `test_every_attribute_rule_reads_every_spelling` is the matrix):
#   - such a module used as a value — passed to `getattr`, `vars`,
#     `inspect.getmembers` or any call, stored, annotated — or written over:
#     an attribute of it, or of anything in it, assigned or deleted
#     (`asyncio.wait_for = fake`, `del context.with_case`), after which every
#     use elsewhere is still read as the original (#499 review round 4).
#     Excepted is a plain
#     `x = module` alias at module level or in a function that the resolver
#     recorded as that module: it reads aliases in one pass, so an alias of an
#     alias bound deeper in the tree (`b = a` before the `if` that binds `a =
#     asyncio`) is never recorded, and is refused (#499 review round 3). In a
#     class body one is reached as `K.m`, which it does not follow, so the
#     two kinds of binding there that bind a read name are refused: such an
#     alias, and any import (`class K: from asyncio import wait_for`);
#   - a dunder attribute of such a module or of anything in one,
#     `asyncio.__dict__`, `stage_call.__call__` and `from asyncio import
#     __dict__` among them; and an attribute of anything named at run time,
#     `getattr(asyncio.Timeout, k)` or `getattr(g, k)` on a local — when the
#     name is computed, nothing says it is not a namespace attribute (#499
#     review round 6). The trade: a plain `getattr(obj, k)` is refused too;
#     none is used in scope;
#   - a string literal, str or bytes, that begins with the name of such a
#     module followed by a separator or nothing — `'asyncio'`,
#     `'src.call_log.call'`, `'asyncio:wait_for'`, and the spellings the resolvers
#     also accept, `'asyncio:'`, `'asyncio..wait_for'`, `'.asyncio'`, a
#     trailing newline (#499 review round 7: matched as a prefix, not against
#     one spelling of the whole name) — or a path to anything under `src/`
#     or `scripts/`, a directory included, whatever it is given to: `import_module`, `__import__`,
#     `sys.modules`, `pkgutil.resolve_name`, `pydoc.locate`, `find_spec`,
#     `eval`, a namespace's key. The exceptions read nothing: the left side
#     of `in sys.modules`, and a string compared with `__name__` (`if
#     __name__ == "__main__"`);
#   - a name computed at run time, given to the lookups that take one:
#     `import_module` and `__import__` on a computed name or a relative one
#     (`package`, `level`), and `sys.modules` used other than by a literal
#     key or an `in` test, a write such as `sys.modules |= {k: fake}` included;
#   - a namespace of a file's names, whose keys are names: `globals()`,
#     `locals()`, a bare `vars()`, `__builtins__`, a function's
#     `__globals__`, a frame's `f_globals`, `f_locals` and `f_builtins`, by
#     any spelling and, as a string, whatever tool takes it
#     (`operator.attrgetter('f_globals')`); and
#     `eval`, `exec` and `compile`, which run names out of a string. A bare
#     one of these names is the builtin wherever it is, and so is one under
#     an alias imported from `builtins` (`from builtins import eval as ev`);
#     binding one anywhere in the file is refused: "unbound here" read off
#     the file-wide table let an import of `vars` in one function turn the
#     check off in every other (#499 review round 4). And the import roots
#     the resolver assumes, `sys.path`, `sys.meta_path` and `sys.path_hooks`,
#     used at all;
#   - `import_module`, `__import__`, `globals`, `locals`, `vars` and the four
#     reflection tools named other than as a call's callee
#     (`partial(importlib.import_module, x)`, `sa = setattr`), or called with
#     a `*` or `**` splat, whose arguments cannot be read (`getattr(*(g, k))`,
#     `globals(*())`; #499 review round 7).
#   Each refuses a benign use too — `asyncio.__name__`,
#   `sys.modules[__name__]`, a log line that is exactly `'src.eval'` — and
#   none is used in scope: of 2617 str and bytes literals in the 33 governed
#   files when written, none named a read module or a namespace attribute,
#   and none of those files used a dunder attribute of a read module, a
#   namespace, `eval`, a class-body import or `sys.path`. (A dunder attribute
#   of anything else, `type(exc).__name__`, is used 13 times, and is not one
#   of these.)
#
#   **Left open, measured permitted**: a name computed at run time given to
#   a resolver the fourth rule does not name — `pkgutil.resolve_name(name)`,
#   `pydoc.locate(name)` — and a module returned by a call that takes no
#   name, `inspect.getmodule(f)` or a search of `gc.get_objects()`; a path
#   built at run time given to a loader, `runpy.run_path(str(here /
#   'llm.py'))`; and, filed as #500, a read module reached as an attribute of
#   another module (`os.sys.modules`, `importlib.sys.modules`). A star import
#   of one is refused, with every star import (`_star_imports`). And, of the
#   attribute rules, a dunder, a write or a computed attribute on a read
#   member given to a tool other than the four reflection builtins —
#   `operator.attrgetter('__dict__')`, `inspect.getattr_static`,
#   `object.__setattr__` — since only a namespace attribute is refused by its
#   string: a dunder string is used benignly in scope (`'__unparseable__'`);
#   code run from a string by anything but `eval`, `exec` and `compile` —
#   `timeit.timeit(src)`, `cProfile.run(src)`, `pdb.run(src)`,
#   `code.InteractiveInterpreter().runsource(src)` among them: the rule is
#   that the net reads no code inside a string, and those three are refused
#   by name, not because the list is whole (#499 review round 8);
#   and an import root changed other than through `sys`, by a path computed
#   at run time (`site.addsitedir(d)`; a literal one under `src/` is refused
#   by its string) or `PYTHONPATH` in a child's environment.
#
#   **Not recognised**: a deadline built by hand — `loop.call_later(t,
#   task.cancel)`, a sleep raced against the call — has no name to resolve,
#   and is what the runtime register is for; nor a deadline set on a
#   `CancelScope` after it is built, `scope.deadline = t` (#500).
# - **Clause 5, coverage.** Every path from a root to a stage site crosses a
#   wrapper: a use is *declared* when it is called, and its call reaches a
#   wrapper's coroutine argument through nothing but calls that only *create*
#   a coroutine — a module-level `async def` with no decorator, no other
#   binding of its name in its file of any kind, and no write to it from any
#   file, `with_case`, or the two wrappers. A decorator, a later `f =
#   wrap(f)`, `def`, `class` or decorated `async def` of the name, or
#   `module.f = ...` elsewhere may put a function that runs code under the
#   name; checked by name, since two `def`s of one name are one dotted target
#   (#499 review rounds 3 and 4). Anything else on the way may run code at once, outside the
#   declaration: `without_deadline(ensure_future(main()))` schedules a Task
#   in the caller's context before the wrapper's coroutine starts. A
#   module-level function *reaches undeclared* when its own body uses an entry
#   point, or a function that reaches undeclared, undeclared; a *root* use — at
#   module level, in a class, a nested function or a lambda — of either is a
#   violation. A library function with no caller (`stage_a_twocall.decompose`)
#   reaches undeclared and is no violation until something calls it.
# - **Clause 6, `without_deadline` only at a root**: at module level, or in a
#   function nothing in the tree calls or names — another function, or
#   module-level code — except as `asyncio.run(f(...))`, which starts the
#   process. *No deadline* is a statement about the whole process, true only
#   where nothing above can impose one. The clause reads calls, so
#   `without_deadline` named other than as a callee is refused
#   (`partial(without_deadline)`, `without_deadline.__call__(c)`). Since round 5 the runtime no longer
#   lets a nested declaration loosen a bound (`deadline_in_force` keeps the
#   tighter), so a `without_deadline` below a bound records the bound. This
#   clause is now what names the site, as clause 2 does beside the case
#   register, and the runtime is the guarantee.
#
# A use in a nested function, a lambda or a class is a root; a coroutine built
# outside a wrapper and passed in by name is not read as inside it; a sync
# helper between a call and a wrapper (`without_deadline(make(main()))`) is
# not read through. Each is a refusal, not a permission, when benign. What
# stays permitted is a coroutine that awaits a Task created *outside* the
# wrapper that runs it: the Task copied the context it was created in, and no
# clause follows a Task from creation to await. So is an `async def` helper
# that stores the coroutine it is given instead of awaiting it — `await
# without_deadline(enqueue(main()))`, the stored `main()` gathered after — which
# is read through as create-only, and whose rows record *undeclared* (#460
# item 1, ADR 0007).
#
# **The scope is `src/eval/` and `scripts/`**, and a scope is not an exemption
# list: it names the directories the rule governs. Most stage calls in the tree
# are unit tests calling stages against fakes, which would be testing the
# boundary rather than the stage if forced to wrap. It is read from disk, not
# from the git index, so a probe not yet staged is governed too (#458).
#
# **Names are resolved to their defining module, transitively** (#435 review
# round 1). Within a file: imports, aliases (`import ... as`), relative imports
# (from a package `__init__` too), a module-level `x = y` alias, and a binding
# from anywhere in the file, deferred imports included. One target is kept per
# name per file: of the imports, the one read last — breadth-first, so a
# deferred import outranks a module-level one — then a module-level `def`,
# `class` or alias over any import, and a function's alias only where nothing
# else binds the name. So a name bound to two different targets reads as one
# of them at every use, and a module-level `from asyncio import timeout` used
# in one function read as `scripts.util`'s when another function imported
# that one (#460 item 3, measured). Such a name is refused in a governed file,
# over three of the four kinds of binding the resolver reads — imports,
# module-level `def`s and `class`es, and `x = y` aliases; a parameter, a loop
# target or a nested `def` is no binding it reads, and is not compared here;
# of a name the resolver binds, it is refused, below. The
# fourth, a star import, binds names no check here lists — of a module outside
# the pool, names the resolver cannot know either — so a star import is
# refused in every file the pool reads (#499 review round 3, class E: a
# deferred `from scripts.util import timeout` won over a star's asyncio
# `timeout`, and the twice-bound check, not reading stars, saw one binding).
# There were none in the pool when written, and the refusal closes #500's
# `from asyncio import *` with it. A module-level `__getattr__` (PEP 562)
# answers names the same way, by any binding kind, and is refused in every
# file the pool reads for the same reason (`_module_getattrs`, #499 review
# round 8); there were none. And a name the resolver binds may not be
# bound again in its file by any site it does not read — a parameter, a
# type parameter (`async def cell[with_case](c)`, #499 review round 6), a
# store it cannot resolve, a loop target, a nested `def`, an `except ... as`
# — since its table is one per file and a claim about a scope read off it is
# unchecked: `def cell(c, with_case=fake)` read `with_case` as the wrapper,
# and clause 2 reported its site wrapped (#499 review round 4). The same holds
# of every other pool module a governed name is resolved *through*, for the
# name it is read for there, since its table is a premise of the resolution:
# there, two targets, a site the table does not read that binds the module's
# attribute (at module scope, or under `global`), or an alias the resolver did
# not record is refused (#499 review round 7). Over the whole pool that would
# refuse 32 benign bindings; over those hops, none. Left open: a hop module
# that binds the name only by a site no table reads — `timeout =
# getattr(asyncio, 'timeout')` — where the resolution stops at the module,
# with the lookup rules outside the governed scope. None was, over 33
# files and 701 bindings, 474 of them imports, when written. **The
# trade**: a deliberate shadow is refused although benign — a later binding
# that the use really does run, or a local import of another `dumps` — and a
# row pins it. Two `asyncio` or `anyio` paths to one object, or a re-export to
# one definition, are one target; any other two spellings are two.
# Across files: a name that lands on a module which itself binds it to an
# import (`from src.eval.sufficiency.judge import adjudicate`), or which has it
# through a star import, is followed to where it is defined, with cycle
# protection. The resolution reads every module under `src/` and `scripts/`, a
# wider set than the rule's scope, because a re-export can sit anywhere the
# scope imports from. What it cannot follow is a name computed at run time —
# `getattr(module, "tag_claims")` — so clause 4 refuses the spellings of one
# that its six rules name, on any module it reads (#460's review, #499's), and
# the runtime registers count what has no name.

import ast  # noqa: E402 — the section's own imports, kept with it
import importlib  # noqa: E402
import inspect  # noqa: E402
import re  # noqa: E402
from pathlib import Path  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
STAGE_CALL = "src.eval.sufficiency.llm.stage_call"
WITH_CASE = "src.call_log.capture.context.with_case"
DEADLINE = "src.call_log.capture.context.deadline_in_force"
WITH_DEADLINE = "src.call_log.capture.context.with_deadline"
WITHOUT_DEADLINE = "src.call_log.capture.context.without_deadline"
# Calls that only create a coroutine, beside an undecorated, unrebound module-level `async def`.
CREATE_ONLY = {WITH_CASE, WITH_DEADLINE, WITHOUT_DEADLINE}
WRAPPERS = {"src.call_log.call.llm_call", "src.call_log.call.llm_call_sync"}
JUDGE_ADAPTER = "src/eval/sufficiency/llm.py"
GOVERNED = ("src/eval/", "scripts/")
# The outer-deadline primitives, as objects: a name is matched by what it
# resolves to, so every module path to one object is the same primitive.
ALWAYS_A_DEADLINE = {asyncio.wait_for, asyncio.timeout, asyncio.timeout_at, asyncio.Timeout}
# A deadline only when given one: (keyword, position) of the argument.
A_DEADLINE_WHEN_GIVEN = {
    asyncio.wait: ("timeout", None),  # keyword-only on 3.13 (#459)
    asyncio.as_completed: ("timeout", None),
}
try:
    import anyio
except ImportError:  # pragma: no cover — anyio comes with httpx
    pass
else:
    ALWAYS_A_DEADLINE |= {anyio.fail_after, anyio.move_on_after, anyio.fail_at, anyio.move_on_at}
    A_DEADLINE_WHEN_GIVEN[anyio.CancelScope] = ("deadline", None)
_PRIMITIVE_ROOTS = ("asyncio", "anyio")
# Where the pool reads from: every module under these is one the net reads.
_POOL_ROOTS = ("src", "scripts")
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _alias(node: ast.AST) -> str | None:
    """The name an ``x = <expr>`` binds, for one plain name; ``None`` for any other node."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    return None


def _module_of(path: str) -> tuple[str, bool]:
    """The dotted module a path defines, and whether it is a package's ``__init__``."""
    dotted = path[: -len(".py")].replace("/", ".")
    if dotted.endswith(".__init__"):
        return dotted[: -len(".__init__")], True
    return dotted, False


def _binding_sites(tree: ast.AST):
    """
    (node, name, kind) for every place a name is bound in a file, at any
    depth and of any kind: a ``def`` or ``class``, an import, a plain store or
    delete (an assignment, a loop or ``with`` target, a walrus, a comprehension
    variable, a ``type`` alias), a parameter, a type parameter, an ``except ...
    as``, a ``match`` capture. What a
    claim about one name in one scope has to be checked against, since the
    resolver's table is one per file (#499 review round 4).
    """
    for node in ast.walk(tree):
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            yield node, node.name, "definition"
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name != "*":
                    yield node, alias.asname or alias.name.split(".")[0], "import"
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            yield node, node.id, "store"
        elif isinstance(node, ast.arg):
            yield node, node.arg, "parameter"
        elif isinstance(node, ast.ExceptHandler) and node.name:
            yield node, node.name, "except"
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            yield node, node.name, "match capture"
        elif isinstance(node, ast.MatchMapping) and node.rest:
            yield node, node.rest, "match capture"
        elif isinstance(node, (ast.TypeVar, ast.ParamSpec, ast.TypeVarTuple)):
            # PEP 695: `async def cell[with_case](c)` binds `with_case` in
            # `cell`, and clause 2 read the site as wrapped (#499 review round
            # 6). With this, every field the 3.13 grammar types `identifier`
            # that binds is read; the rest — an attribute, a keyword, a
            # `MatchClass` attribute, a module, `global`/`nonlocal`, which
            # declare and do not bind — name no binding.
            yield node, node.name, "type parameter"


class _Source:
    """One file: its tree, its module name, and what each local name resolves to."""

    def __init__(self, path: str, text: str):
        self.path = path
        self.module, self.is_package = _module_of(path)
        self.tree = ast.parse(text)
        self.pool: _Pool | None = None
        self.parent = {
            child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)
        }
        self.names: dict[str, str] = {}
        self.stars: list[str] = []
        self.sites = list(_binding_sites(self.tree))
        self.binding_count = collections.Counter(name for _, name, _ in self.sites)
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name, target in self._imported(node):
                    if name == "*":
                        self.stars.append(target)
                    else:
                        self.names[name] = target
        for node in self.tree.body:
            if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
                self.names[node.name] = f"{self.module}.{node.name}"
            elif (alias := _alias(node)) and (target := self._local(node.value)) is not None:
                self.names[alias] = target
        # An alias assigned inside a function too (`aio = asyncio`, #459), on
        # the policy deferred imports already follow: a binding from anywhere
        # in the file, and a name bound at module level is not overwritten.
        for node in ast.walk(self.tree):
            if (
                (alias := _alias(node)) and alias not in self.names
                and (target := self._local(node.value)) is not None
            ):
                self.names[alias] = target
        # Every binding read above, in source order, for the check that no
        # name in a governed file is bound to two targets (#460 item 3): what
        # it reads is these three kinds, and :meth:`_bindings` reads the same
        # three through the same two helpers, `_imported` and `_alias`. The
        # fourth kind, `self.stars`, is refused instead (:func:`_star_imports`).
        read = list(self._bindings())
        self.bindings: list[tuple[int, int, str, str, str]] = sorted(b[:5] for b in read)
        # The sites those bindings came from, from the same pass, before the
        # pool exists, as the resolver read them (#499 review round 5: a
        # second computation after the pool could disagree on an alias).
        self.read_binding_ids = {id(b[5]) for b in read}

    def _imported(self, node: ast.Import | ast.ImportFrom) -> list[tuple[str, str]]:
        """The (local name, dotted target) pairs an import binds; ``"*"`` for a star's module."""
        if isinstance(node, ast.Import):
            return [
                (alias.asname, alias.name) if alias.asname
                else (alias.name.split(".")[0],) * 2
                for alias in node.names
            ]
        base = node.module or ""
        if node.level:
            # A package's `__init__` is its own package: `from . import x`
            # there means the package itself, one level less to strip.
            package = self.module.split(".")
            if not self.is_package:
                package = package[:-1]
            package = package[: len(package) - (node.level - 1)]
            base = ".".join([*package, base] if base else package)
        return [
            ("*", base) if alias.name == "*" else (alias.asname or alias.name, f"{base}.{alias.name}")
            for alias in node.names
        ]

    def _bindings(self):
        """
        (line, column, name, kind, dotted target, site) for every binding the
        resolver reads; ``site`` is the node :func:`_binding_sites` yields for it.
        """
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name, target in self._imported(node):
                    if name != "*":
                        yield node.lineno, node.col_offset, name, "import", target, node
            elif isinstance(node, (*_FUNCTIONS, ast.ClassDef)) and self.parent.get(node) is self.tree:
                yield node.lineno, node.col_offset, node.name, "definition", f"{self.module}.{node.name}", node
            elif (alias := _alias(node)) and (target := self._local(node.value)) is not None:
                yield node.lineno, node.col_offset, alias, "alias", target, node.targets[0]

    def _local(self, expr: ast.expr) -> str | None:
        """The dotted name an expression spells through this file's bindings alone."""
        attrs = []
        while isinstance(expr, ast.Attribute):
            attrs.append(expr.attr)
            expr = expr.value
        if not isinstance(expr, ast.Name):
            return None
        if expr.id in self.names:
            head = self.names[expr.id]
        elif self.pool is not None and (star := self.pool.star_source(self.stars, expr.id)):
            head = f"{star}.{expr.id}"
        else:
            return None
        return ".".join([head, *reversed(attrs)])

    def qualify(self, expr: ast.expr) -> str | None:
        """Where an expression's name is defined, followed through re-exports."""
        local = self._local(expr)
        if local is None or self.pool is None:
            return local
        return self.pool.canonical(local)

    def calls(self, node: ast.AST = None):
        return [n for n in ast.walk(node or self.tree) if isinstance(n, ast.Call)]

    def functions(self) -> dict[str, ast.AST]:
        """The module-level functions, by qualified name."""
        return {
            f"{self.module}.{node.name}": node
            for node in self.tree.body if isinstance(node, _FUNCTIONS)
        }

    def scope_of(self, node: ast.AST) -> ast.AST | None:
        """The innermost function, lambda or class around a node; ``None`` at module level."""
        node = self.parent.get(node)
        while node is not None and not isinstance(node, _SCOPES):
            node = self.parent.get(node)
        return node

    def declared(self, node: ast.AST) -> bool:
        """
        Whether a use runs inside a declaration: it is called, and its call
        reaches the coroutine argument of ``with_deadline`` or
        ``without_deadline`` through nothing but calls that only create a
        coroutine, so nothing on the way runs before the wrapper's coroutine
        does.
        """
        call = self.parent.get(node)
        if not (isinstance(call, ast.Call) and call.func is node and self.creates_only(call)):
            return False
        current = call
        while True:
            parent = self.parent.get(current)
            slot = current
            if isinstance(parent, ast.keyword):
                slot, parent = parent, self.parent.get(parent)
            if not isinstance(parent, ast.Call) or parent.func is current:
                return False
            name = self.qualify(parent.func)
            if name == WITH_DEADLINE and _in_coroutine_slot(parent, slot, 1):
                return True
            if name == WITHOUT_DEADLINE and _in_coroutine_slot(parent, slot, 0):
                return True
            if name == WITH_CASE and not _in_coroutine_slot(parent, slot, 1):
                return False
            if not self.creates_only(parent):
                return False
            current = parent

    def creates_only(self, call: ast.Call) -> bool:
        """Whether calling this runs nothing yet: a module-level ``async def``, or a wrapper."""
        name = self.qualify(call.func)
        return name in CREATE_ONLY or (self.pool is not None and name in self.pool.coroutine_functions)

    def uses(self, targets: set[str]):
        """
        Every name or dotted name that resolves into ``targets``: the longest
        spelling that does, so ``stage_x.tag_claims`` once and not ``stage_x``
        too. One that is the inner part of a longer name is a use as well —
        ``stage_call.__call__(...)``, ``llm_call.__wrapped__`` — and since it
        is not a callee, every clause that reads a use reads it as a
        reference (#499 review round 1, class B: these were skipped as the
        inner part of a dotted name, and no clause saw them).
        """
        for node in ast.walk(self.tree):
            if not isinstance(node, (ast.Name, ast.Attribute)) or isinstance(node.ctx, ast.Store):
                continue  # an assignment's target binds a name; it is not a use of one
            if self.qualify(node) not in targets:
                continue
            parent = self.parent.get(node)
            if isinstance(parent, ast.Attribute) and parent.value is node and self.qualify(parent) in targets:
                continue  # the longer spelling resolves into targets too, and is the use
            yield node

    @property
    def governed(self) -> bool:
        return self.path.startswith(GOVERNED)


def _in_coroutine_slot(call: ast.Call, child: ast.AST, position: int = 1) -> bool:
    """Whether ``child`` is a call's coroutine argument: positional at ``position``, or ``coro=``."""
    return (len(call.args) > position and call.args[position] is child) or (
        isinstance(child, ast.keyword) and child.arg == "coro"
    )


class _Pool:
    """Every parsed module, by name, for following a name through re-exports."""

    def __init__(self, sources: list[_Source]):
        self.by_module = {s.module: s for s in sources}
        # Every module read, and every package above one, `src` among them.
        self.packages = {
            ".".join(m.split(".")[:i]) for m in self.by_module for i in range(1, m.count(".") + 2)
        }
        # A module-level `async def` only creates a coroutine when called —
        # unless something else is put under its name, which may run code at
        # the call: a decorator (`call_log_run` is an `@asynccontextmanager`),
        # any other binding of the name anywhere in its file — `f = wrap(f)`,
        # a later `def` or `class` of the name, a decorated redefinition —
        # or a write to `module.f` from any file (:meth:`forget_written`).
        # Keyed by the name, not the node: two `def`s of one name are one
        # dotted target, and each node alone looked like the only one (#499
        # review rounds 3 and 4, class D: a pass granted on the claim "this
        # name is that async def", which the code never checked).
        self.coroutine_functions = {
            f"{s.module}.{node.name}"
            for s in sources for node in s.tree.body
            if isinstance(node, ast.AsyncFunctionDef) and not node.decorator_list
            and s.binding_count[node.name] == 1
        }

    def forget_written(self, sources: list["_Source"]) -> None:
        """
        Drop a coroutine function any file in the pool writes over, read
        through :func:`_attribute_accesses`, so in every spelling it reads:
        `module.f = ...`, `del module.f`, `setattr` or `delattr(module, "f")`
        through any spelling of the tool the resolver reads, and
        `vars(module)["f"]` or `module.__dict__["f"]` assigned — and a write to
        an attribute of `f` itself, `module.f.__code__ = ...`, which changes
        what it runs without rebinding it (#499 review rounds 4 and 5).

        Matched by the defining name, not the spelling, so a write through a
        re-export is one (#499 review round 6).

        **The rule outside the governed scope**, where the lookup rules do not
        run: a write over an `async def` is seen only in the spellings
        :func:`_attribute_accesses` reads, with a literal attribute name and
        the tool reached under a name the resolver reads. Any other spelling
        stays open, and reads as declared — a computed attribute, `sa =
        setattr`, `globals()["f"] = ...` or `sys.modules[__name__].f = ...` in
        the defining module, `vars(m).update(f=...)` among them. In the
        governed scope each of those is refused by the lookup rules.
        """
        for s in sources:
            for _, owner, attr, how in _attribute_accesses(s):
                if how != "write" or owner is None or isinstance(owner, str):
                    continue
                if (name := s.qualify(owner)) is None:
                    continue
                self.coroutine_functions.discard(name)  # an attribute of `f` itself
                if attr is not None:
                    # The defining name, not the spelling: a write through a
                    # re-export (`reexp.wrap = print`, `reexp` importing
                    # `wrap` from `util3`) is a write over `util3.wrap` (#499
                    # review round 6). `name` is canonical already: `qualify`.
                    self.coroutine_functions.discard(self.canonical(f"{name}.{attr}"))

    def binds(self, module: str, name: str, seen: frozenset = frozenset()) -> bool:
        source = self.by_module.get(module)
        if source is None or module in seen:
            return False
        return name in source.names or any(
            self.binds(star, name, seen | {module}) for star in source.stars
        )

    def star_source(self, stars: list[str], name: str) -> str | None:
        return next((star for star in stars if self.binds(star, name)), None)

    def canonical(self, dotted: str) -> str:
        return self.resolve(dotted)[0]

    def resolve(self, dotted: str) -> tuple[str, list[tuple[str, str]]]:
        """
        Where a dotted name is defined, and the (module, name) hops on the way:
        each pool module whose table was read for a name. Those tables are
        premises of the resolution wherever it starts, governed or not
        (:func:`_twice_bound`).
        """
        seen, hops = set(), []
        while dotted not in seen:
            seen.add(dotted)
            parts = dotted.split(".")
            for i in range(len(parts) - 1, 0, -1):
                module = ".".join(parts[:i])
                if module in self.by_module:
                    break
            else:
                return dotted, hops
            source, head, rest = self.by_module[module], parts[i], parts[i + 1:]
            hops.append((module, head))
            target = source.names.get(head)
            if target is None and (star := self.star_source(source.stars, head)):
                target = f"{star}.{head}"
            if target is None or target == f"{module}.{head}":
                return dotted, hops
            dotted = ".".join([target, *rest])
        return dotted, hops


def _own_calls(function: ast.AST):
    """The calls in a function's own body, not in a function defined inside it."""
    stack, found = list(ast.iter_child_nodes(function)), []
    while stack:
        node = stack.pop()
        if isinstance(node, _SCOPES):
            continue
        if isinstance(node, ast.Call):
            found.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return found


def _sources(texts: dict[str, str]) -> list[_Source]:
    sources = [_Source(path, text) for path, text in sorted(texts.items())]
    pool = _Pool(sources)
    for s in sources:
        s.pool = pool
    pool.forget_written(sources)
    return sources


def _governed(sources: list[_Source]) -> list[_Source]:
    return [s for s in sources if s.governed]


def _entry_points(sources: list[_Source]) -> set[str]:
    """Phase 1: module-level functions whose own body calls ``stage_call``, anywhere read."""
    return {
        name
        for s in sources
        for name, node in s.functions().items()
        if any(s.qualify(c.func) == STAGE_CALL for c in _own_calls(node))
    }


def _unnameable_stage_calls(sources: list[_Source]) -> list[str]:
    """
    ``stage_call`` sites phase 1 cannot name, over every file it reads: a call
    outside any module-level function's own body, and ``stage_call`` named
    other than as a callee — ``stage_call.__call__(...)``, ``partial(stage_call,
    ...)`` — which phase 1, keying on calls, does not read as one (#499 review
    round 2: clause 3 refuses these in the governed scope only, and phase 1
    reads all of ``src/``). The judge's adapter included: it defines
    ``stage_call`` and names it nowhere else.
    """
    named = {id(c) for s in sources for node in s.functions().values() for c in _own_calls(node)}
    return sorted(
        [
            f"{s.path}:{c.lineno}"
            for s in sources for c in s.calls()
            if s.qualify(c.func) == STAGE_CALL and id(c) not in named
        ] + [ref for s in sources for ref in _uncalled(s, {STAGE_CALL})]
    )


def _sites(sources: list[_Source], entries: set[str]):
    """Every call to an entry point in scope, with whether ``with_case`` wraps it."""
    for s in _governed(sources):
        for call in s.calls():
            if s.qualify(call.func) not in entries:
                continue
            parent = s.parent.get(call)
            slot = call
            if isinstance(parent, ast.keyword):
                slot, parent = parent, s.parent.get(parent)
            wrapped = (
                isinstance(parent, ast.Call)
                and s.qualify(parent.func) == WITH_CASE
                and _in_coroutine_slot(parent, slot)
            )
            yield f"{s.path}:{call.lineno}", wrapped


def _uncalled(s: _Source, targets: set[str]) -> list[str]:
    """Each use of a name in ``targets`` that is not the callee of a call."""
    found = []
    for node in s.uses(targets):
        parent = s.parent.get(node)
        if isinstance(parent, ast.Call) and parent.func is node:
            continue
        found.append(f"{s.path}:{node.lineno}")
    return found


def _references(sources: list[_Source], entries: set[str]) -> list[str]:
    """An entry point named other than as the callee of a call, which clause 2 cannot see."""
    return [ref for s in _governed(sources) for ref in _uncalled(s, entries)]


def _wrapper_callers(sources: list[_Source]) -> list[str]:
    """Clause 3: calls to ``llm_call``/``llm_call_sync`` outside the judge's adapter."""
    return [
        f"{s.path}:{c.lineno}"
        for s in _governed(sources) if s.path != JUDGE_ADAPTER
        for c in s.calls() if s.qualify(c.func) in WRAPPERS
    ]


def _wrapper_references(sources: list[_Source]) -> list[str]:
    """
    Clause 3's other half (#460 item 6): ``llm_call``, ``llm_call_sync`` or
    ``stage_call`` named other than as a call's callee, outside the judge's
    adapter. A reference — ``functools.partial(llm_call, ...)``, ``g =
    stage_call`` — is called where no clause reads it.
    """
    return [
        ref
        for s in _governed(sources) if s.path != JUDGE_ADAPTER
        for ref in _uncalled(s, WRAPPERS | {STAGE_CALL})
    ]


def _identity(target: str) -> tuple:
    """
    What a dotted name names: the object, for an ``asyncio`` or ``anyio``
    path; else the name. The object itself and not its ``id``, which a
    target made on access and freed could hand on to the next lookup (#499
    review round 3). Compared by :func:`_same_target`.
    """
    obj = _object_at(target)
    return ("object", obj) if obj is not None else ("name", target)


def _same_target(a: tuple, b: tuple) -> bool:
    """Two :func:`_identity` keys name one target: the same object by ``is``, or the same name."""
    if a[0] != b[0]:
        return False
    return a[1] is b[1] if a[0] == "object" else a[1] == b[1]


def _binds_the_module(s: _Source, node: ast.AST, name: str) -> bool:
    """Whether a binding site binds the module's attribute: at module scope, or under ``global``."""
    scope = s.scope_of(node)
    if scope is None:
        return True
    return isinstance(scope, _FUNCTIONS) and any(
        isinstance(g, ast.Global) and name in g.names for g in _own_body(scope)
    )


def _own_body(function: ast.AST):
    """Every node in a function's own body, not in a function or class defined inside it."""
    stack = list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        if isinstance(node, _SCOPES):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _bound_more_than_one_way(s: _Source, names: set[str] | None = None, attribute: bool = False):
    """
    (line, why) for each name of ``names`` (every name, for ``None``) that one
    file's table cannot settle: bound to two different targets by the
    bindings the resolver reads, or bound again by a site it does not read —
    a parameter, a store it cannot resolve, a loop target, a nested `def`.
    The table is one per file, so such a name reads as one binding at every
    use (#460 item 3; #499 review round 4).
    """
    first: dict[str, tuple[tuple, str]] = {}
    for line, _, name, _, local in s.bindings:
        if names is not None and name not in names:
            continue
        target = s.pool.canonical(local)
        key = _identity(target)
        if name not in first:
            first[name] = key, target
        elif not _same_target(first[name][0], key):
            yield line, f"{name} is bound to {first[name][1]} and to {target}"
    for node, name, kind in s.sites:
        if (names is None or name in names) and name in s.names and id(node) not in s.read_binding_ids:
            # Read as a module attribute (`attribute`), only a site that binds
            # the attribute is one: a parameter named `timeout` in a function
            # of the module leaves `module.timeout` as the table says.
            if not attribute or _binds_the_module(s, node, name):
                yield node.lineno, f"{name} is bound here ({kind}), which the resolver does not read"


def _twice_bound(sources: list[_Source]) -> list[str]:
    """
    A name whose file's table cannot settle it (:func:`_bound_more_than_one_way`),
    over every governed file — and over every other pool module a governed
    name is resolved *through*, for the name it is read for there: the
    resolver reads that module's table as a premise too, and checking only
    the governed half left `from asyncio import timeout` beside a deferred
    `from scripts.util import timeout` in a non-governed module read as
    util's (#499 review round 7, class B). Over the whole pool it would
    refuse 32 benign bindings (loop variables in `src/call_log/repos/`, measured);
    over the hops, none. A hop module that binds the name only by an alias
    the resolver did not record (`b = a` before the `if` that binds `a`) is
    refused there too: the resolution stops at `module.b`, unchecked.
    """
    found = []
    for s in _governed(sources):
        found.extend(f"{s.path}:{line}: {why}" for line, why in _bound_more_than_one_way(s))
    pool = sources[0].pool if sources else None
    through: dict[str, set[str]] = {}
    for s in _governed(sources):
        locals_ = [b[4] for b in s.bindings] + [
            local for node in ast.walk(s.tree)
            if isinstance(node, (ast.Name, ast.Attribute)) and (local := s._local(node)) is not None
        ]
        for local in locals_:
            for module, head in pool.resolve(local)[1]:
                if not pool.by_module[module].governed:
                    through.setdefault(module, set()).add(head)
    for module, heads in sorted(through.items()):
        m = pool.by_module[module]
        found.extend(f"{m.path}:{line}: {why}" for line, why in _bound_more_than_one_way(m, heads, attribute=True))
        found.extend(
            f"{m.path}:{node.lineno}: {alias} is an alias the resolver did not record"
            for node in ast.walk(m.tree)  # module scope, inside an `if` or `try` too
            if m.scope_of(node) is None
            and (alias := _alias(node)) in heads and alias not in m.names
            and isinstance(node.value, (ast.Name, ast.Attribute))
        )
    return found


def _module_getattrs(sources: list[_Source]) -> list[str]:
    """
    A module-level ``__getattr__`` (PEP 562) in any file the pool reads, by
    any binding kind: like a star import, it answers names no table reads,
    so a resolution through the module (`from src.llm.shim import timeout`)
    read as clean while the run got asyncio's (#499 review round 8). A
    class's ``__getattr__`` is a method, and is not one. There were none in
    the pool when written.
    """
    return [
        f"{s.path}:{node.lineno}: a module __getattr__ answers names no table reads"
        for s in sources for node, name, _ in s.sites
        if name == "__getattr__" and s.scope_of(node) is None
    ]


def _star_imports(sources: list[_Source]) -> list[str]:
    """
    A star import in any file the pool reads: it binds names :func:`_twice_bound`
    does not read, and from a module outside the pool, names the resolver
    cannot know (#499 review round 3, class E; #500).
    """
    return [
        f"{s.path}:{node.lineno}: a star import of {target} binds names no check reads"
        for s in sources for node in ast.walk(s.tree)
        if isinstance(node, ast.ImportFrom)
        for name, target in s._imported(node) if name == "*"
    ]


def _argument(call: ast.Call, keyword: str, position: int | None) -> ast.expr | None:
    if position is not None and len(call.args) > position:
        return call.args[position]
    return next((k.value for k in call.keywords if k.arg == keyword), None)


def _same(a: ast.expr, b: ast.expr) -> bool:
    return ast.dump(a) == ast.dump(b)


def _object_at(dotted: str):
    """The object an ``asyncio`` or ``anyio`` dotted name names, by import; ``None`` if none."""
    parts = dotted.split(".")
    if parts[0] not in _PRIMITIVE_ROOTS:
        return None
    for i in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:i]))
        except ImportError:
            continue
        for attr in parts[i:]:
            obj = getattr(obj, attr, None)
            if obj is None:
                return None
        return obj
    return None


def _is_primitive(obj) -> bool:
    try:
        return obj in ALWAYS_A_DEADLINE or obj in A_DEADLINE_WHEN_GIVEN
    except TypeError:  # an unhashable object is none of them
        return False


def _raw_deadlines(sources: list[_Source]) -> list[str]:
    """
    Clause 4: an outer-deadline primitive named in scope, a module the net
    reads reached other than by a dotted name (:func:`_unreadable`), or
    ``deadline_in_force`` named rather than one of the two wrappers built on
    it.
    """
    found = []
    for s in _governed(sources):
        for node in ast.walk(s.tree):
            if not isinstance(node, (ast.Name, ast.Attribute)) or isinstance(node.ctx, ast.Store):
                continue
            # The inner part of a longer dotted name is read too: a module on
            # the way (`asyncio` in `asyncio.timeout`) is no primitive, and a
            # primitive on the way (`asyncio.wait_for.__call__`) is one that
            # is not called (#499 review round 1, class B).
            parent = s.parent.get(node)
            name = s.qualify(node)
            obj = _object_at(name) if name else None
            if not _is_primitive(obj):
                continue
            called = isinstance(parent, ast.Call) and parent.func is node
            if obj in A_DEADLINE_WHEN_GIVEN and called:
                given = _argument(parent, *A_DEADLINE_WHEN_GIVEN[obj])
                # A `**` splat may carry the deadline, and cannot be read
                # (#460 item 7). A `*` splat cannot: the argument is a keyword.
                splat = any(k.arg is None for k in parent.keywords)
                if not splat and (given is None or _same(given, ast.Constant(None))):
                    continue
            found.append(f"{s.path}:{node.lineno}: {name} imposes a deadline outside with_deadline")
        for node in s.uses({DEADLINE}):
            found.append(f"{s.path}:{node.lineno}: deadline_in_force named outside the wrappers")
        found.extend(f"{s.path}:{line}: {why}" for line, _, why in sorted(_unreadable(s)))
    return found


_DYNAMIC_IMPORTS = {"importlib.import_module", "importlib.__import__", "builtins.__import__"}
_NAMESPACES = {"globals", "locals", "vars"}
# Builtins that run names out of a string: what they reach is in no name.
_CODE_FROM_STRINGS = {"eval", "exec", "compile"}
# A namespace of a file's names, reached through a function or a frame: the
# same namespace `globals()` gives, so a key into it is a name computed at run
# time (#499 review round 1, A5).
_NAMESPACE_ATTRS = {"__globals__", "__builtins__", "f_globals", "f_locals", "f_builtins"}
# The modules that hold a lookup tool: reached by a dotted name only, so the
# tool itself cannot be fetched by a name computed at run time.
_LOOKUP_MODULES = {"importlib", "sys", "builtins"}
# The builtins the net reads by their bare name. Binding one of these names
# anywhere in a governed file is refused, so a bare name is always the builtin.
_SHADOWING = _NAMESPACES | _CODE_FROM_STRINGS | {"__import__", "__builtins__"}
# The builtins that read or write an attribute named by a string, and how.
_REFLECTION = {"getattr": "read", "hasattr": "read", "setattr": "write", "delattr": "write"}
_HOW = {ast.Load: "read", ast.Store: "write", ast.Del: "write"}
# What the resolver assumes about where an import is found.
_IMPORT_ROOTS = {"sys.path", "sys.meta_path", "sys.path_hooks"}
# The script being run, under the name it runs as: its namespace by another
# name than `globals()` (#499 review round 3), and a module the resolver
# cannot place, since which file is `__main__` is decided at run time.
_MAIN_MODULES = ("__main__", "__mp_main__")
# The roots of every module the net reads.
_READ_ROOTS = (*_PRIMITIVE_ROOTS, *_POOL_ROOTS, *sorted(_LOOKUP_MODULES), *_MAIN_MODULES)
# A string that *is* the name of a module the net reads, or of something in
# one — dotted, or `module:attr` as `pkgutil.resolve_name` takes it — or the
# path of a file the pool reads. Any tool that resolves a name from a string
# (`import_module`, `__import__`, `sys.modules`, `pkgutil.resolve_name`,
# `pydoc.locate`, `find_spec`, `eval`, a namespace's key) is refused through
# its literal, whichever tool it is (#499 review round 1, A1, A2, A5, A6).
_NAMES_A_READ_MODULE = re.compile(
    # A read root, then a separator or the end: matched as a prefix, not
    # against one spelling of the whole name, because the resolvers that take
    # one accept several — `pkgutil.resolve_name("asyncio:")`, a trailing
    # newline its `$` lets through, `pydoc.locate("asyncio..wait_for")` with
    # its empty segments dropped (#499 review round 7, class A). Over the
    # 2617 governed literals it refuses nothing more than the whole-name
    # match did (measured).
    rf"\s*[.:]*(?:{'|'.join(_READ_ROOTS)})(?:[.:]|\s*$)"
    # A path to anything under `src/` or `scripts/`, a directory included.
    rf"|\s*(?:\S*/)?(?:{'|'.join(_POOL_ROOTS)})(?:/\S*)?\s*$"
)


def _splatted(call: ast.Call) -> bool:
    """Whether a call carries a `*` or a `**` splat, whose arguments cannot be read."""
    return any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords)


def _builtin(s: _Source, func: ast.expr, names: set[str]) -> bool:
    """
    Whether ``func`` is one of the builtins ``names``: bare, or through
    ``builtins``. A bare name is the builtin whatever the file binds, since
    binding one of these names is itself refused (:data:`_SHADOWING`): the
    file-wide table said "unbound here" for a scope it does not describe,
    and an import of ``vars`` in one function turned the check off in every
    other (#499 review round 4, class D2).
    """
    if isinstance(func, ast.Name) and func.id in names:
        return True
    # Through `builtins`, dotted or under an alias it binds — `from builtins
    # import eval as ev` (#499 review round 5, F3).
    return s.qualify(func) in {f"builtins.{n}" for n in names}


def _read_module(s: _Source, node: ast.expr) -> str | None:
    """
    The dotted name of a module the net reads, if an expression names one: an
    ``asyncio`` or ``anyio`` module, a module that holds a lookup tool, or any
    module the resolver reads, under ``src/`` or ``scripts/``, and the
    packages above one — ``src`` itself among them, which no file defines
    (#499 review round 1, A3).
    """
    name = s.qualify(node)
    if name is None:
        return None
    if name in _LOOKUP_MODULES or name in _MAIN_MODULES or (s.pool is not None and name in s.pool.packages):
        return name
    return name if inspect.ismodule(_object_at(name)) else None


def _in_read_module(s: _Source, node: ast.expr) -> str | None:
    """The dotted name, if an expression names a module the net reads or anything in one."""
    name = s.qualify(node)
    return name if name is not None and name.split(".")[0] in _READ_ROOTS else None


def _literal(node: ast.expr | None) -> str | None:
    """The text of a literal string or bytes; ``None`` for anything else."""
    if not isinstance(node, ast.Constant):
        return None
    if isinstance(node.value, bytes):
        return node.value.decode("latin-1")
    return node.value if isinstance(node.value, str) else None


def _tests_membership_of_sys_modules(s: _Source, node: ast.expr) -> bool:
    """Whether a string is the left side of ``in sys.modules``, which reads nothing."""
    parent = s.parent.get(node)
    return (
        isinstance(parent, ast.Compare) and parent.left is node
        and all(isinstance(op, (ast.In, ast.NotIn)) for op in parent.ops)
        and all(s.qualify(c) == "sys.modules" for c in parent.comparators)
    )


def _is_the_main_guard(s: _Source, node: ast.expr) -> bool:
    """Whether a string is compared with ``__name__`` — ``if __name__ == "__main__"`` — which reads nothing."""
    parent = s.parent.get(node)
    if not (
        isinstance(parent, ast.Compare) and len(parent.ops) == 1
        and isinstance(parent.ops[0], (ast.Eq, ast.NotEq))
    ):
        return False
    other = parent.comparators[0] if parent.left is node else parent.left
    return isinstance(other, ast.Name) and other.id == "__name__" and other.id not in s.names


def _unreadable(s: _Source):
    """
    (line, column, why) wherever a module the net reads is reached other than
    by a dotted name the resolver reads: the six rules of the section comment,
    which say what stays open beside them.
    """
    for node, name, kind in s.sites:
        if name in _SHADOWING:
            yield node.lineno, node.col_offset, f"{name} is bound here ({kind}), and is read as the builtin"
    for node in ast.walk(s.tree):
        parent = s.parent.get(node)
        text = _literal(node)
        if text is not None:
            if (
                _NAMES_A_READ_MODULE.match(text)
                and not _tests_membership_of_sys_modules(s, node) and not _is_the_main_guard(s, node)
            ):
                yield node.lineno, node.col_offset, f"the string {text!r} names a module the net reads"
            elif text in _NAMESPACE_ATTRS:
                # Whatever takes it — `getattr`, `operator.attrgetter`,
                # `inspect.getattr_static`, `object.__getattribute__`, a
                # `vars(x)` key — a namespace attribute named by a string is
                # one: the string net's move, for these names (#499 review
                # round 5, class F).
                yield node.lineno, node.col_offset, f"the string {text!r} names a namespace attribute"
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for _, target in s._imported(node):
                if target.split(".")[0] in _MAIN_MODULES:
                    yield node.lineno, node.col_offset, f"importing {target} cannot be read"
            # The class-body position, for every binding kind that binds a
            # read name: an alias is refused below (A4), and an import is the
            # other — `class K: from asyncio import wait_for` is reached as
            # `K.wait_for`, which the resolver does not follow (#499 review
            # round 5, F1).
            if isinstance(s.scope_of(node), ast.ClassDef):
                yield node.lineno, node.col_offset, "an import in a class body is reached as K.name, which cannot be read"
            continue
        if (
            isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del))
            and s.qualify(node) not in {"sys.modules", *_IMPORT_ROOTS}  # their own rules, below
        ):
            continue  # a write: read by the attribute rules, at the end, in every spelling
        if isinstance(node, ast.Attribute) and node.attr in _NAMESPACE_ATTRS:
            continue  # the same
        if isinstance(node, ast.Name) and node.id == "__builtins__" and isinstance(node.ctx, ast.Load):
            yield node.lineno, node.col_offset, "__builtins__ cannot be read"
            continue
        # `sys.modules` in any context: a write (`sys.modules |= {k: fake}`,
        # `sys.modules = ...`) is a Store, and poisons the imports after it
        # (#499 review round 2).
        if isinstance(node, (ast.Name, ast.Attribute)) and s.qualify(node) in _IMPORT_ROOTS:
            # The resolver assumes the default import roots: `sys.path.insert(0,
            # 'src/eval/sufficiency')` then `import llm` reaches the adapter
            # under a name it reads as another module (#499 review round 5).
            yield node.lineno, node.col_offset, f"{s.qualify(node)} changes the import roots the net assumes"
            continue
        if isinstance(node, (ast.Name, ast.Attribute)) and s.qualify(node) == "sys.modules":
            key = parent.slice if isinstance(parent, ast.Subscript) and parent.value is node else None
            # A literal key is read; one naming a read module, the string net refuses.
            if _literal(key) is None and not (
                isinstance(parent, ast.Compare) and node in parent.comparators
                and all(isinstance(op, (ast.In, ast.NotIn)) for op in parent.ops)
            ):
                yield (node.lineno, node.col_offset,
                       "sys.modules used other than by a literal key cannot be read")
            continue
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            called = isinstance(parent, ast.Call) and parent.func is node
            if _builtin(s, node, _CODE_FROM_STRINGS):
                yield node.lineno, node.col_offset, f"{ast.unparse(node)} cannot be read"
                continue
            if not called and (
                _builtin(s, node, _NAMESPACES | {"__import__", *_REFLECTION})
                or s.qualify(node) in _DYNAMIC_IMPORTS
            ):
                yield node.lineno, node.col_offset, f"{ast.unparse(node)} used as a value cannot be read"
                continue
            if isinstance(parent, ast.Attribute) and parent.value is node:
                continue  # the inner part of a dotted name, read; its attribute, below
            name = _read_module(s, node)
            if name is None:
                continue
            # An alias the resolver follows; but not in a class body, where it
            # is reached as `K.m`, which the resolver does not follow (A4) —
            # and only one it did follow, to this module: the resolver reads
            # aliases in one pass, before the pool exists, so an alias of an
            # alias bound deeper in the tree (`b = a` before an `if` that binds
            # `a = asyncio`) was never recorded, and `b.wait_for` resolved to
            # nothing (#499 review round 3, class D).
            if (
                (alias := _alias(parent)) and parent.value is node
                and not isinstance(s.scope_of(parent), ast.ClassDef)
                and s.qualify(ast.Name(id=alias, ctx=ast.Load())) == name
            ):
                continue
            call = s.parent.get(parent) if isinstance(parent, ast.keyword) else parent
            if isinstance(call, ast.Call) and call.func is not node:
                yield node.lineno, node.col_offset, f"{ast.unparse(call.func)} on {name} cannot be read"
            else:
                yield node.lineno, node.col_offset, f"{name} used as a value cannot be read"
        elif isinstance(node, ast.Call):
            if _splatted(node) and (
                _builtin(s, node.func, _NAMESPACES | {"__import__", *_REFLECTION})
                or s.qualify(node.func) in _DYNAMIC_IMPORTS
            ):
                # A `*` or `**` splat on a lookup tool: its arguments cannot be
                # read, whatever they are — `getattr(*(g, k))`, `globals(*())`,
                # `vars(*x)`, `import_module(*names)`, `__import__(**kw)`
                # (#499 review round 7, class F: the reflection tools were read
                # only with two plain arguments).
                yield node.lineno, node.col_offset, f"{ast.unparse(node.func)} with splatted arguments cannot be read"
                continue
            if _builtin(s, node.func, {"__import__"}) or s.qualify(node.func) in _DYNAMIC_IMPORTS:
                key = node.args[0] if node.args else next(
                    (k.value for k in node.keywords if k.arg == "name"), None)
                module = _literal(key)
                spelling = ast.unparse(node.func)
                if module is None:
                    yield node.lineno, node.col_offset, f"{spelling} on a computed name cannot be read"
                elif module.startswith(".") or any(k.arg in {"package", "level"} for k in node.keywords) or (
                    len(node.args) > (1 if s.qualify(node.func) == "importlib.import_module" else 4)
                ):
                    # Resolved against a package the name does not say (A2):
                    # `import_module`'s `package`, `__import__`'s `level`.
                    yield node.lineno, node.col_offset, f"{spelling} on a relative name cannot be read"
            elif _builtin(s, node.func, _NAMESPACES) and not node.args and not node.keywords:
                yield node.lineno, node.col_offset, f"{ast.unparse(node.func)}() cannot be read"
    yield from _unreadable_attributes(s)


def _attribute_accesses(s: _Source):
    """
    (node, owner, attribute, how) for every spelling of reading or writing one
    attribute of one object (#499 review round 5, class F: each attribute rule
    had been written against one spelling, and the next round found another):
    - ``x.a``, read, assigned or deleted;
    - ``from x import a``, read (``owner`` is the module's dotted name);
    - ``getattr`` or ``hasattr(x, "a")``, read; ``setattr(x, "a", v)``,
      assigned; ``delattr(x, "a")``, deleted — the tool reached as a bare
      name, through ``builtins`` or under any alias the resolver reads;
    - ``vars(x)["a"]`` and ``x.__dict__["a"]``, in the subscript's context.
    ``attribute`` is ``None`` when the name is computed.
    """
    for node in ast.walk(s.tree):
        if isinstance(node, ast.Attribute):
            yield node, node.value, node.attr, _HOW[type(node.ctx)]
        elif isinstance(node, ast.ImportFrom):
            for name, target in s._imported(node):
                if name != "*":
                    module, _, attr = target.rpartition(".")
                    yield node, module, attr, "read"
        elif isinstance(node, ast.Call):
            for tool, how in _REFLECTION.items():
                if _builtin(s, node.func, {tool}):
                    if _splatted(node) or len(node.args) < 2:
                        # Neither owner nor attribute can be read; the call
                        # itself is refused by `_unreadable` (#499 review round 7).
                        yield node, None, None, how
                    else:
                        yield node, node.args[0], _literal(node.args[1]), how
        elif isinstance(node, ast.Subscript):
            owner = node.value
            if isinstance(owner, ast.Attribute) and owner.attr == "__dict__":
                yield node, owner.value, _literal(node.slice), _HOW[type(node.ctx)]
            elif isinstance(owner, ast.Call) and _builtin(s, owner.func, {"vars"}) and owner.args:
                if _splatted(owner) or len(owner.args) != 1:
                    yield node, None, None, _HOW[type(node.ctx)]
                else:
                    yield node, owner.args[0], _literal(node.slice), _HOW[type(node.ctx)]


def _unreadable_attributes(s: _Source):
    """
    The attribute rules, each read once over :func:`_attribute_accesses`, so
    every rule holds for every spelling: a namespace attribute of anything; a
    dunder attribute of a read module or of anything in one; a write over an
    attribute of one; and an attribute of anything named at run time, a read
    module excepted, which is refused as a value already.
    """
    for node, owner, attr, how in _attribute_accesses(s):
        if owner is None:
            continue  # a splatted call: refused as one, by `_unreadable`
        by_string = isinstance(node, (ast.Call, ast.Subscript))
        if isinstance(owner, str):
            name = owner if owner.split(".")[0] in _READ_ROOTS else None
        else:
            name = _in_read_module(s, owner)
            if name == "sys.modules" or s.qualify(node) in {"sys.modules", *_IMPORT_ROOTS}:
                continue  # their own rule, in any context
        line, column = node.lineno, node.col_offset
        if attr is None:
            # On any owner: when the name is computed, nothing says it is not
            # a namespace attribute — `getattr(g, k)` with `k = "__globals__"`
            # (#499 review round 6). A read module is refused as a value
            # already, and is not reported twice.
            if not (isinstance(owner, ast.expr) and _read_module(s, owner)):
                what = name if name is not None else ast.unparse(owner)
                yield line, column, f"an attribute of {what} named at run time cannot be read"
            continue
        if attr in _NAMESPACE_ATTRS:
            if not by_string:  # the string net reports the string spellings
                yield line, column, f"{attr} cannot be read"
        elif name is not None and attr.startswith("__") and attr.endswith("__"):
            yield line, column, f"{attr} on {name} cannot be read"
        if how != "read" and name is not None:
            yield line, column, f"writing {attr} on {name} cannot be read"


def _unreadable_lookups(sources: list[_Source]) -> list[str]:
    """
    The premise every clause rests on: a module the net reads is reached by a
    dotted name, which says what is read. Reported inside clause 4 too.
    """
    return [
        f"{s.path}:{line}: {why}"
        for s in _governed(sources) for line, _, why in sorted(_unreadable(s))
    ]


def _reaching_undeclared(sources: list[_Source], entries: set[str]) -> set[str]:
    """The module-level functions with a path to a stage site that crosses no declaration."""
    reaching: set[str] = set()
    while True:
        targets = entries | reaching
        grown = set()
        for s in sources:
            by_node = {id(node): name for name, node in s.functions().items()}
            for use in s.uses(targets):
                name = by_node.get(id(s.scope_of(use)))
                if name is not None and name not in reaching and not s.declared(use):
                    grown.add(name)
        if not grown:
            return reaching
        reaching |= grown


def _undeclared_roots(sources: list[_Source], entries: set[str]) -> list[str]:
    """Clause 5: a root use of a stage, or of a function reaching one, under no declaration."""
    targets = entries | _reaching_undeclared(sources, entries)
    found = []
    for s in _governed(sources):
        module_level = set(map(id, s.functions().values()))
        for use in s.uses(targets):
            scope = s.scope_of(use)
            if (scope is None or id(scope) not in module_level) and not s.declared(use):
                found.append(f"{s.path}:{use.lineno}: {s.qualify(use)}")
    return found


def _started_by_asyncio_run(s: _Source, use: ast.AST) -> bool:
    """Whether a use is ``f`` in ``asyncio.run(f(...))``: the process's own start, not a caller."""
    call = s.parent.get(use)
    if not (isinstance(call, ast.Call) and call.func is use):
        return False
    outer = s.parent.get(call)
    return (
        isinstance(outer, ast.Call) and bool(outer.args) and outer.args[0] is call
        and _object_at(s.qualify(outer.func) or "") is asyncio.run
    )


def _none_below_a_root(sources: list[_Source]) -> list[str]:
    """
    Clause 6: ``without_deadline`` in a function that something else calls or
    names — another function, or module-level code other than the
    ``asyncio.run(f(...))`` that starts the process (#435 review round 4: a
    module-level ``asyncio.run(with_deadline(120, cell()))`` ran a ``cell``
    holding ``without_deadline`` under a 120 s bound, and its rows read
    *declared, no bound*). And ``without_deadline`` named other than as a
    callee, which declares where no call this reads says (#499 review round 1).
    """
    functions = {name for s in sources for name in s.functions()}
    used_from_above = {
        s.qualify(use)
        for s in sources
        for use in s.uses(functions)
        if s.scope_of(use) is not None or not _started_by_asyncio_run(s, use)
    }
    found = []
    for s in _governed(sources):
        # Named other than as a callee — `without_deadline.__call__(c)`,
        # `partial(without_deadline)` — it declares where no call below says
        # (#499 review round 1, a sibling of class B and of #460 item 6).
        found.extend(_uncalled(s, {WITHOUT_DEADLINE}))
        module_level = {id(node): name for name, node in s.functions().items()}
        for call in s.calls():
            if s.qualify(call.func) != WITHOUT_DEADLINE:
                continue
            scope = s.scope_of(call)
            if scope is None:
                continue
            name = module_level.get(id(scope))
            if name is None or name in used_from_above:
                found.append(f"{s.path}:{call.lineno}")
    return found


def _on_disk() -> dict[str, str]:
    """Every module the resolver reads: all of ``src/`` and ``scripts/``, staged or not."""
    return {
        p.relative_to(REPO).as_posix(): p.read_text()
        for root in _POOL_ROOTS
        for p in sorted((REPO / root).rglob("*.py"))
        if "__pycache__" not in p.parts
    }


# ---- the matcher, on literal sources --------------------------------------

_STAGE = (
    "from src.eval.sufficiency.llm import stage_call\n"
    "async def tag_claims(q, a, p):\n"
    "    return await stage_call(None, q, model_params=p, stage='A2')\n"
    "async def helper(q):\n"
    "    return q\n"
)
_STAGE_PATH = "src/eval/sufficiency/stage_x.py"
# A module that re-exports the stage, as `judge.py` and `stage_a_twocall.py` do.
_REEXPORT = (
    "from src.eval.sufficiency.stage_x import tag_claims\n"
    "from src.call_log.capture.context import with_case\n"
    "async def aggregate(q):\n"
    "    return await with_case('c', tag_claims(q, 'a', {}))\n"
)


@pytest.mark.parametrize("probe, expected", [
    ("from src.eval.sufficiency.stage_x import tag_claims\n"
     "from src.call_log.capture.context import with_case\n"
     "async def main():\n"
     "    await with_case('gdpr_art5_case1', tag_claims('q', 'a', {}))\n",
     [("scripts/probe.py:4", True)]),
    ("from src.eval.sufficiency.stage_x import tag_claims as tc\n"
     "async def main():\n"
     "    await tc('q', 'a', {})\n",
     [("scripts/probe.py:3", False)]),
    ("from src.eval.sufficiency.stage_x import tag_claims\n"
     "from src.call_log.capture.context import with_case as wc\n"
     "async def main():\n"
     "    await wc('c', tag_claims('q', 'a', {}))\n",
     [("scripts/probe.py:4", True)]),
    ("from src.eval.sufficiency import stage_x\n"
     "from src.call_log.capture import context\n"
     "async def main():\n"
     "    await context.with_case('c', stage_x.tag_claims('q', 'a', {}))\n",
     [("scripts/probe.py:4", True)]),
    ("from src.eval.sufficiency.stage_x import tag_claims\n"
     "from src.call_log.capture.context import with_case\n"
     "async def main():\n"
     "    with case_context('c'):\n"
     "        await tag_claims('q', 'a', {})\n",
     [("scripts/probe.py:5", False)]),
    ("from src.eval.sufficiency.stage_x import tag_claims, helper\n"
     "from src.call_log.capture.context import with_case\n"
     "async def main():\n"
     "    await with_case('c', helper(tag_claims('q', 'a', {})))\n",
     [("scripts/probe.py:4", False)]),
    # The stage call in the case-id slot is not wrapped (#458).
    ("from src.eval.sufficiency.stage_x import tag_claims\n"
     "from src.call_log.capture.context import with_case\n"
     "async def main(other):\n"
     "    await with_case(tag_claims('q', 'a', {}), other)\n",
     [("scripts/probe.py:4", False)]),
    ("from src.eval.sufficiency.stage_x import tag_claims\n"
     "from src.call_log.capture.context import with_case\n"
     "async def main():\n"
     "    await with_case('c', coro=tag_claims('q', 'a', {}))\n",
     [("scripts/probe.py:4", True)]),
    # Through a re-export (M2, M3 of round 1): followed to the definition.
    ("from src.eval.sufficiency.reexport import tag_claims\n"
     "async def main():\n"
     "    await tag_claims('q', 'a', {})\n",
     [("scripts/probe.py:3", False)]),
    ("from src.eval.sufficiency import reexport\n"
     "async def main():\n"
     "    await reexport.tag_claims('q', 'a', {})\n",
     [("scripts/probe.py:3", False)]),
    ("import src.eval.sufficiency.reexport as r\n"
     "async def main():\n"
     "    await r.tag_claims('q', 'a', {})\n",
     [("scripts/probe.py:3", False)]),
    # A module-level alias, and a star import.
    ("from src.eval.sufficiency import stage_x\n"
     "tc = stage_x.tag_claims\n"
     "async def main():\n"
     "    await tc('q', 'a', {})\n",
     [("scripts/probe.py:4", False)]),
    ("from src.eval.sufficiency.reexport import *\n"
     "async def main():\n"
     "    await tag_claims('q', 'a', {})\n",
     [("scripts/probe.py:3", False)]),
])
def test_the_matcher_resolves_names_and_wants_a_direct_argument(probe, expected):
    """
    An alias, a module attribute, an aliased ``with_case``, a re-export, a
    module-level alias and a star import resolve; a block around the call, a
    wrap one call removed, or the call in the case-id slot does not count as
    wrapped.
    """
    sources = _sources({
        _STAGE_PATH: _STAGE,
        "src/eval/sufficiency/reexport.py": _REEXPORT,
        "scripts/probe.py": probe,
    })

    entries = _entry_points(sources)

    assert entries == {"src.eval.sufficiency.stage_x.tag_claims"}
    assert [s for s in _sites(sources, entries) if s[0].startswith("scripts/")] == expected


@pytest.mark.parametrize("probe", [
    "from src.eval.sufficiency.stage_x import tag_claims\n"
    "async def main():\n"
    "    fn = tag_claims\n",
    # M5 of round 1: by reference, through a re-export.
    "from src.eval.sufficiency.reexport import tag_claims\n"
    "async def main():\n"
    "    fn = tag_claims\n",
    # #499 review round 1, class B: called through an attribute of it,
    # which no clause read; the bare call is a site clause 2 reports.
    "from src.eval.sufficiency.stage_x import tag_claims\n"
    "async def main():\n"
    "    await tag_claims.__call__('q', 'a', {})\n",
])
def test_the_matcher_finds_a_stage_function_used_by_reference(probe):
    sources = _sources({
        _STAGE_PATH: _STAGE,
        "src/eval/sufficiency/reexport.py": _REEXPORT,
        "scripts/probe.py": probe,
    })

    assert _references(sources, _entry_points(sources)) == ["scripts/probe.py:3"]


_HELPER_HEAD = "import functools\nfrom src.eval.sufficiency.llm import stage_call\n"


@pytest.mark.parametrize("helper, expected", [
    # The control: a call in a module-level function's own body, which phase 1 names.
    ("async def helper(q):\n"
     "    return await stage_call(None, q, model_params={}, stage='A2')\n",
     []),
    # Outside any module-level function's own body.
    ("STARTED = stage_call(None, 'q', model_params={}, stage='A2')\n",
     ["src/clause_and_effect/x.py:3"]),
    ("async def helper(q):\n"
     "    async def inner():\n"
     "        return await stage_call(None, q, model_params={}, stage='A2')\n"
     "    return await inner()\n",
     ["src/clause_and_effect/x.py:5"]),
    # #499 review round 2: named other than as a callee, outside the governed
    # scope, where clause 3 does not reach; measured `[]` at e3f50a0.
    ("async def helper(q):\n"
     "    return await stage_call.__call__(None, q, model_params={}, stage='A2')\n",
     ["src/clause_and_effect/x.py:4"]),
    ("async def helper(q):\n"
     "    return await functools.partial(stage_call, None)(q, model_params={}, stage='A2')\n",
     ["src/clause_and_effect/x.py:4"]),
])
def test_phase_1_names_every_stage_call_in_every_file_it_reads(helper, expected):
    """
    Phase 1 reads all of ``src/`` and ``scripts/`` and keys on calls to
    ``stage_call`` in a module-level function's own body; anything else is a
    stage it cannot name, and is reported wherever it is, governed or not.
    """
    sources = _sources({
        JUDGE_ADAPTER: _ADAPTER,
        "src/clause_and_effect/x.py": _HELPER_HEAD + helper,
        "scripts/probe.py": (
            "from src.clause_and_effect.x import helper\n"
            "async def main():\n"
            "    await helper('q')\n"
        ),
    })

    assert _unnameable_stage_calls(sources) == expected


@pytest.mark.parametrize("probe, expected", [
    ("from src.call_log.call import llm_call\n"
     "async def main():\n"
     "    await llm_call(None, 'p')\n",
     ["scripts/probe.py:3"]),
    # M4 of round 1: the judge's adapter re-exports `llm_call`.
    ("from src.eval.sufficiency.llm import llm_call\n"
     "async def main():\n"
     "    await llm_call(None, 'p')\n",
     ["scripts/probe.py:3"]),
    ("from src.eval.sufficiency import llm\n"
     "def main():\n"
     "    llm.llm_call_sync(None, 'p')\n",
     ["scripts/probe.py:3"]),
])
def test_clause_3_follows_the_adapter_s_re_export(probe, expected):
    sources = _sources({
        JUDGE_ADAPTER: "from src.call_log.call import llm_call, llm_call_sync\n",
        "src/call_log/call.py": "async def llm_call(r, p):\n    pass\ndef llm_call_sync(r, p):\n    pass\n",
        "scripts/probe.py": probe,
    })

    assert _wrapper_callers(sources) == expected


_ADAPTER = (
    "from src.call_log.call import llm_call, llm_call_sync\n"
    "async def stage_call(r, q, *, model_params, stage):\n"
    "    return await llm_call(r, q)\n"
    "run = llm_call\n"
)


@pytest.mark.parametrize("probe, expected", [
    # Called: clause 3's and phase 1's to see, not a reference.
    ("from src.call_log.call import llm_call\n"
     "async def main():\n"
     "    await llm_call(None, 'p')\n",
     []),
    ("from src.eval.sufficiency.llm import stage_call\n"
     "async def tag(q):\n"
     "    return await stage_call(None, q, model_params={}, stage='A2')\n",
     []),
    # #460 item 6, measured permitted before the fix: by reference.
    ("import functools\n"
     "from src.call_log.call import llm_call\n"
     "async def main():\n"
     "    await functools.partial(llm_call, None)()\n",
     ["scripts/probe.py:4"]),
    ("import functools\n"
     "from src.eval.sufficiency.llm import stage_call\n"
     "async def main():\n"
     "    await functools.partial(stage_call, None)('q', model_params={}, stage='A2')\n",
     ["scripts/probe.py:4"]),
    ("from src.eval.sufficiency.llm import stage_call\n"
     "async def main():\n"
     "    g = stage_call\n"
     "    await g(None, 'q', model_params={}, stage='A2')\n",
     ["scripts/probe.py:3"]),
    # Through the adapter's re-export, and the sync wrapper as a dotted name.
    ("from src.eval.sufficiency import llm\n"
     "HANDLERS = {'sync': llm.llm_call_sync, 'async': llm.llm_call}\n",
     ["scripts/probe.py:2", "scripts/probe.py:2"]),
    # #499 review round 1, class B: the inner part of a dotted name, which no
    # clause read, measured permitted at 4266c70 — phase 1 too, for the stage.
    ("from src.eval.sufficiency.llm import stage_call\n"
     "async def tag(q):\n"
     "    return await stage_call.__call__(None, q, model_params={}, stage='A2')\n",
     ["scripts/probe.py:3"]),
    ("from src.call_log.call import llm_call\n"
     "async def main():\n"
     "    await llm_call.__wrapped__(None, 'p')\n",
     ["scripts/probe.py:3"]),
])
def test_clause_3_refuses_a_wrapper_or_stage_call_used_by_reference(probe, expected):
    """
    #460 item 6: clause 3 counts calls, and phase 1 keys on calls to
    ``stage_call``, so a reference passes both and is what they cannot see;
    the judge's adapter, which defines one and re-exports the other, is the
    one file outside the rule.
    """
    sources = _sources({
        JUDGE_ADAPTER: _ADAPTER,
        "src/call_log/call.py": "async def llm_call(r, p):\n    pass\ndef llm_call_sync(r, p):\n    pass\n",
        "scripts/probe.py": probe,
    })

    assert _wrapper_references(sources) == expected


@pytest.mark.parametrize("probe, expected", [
    # The modules the net reads by a dotted name, which is read.
    ("import sys\n"
     "from src.eval.sufficiency import llm\n"
     "def main():\n"
     "    return llm.stage_call, sys.argv, 'asyncio' in sys.modules\n",
     []),
    # Review of #460: a stage or wrapper module, by a name computed at run time.
    ("from src.eval.sufficiency import llm\n"
     "async def main():\n"
     "    await getattr(llm, 'llm_call')(None, 'p')\n"
     "    await vars(llm)['stage_call'](None, 'q', model_params={}, stage='A2')\n",
     ["scripts/probe.py:3: getattr on src.eval.sufficiency.llm cannot be read",
      "scripts/probe.py:4: vars on src.eval.sufficiency.llm cannot be read"]),
    ("import src.call_log.call as call\n"
     "HANDLERS = [call]\n",
     ["scripts/probe.py:2: src.call_log.call used as a value cannot be read"]),
    # Review of #460: the lookup tools themselves, reached other than by a call.
    ("import importlib\n"
     "async def main():\n"
     "    await getattr(importlib, 'import_module')('asyncio').wait_for(None, 60)\n",
     ["scripts/probe.py:3: getattr on importlib cannot be read",
      "scripts/probe.py:3: the string 'asyncio' names a module the net reads"]),
    ("import functools\n"
     "import importlib\n"
     "async def main():\n"
     "    await functools.partial(importlib.import_module, 'asyncio')().wait_for(None, 60)\n",
     ["scripts/probe.py:4: importlib.import_module used as a value cannot be read",
      "scripts/probe.py:4: the string 'asyncio' names a module the net reads"]),
    ("import sys\n"
     "async def main():\n"
     "    await getattr(sys, 'modules')['asyncio'].wait_for(None, 60)\n",
     ["scripts/probe.py:3: getattr on sys cannot be read",
      "scripts/probe.py:3: the string 'asyncio' names a module the net reads"]),
    ("def main():\n"
     "    namespace = globals\n"
     "    return namespace()['asyncio'], __import__\n",
     ["scripts/probe.py:2: globals used as a value cannot be read",
      "scripts/probe.py:3: the string 'asyncio' names a module the net reads",
      "scripts/probe.py:3: __import__ used as a value cannot be read"]),
    # #499 review round 1, class A: shapes the rule names that the list it
    # was written as missed, each measured permitted at 4266c70. A string
    # that is the name of a read module, through whichever tool takes it (A1,
    # A6): a module under src/, a lookup module, a `module:attr`, a file path.
    ("import importlib\n"
     "async def main():\n"
     "    await importlib.import_module('src.call_log.call').llm_call(None, 'p')\n",
     ["scripts/probe.py:3: the string 'src.call_log.call' names a module the net reads"]),
    ("import sys\n"
     "async def main():\n"
     "    await sys.modules['src.eval.sufficiency.llm'].stage_call(None, 'q', model_params={}, stage='A2')\n",
     ["scripts/probe.py:3: the string 'src.eval.sufficiency.llm' names a module the net reads"]),
    ("import importlib\n"
     "async def main():\n"
     "    await importlib.import_module('builtins').__import__('asyncio').wait_for(None, 60)\n",
     ["scripts/probe.py:3: the string 'builtins' names a module the net reads",
      "scripts/probe.py:3: the string 'asyncio' names a module the net reads"]),
    ("import pkgutil\n"
     "import pydoc\n"
     "async def main():\n"
     "    await pkgutil.resolve_name('src.call_log.call:llm_call')(None, 'p')\n"
     "    await pydoc.locate('src.eval.sufficiency.llm.stage_call')(None, 'q', model_params={}, stage='A2')\n",
     ["scripts/probe.py:4: the string 'src.call_log.call:llm_call' names a module the net reads",
      "scripts/probe.py:5: the string 'src.eval.sufficiency.llm.stage_call' names a module the net reads"]),
    ("import importlib.util\n"
     "import runpy\n"
     "def main():\n"
     "    importlib.util.module_from_spec(importlib.util.find_spec('asyncio'))\n"
     "    runpy.run_path('scripts/probe_other.py')\n"
     "    return b'asyncio'\n",
     ["scripts/probe.py:4: the string 'asyncio' names a module the net reads",
      "scripts/probe.py:5: the string 'scripts/probe_other.py' names a module the net reads",
      "scripts/probe.py:6: the string 'asyncio' names a module the net reads"]),
    # A relative name, resolved against a package the name does not say (A2).
    ("import importlib\n"
     "async def main(pkg):\n"
     "    await importlib.import_module('.tasks', pkg).wait_for(None, 60)\n"
     "    await importlib.import_module('.tasks', package=pkg).wait_for(None, 60)\n"
     "    await __import__('tasks', {'__package__': pkg}, None, ['wait_for'], 1).wait_for(None, 60)\n",
     ["scripts/probe.py:3: importlib.import_module on a relative name cannot be read",
      "scripts/probe.py:4: importlib.import_module on a relative name cannot be read",
      "scripts/probe.py:5: __import__ on a relative name cannot be read"]),
    # The package above a module the pool reads, which no file defines (A3).
    ("import src.call_log.call\n"
     "async def main():\n"
     "    await getattr(src, 'llm').call.llm_call(None, 'p')\n",
     ["scripts/probe.py:3: getattr on src cannot be read"]),
    # An alias in a class body, reached as `K.m`, which the resolver does not
    # follow (A4); at module level and in a function it is followed.
    ("import asyncio\n"
     "class K:\n"
     "    m = asyncio\n"
     "aio = asyncio\n",
     ["scripts/probe.py:3: asyncio used as a value cannot be read"]),
    # Code from a string, and the namespaces `globals()` is one of (A5).
    ("async def main(name):\n"
     "    await eval('asyncio').wait_for(None, 60)\n"
     "    await eval(name).wait_for(None, 60)\n"
     "    exec(name)\n",
     ["scripts/probe.py:2: eval cannot be read",
      "scripts/probe.py:2: the string 'asyncio' names a module the net reads",
      "scripts/probe.py:3: eval cannot be read",
      "scripts/probe.py:4: exec cannot be read"]),
    ("import inspect\n"
     "import sys\n"
     "def cell():\n"
     "    pass\n"
     "async def main(key):\n"
     "    await __builtins__['__import__'](key).wait_for(None, 60)\n"
     "    await cell.__globals__[key].wait_for(None, 60)\n"
     "    await sys._getframe().f_globals[key].wait_for(None, 60)\n"
     "    await inspect.currentframe().f_back.f_locals[key].wait_for(None, 60)\n",
     ["scripts/probe.py:6: __builtins__ cannot be read",
      "scripts/probe.py:7: __globals__ cannot be read",
      "scripts/probe.py:8: f_globals cannot be read",
      "scripts/probe.py:9: f_locals cannot be read"]),
    # #499 review round 2: a write to `sys.modules` under a computed key, a
    # Store the branch did not read, poisons the imports after it; measured
    # `[]` at e3f50a0 for `|=`. A literal key is read, as for a read.
    ("import sys\n"
     "def poison(k, fake):\n"
     "    sys.modules |= {k: fake}\n"
     "    sys.modules = dict(sys.modules)\n"
     "    del sys.modules[k]\n"
     "    sys.modules['json'] = fake\n",
     ["scripts/probe.py:3: sys.modules used other than by a literal key cannot be read",
      "scripts/probe.py:4: sys.modules used other than by a literal key cannot be read",
      "scripts/probe.py:4: sys.modules used other than by a literal key cannot be read",
      "scripts/probe.py:5: sys.modules used other than by a literal key cannot be read"]),
    # #499 review round 3: the script's own namespace under the name it runs
    # as, `globals()` by another name; measured `[]` at df2b782.
    ("import __main__\n"
     "import sys\n"
     "from __main__ import cell\n"
     "def main(n):\n"
     "    return getattr(__main__, n), vars(sys.modules['__mp_main__'])\n",
     ["scripts/probe.py:1: importing __main__ cannot be read",
      "scripts/probe.py:3: importing __main__.cell cannot be read",
      "scripts/probe.py:5: getattr on __main__ cannot be read",
      "scripts/probe.py:5: the string '__mp_main__' names a module the net reads"]),
    ("import sys\n"
     "def main(n):\n"
     "    return getattr(sys.modules['__main__'], n)\n"
     "if __name__ == '__main__' or '__main__' != __name__:\n"
     "    main('x')\n",
     ["scripts/probe.py:3: an attribute of sys.modules['__main__'] named at run time cannot be read",
      "scripts/probe.py:3: the string '__main__' names a module the net reads"]),
    # #499 review round 4, class D2: "unbound here" read off the file-wide
    # table, so an import of the name in another function turned the builtin
    # check off; measured `[]` at 72bbb04. The binding is refused, and a bare
    # name is the builtin.
    ("def cell(k):\n"
     "    return vars()[k], eval(k)\n"
     "def other():\n"
     "    from string import Template as vars\n"
     "    from ast import literal_eval as eval\n",
     ["scripts/probe.py:2: vars() cannot be read",
      "scripts/probe.py:2: eval cannot be read",
      "scripts/probe.py:4: vars is bound here (import), and is read as the builtin",
      "scripts/probe.py:5: eval is bound here (import), and is read as the builtin"]),
    # #499 review round 4, class A: a write over a read module's name, after
    # which every use elsewhere is still read as the original; measured `[]`
    # at 72bbb04. A write on anything else is not one.
    ("import asyncio\n"
     "import scripts.util\n"
     "from src.call_log.capture import context as ctx\n"
     "def patch(fake):\n"
     "    asyncio.wait_for = fake\n"
     "    del ctx.with_case\n"
     "    scripts.util.timeout = fake\n"
     "    asyncio.Timeout.reschedule = fake\n"
     "    fake.attr = 1\n",
     ["scripts/probe.py:5: writing wait_for on asyncio cannot be read",
      "scripts/probe.py:6: writing with_case on src.call_log.capture.context cannot be read",
      "scripts/probe.py:7: writing timeout on scripts.util cannot be read",
      "scripts/probe.py:8: writing reschedule on asyncio.Timeout cannot be read"]),
    # The controls: a module that is not one the net reads, by any of these,
    # and a membership test, which reads nothing.
    ("import importlib\n"
     "import pkgutil\n"
     "import sys\n"
     "def main():\n"
     "    return (pkgutil.resolve_name('json:dumps'), importlib.import_module('json'),\n"
     "            'asyncio' in sys.modules, 'src' not in sys.modules, 'see src/call_log/call.py')\n",
     []),
])
def test_a_module_the_net_reads_is_reached_only_by_a_dotted_name(probe, expected):
    """
    Every clause reads a name to say what is called; a module reached by a
    name computed at run time says nothing, whether it holds a stage, a
    wrapper or a primitive, or the tool that would look one up.
    """
    sources = _sources({
        JUDGE_ADAPTER: _ADAPTER,
        "src/call_log/call.py": "async def llm_call(r, p):\n    pass\ndef llm_call_sync(r, p):\n    pass\n",
        "scripts/probe.py": probe,
    })

    assert _unreadable_lookups(sources) == expected


def test_a_re_export_outside_the_governed_scope_is_followed_and_not_governed():
    """
    The resolution reads wider than the rule: a probe that takes a stage
    through a module under ``src/`` outside ``src/eval/`` is followed to the
    stage, and that module, which the rule does not govern, is not itself
    checked.
    """
    sources = _sources({
        _STAGE_PATH: _STAGE,
        "src/llm/stages.py": (
            "from src.eval.sufficiency.stage_x import tag_claims\n"
            "async def outside():\n"
            "    await tag_claims('q', 'a', {})\n"
        ),
        "scripts/probe.py": (
            "from src.llm.stages import tag_claims\n"
            "async def main():\n"
            "    await tag_claims('q', 'a', {})\n"
        ),
    })

    assert list(_sites(sources, _entry_points(sources))) == [("scripts/probe.py:3", False)]


def test_the_resolver_reads_all_of_src_and_scripts_from_disk():
    """
    Held to literals, so the pool cannot narrow to the rule's scope unseen: a
    re-export through ``src/llm/`` or ``src/call_log/`` would go unfollowed, and no
    file in today's tree has one to turn a clause red.
    """
    assert set(_on_disk()) >= {
        "src/call_log/call.py",
        "src/call_log/capture/context.py",
        "src/eval/sufficiency/llm.py",
        "src/call_log/run.py",
        "scripts/probe_a2_panel.py",
    }


def test_a_relative_import_in_a_package_init_resolves_to_that_package():
    """``from . import x`` in ``pkg/__init__.py`` is ``pkg.x``, not ``pkg``'s parent's."""
    sources = _sources({
        "src/eval/sufficiency/__init__.py": "from .stage_x import tag_claims\n",
        _STAGE_PATH: _STAGE,
        "scripts/probe.py": (
            "from src.eval.sufficiency import tag_claims\n"
            "async def main():\n"
            "    await tag_claims('q', 'a', {})\n"
        ),
    })

    assert list(_sites(sources, _entry_points(sources))) == [("scripts/probe.py:3", False)]


def test_a_re_export_cycle_terminates():
    sources = _sources({
        "src/eval/a.py": "from src.eval.b import x\n",
        "src/eval/b.py": "from src.eval.a import x\n",
        "scripts/probe.py": "from src.eval.a import x\nx()\n",
    })

    probe = next(s for s in sources if s.path == "scripts/probe.py")

    assert probe.qualify(probe.calls()[0].func) in {"src.eval.a.x", "src.eval.b.x"}


_UTIL = "def timeout(x):\n    return x\ndef dumps(x):\n    return x\n"


@pytest.mark.parametrize("probe, expected", [
    # One binding, and one target bound twice — by two asyncio paths to one
    # object, or through a re-export to one definition — are one target.
    ("from asyncio import timeout\n", []),
    ("from asyncio import timeout\n"
     "def later():\n"
     "    from asyncio.timeouts import timeout\n"
     "    return timeout\n",
     []),
    ("from src.eval.sufficiency.reexport import tag_claims\n"
     "def later():\n"
     "    from src.eval.sufficiency.stage_x import tag_claims\n"
     "    return tag_claims\n",
     []),
    # #460 item 3: a permitting miss, measured — the deferred import is read
    # last and wins, and `cell`'s `timeout`, which is asyncio's, read as util's.
    ("from asyncio import timeout\n"
     "async def cell(c):\n"
     "    async with timeout(5):\n"
     "        pass\n"
     "def _later():\n"
     "    from scripts.util import timeout\n"
     "    return timeout\n",
     ["scripts/probe.py:6: timeout is bound to asyncio.timeout and to scripts.util.timeout"]),
    ("from scripts.util import timeout\n"
     "from asyncio import timeout\n",
     ["scripts/probe.py:2: timeout is bound to scripts.util.timeout and to asyncio.timeout"]),
    ("import asyncio\n"
     "from scripts.util import timeout\n"
     "async def cell(c):\n"
     "    timeout = asyncio.timeout\n",
     ["scripts/probe.py:4: timeout is bound to scripts.util.timeout and to asyncio.timeout"]),
    ("from scripts.util import timeout\n"
     "def timeout(x):\n"
     "    return x\n",
     ["scripts/probe.py:2: timeout is bound to scripts.util.timeout and to scripts.probe.timeout"]),
    # The trade: a deliberate shadow is refused although benign, the later
    # binding being the one the use runs at run time ...
    ("from asyncio import timeout\n"
     "from scripts.util import timeout\n",
     ["scripts/probe.py:2: timeout is bound to asyncio.timeout and to scripts.util.timeout"]),
    # ... and a local shadow of nothing that imposes a deadline.
    ("from json import dumps\n"
     "def report(x):\n"
     "    from scripts.util import dumps\n"
     "    return dumps(x)\n",
     ["scripts/probe.py:3: dumps is bound to json.dumps and to scripts.util.dumps"]),
    # #499 review round 4, a sibling of class D the sweep found: the table is
    # one per file, so a binding the resolver does not read — a parameter, a
    # loop target, a nested `def`, an `except ... as` — left the name read as
    # the import everywhere. `with_case` as a parameter read as the wrapper,
    # and clause 2 reported the site wrapped; measured at 72bbb04.
    ("from src.call_log.capture.context import with_case\n"
     "from src.eval.sufficiency.stage_x import tag_claims\n"
     "async def cell(c, with_case=lambda cid, x: x):\n"
     "    await with_case(c, tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:3: with_case is bound here (parameter), which the resolver does not read"]),
    ("from asyncio import timeout\n"
     "async def cell(c):\n"
     "    for timeout in [5]:\n"
     "        pass\n",
     ["scripts/probe.py:3: timeout is bound here (store), which the resolver does not read"]),
    ("from scripts.util import dumps\n"
     "def report(x):\n"
     "    def dumps(y):\n"
     "        return y\n"
     "    return dumps(x)\n",
     ["scripts/probe.py:3: dumps is bound here (definition), which the resolver does not read"]),
    ("from scripts.util import timeout\n"
     "try:\n"
     "    pass\n"
     "except Exception as timeout:\n"
     "    pass\n",
     ["scripts/probe.py:4: timeout is bound here (except), which the resolver does not read"]),
    # #499 review round 6: PEP 695 type parameters, a binding kind the sites
    # did not read — `with_case` as one read as the wrapper, and clause 2
    # reported the site wrapped; measured at 2d94d3b. All three kinds.
    ("from src.call_log.capture.context import with_case\n"
     "from src.eval.sufficiency.stage_x import tag_claims\n"
     "async def cell[with_case](c):\n"
     "    await with_case(c, tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:3: with_case is bound here (type parameter), which the resolver does not read"]),
    ("from asyncio import timeout\n"
     "from scripts.util import dumps\n"
     "class Box[*timeout]:\n"
     "    pass\n"
     "def f[**dumps]():\n"
     "    pass\n",
     ["scripts/probe.py:3: timeout is bound here (type parameter), which the resolver does not read",
      "scripts/probe.py:5: dumps is bound here (type parameter), which the resolver does not read"]),
])
def test_a_name_bound_to_two_targets_in_one_governed_file_is_refused(probe, expected):
    """
    #460 item 3: the resolver keeps one target per name per file, so a name
    bound to two would be read as one of them wherever it is used. Measured
    at zero in the governed files when written, so it is refused rather than
    resolved per scope.
    """
    sources = _sources({
        _STAGE_PATH: _STAGE,
        "src/eval/sufficiency/reexport.py": _REEXPORT,
        "scripts/util.py": _UTIL,
        "scripts/probe.py": probe,
    })

    assert _twice_bound(sources) == expected


@pytest.mark.parametrize("files, expected", [
    # Explicit imports: the control.
    ({"scripts/probe.py": "from scripts.util2 import timeout\nfrom asyncio import wait\n"}, []),
    # #499 review round 3, class E: the star's asyncio `timeout`, outranked at
    # every use by a deferred import the twice-bound check saw alone;
    # measured `[]` at df2b782 by clause 4 and the twice-bound check both.
    ({"scripts/probe.py": (
        "from scripts.util2 import *\n"
        "from src.call_log.capture.context import with_case\n"
        "async def cell(c):\n"
        "    async with timeout(5):\n"
        "        pass\n"
        "def _later():\n"
        "    from scripts.util import timeout\n"
        "    return timeout\n")},
     ["scripts/probe.py:1: a star import of scripts.util2 binds names no check reads"]),
    # #500: a star of a module outside the pool, whose names the resolver
    # cannot know, in a file outside the governed scope too.
    ({"src/clause_and_effect/y.py": "from asyncio import *\n"},
     ["src/clause_and_effect/y.py:1: a star import of asyncio binds names no check reads"]),
])
def test_a_star_import_is_refused_in_every_file_the_pool_reads(files, expected):
    sources = _sources({"scripts/util.py": _UTIL, "scripts/util2.py": "from asyncio import timeout\n", **files})

    assert _star_imports(sources) == expected


@pytest.mark.parametrize("shim, expected", [
    # The control: a class's `__getattr__` is a method, not the module's.
    ("class Lazy:\n    def __getattr__(self, name):\n        return name\n", []),
    # #499 review round 8: PEP 562, measured `[]` at 7dea01a by clause 4 and
    # the twice-bound check — the probe's `timeout` is asyncio's at run time.
    ("def __getattr__(name):\n    import asyncio\n    return getattr(asyncio, name)\n",
     ["src/llm/shim.py:1: a module __getattr__ answers names no table reads"]),
    # Any binding kind at module scope, not only a `def`.
    ("import functools, asyncio\n__getattr__ = functools.partial(getattr, asyncio)\n",
     ["src/llm/shim.py:2: a module __getattr__ answers names no table reads"]),
])
def test_a_module_getattr_is_refused_in_every_file_the_pool_reads(shim, expected):
    sources = _sources({
        "src/llm/shim.py": shim,
        "scripts/probe.py": "from src.llm.shim import timeout\nasync def cell(c):\n    async with timeout(5):\n        pass\n",
    })

    assert _module_getattrs(sources) == expected


@pytest.mark.parametrize("hop, expected", [
    # The control: a non-governed module a governed name resolves through,
    # with one binding of the name, read as it is.
    ("from asyncio import timeout\n", []),
    # #499 review round 7, class B: the module's table settles the governed
    # name, and was not checked — a deferred import outranked asyncio's
    # module-level `timeout`, and clause 4 read util's; measured `[]` at 5599e18.
    ("from asyncio import timeout\n"
     "def _later():\n"
     "    from scripts.util import timeout\n"
     "    return timeout\n",
     ["src/clause_and_effect/x.py:3: timeout is bound to asyncio.timeout and to scripts.util.timeout"]),
    # ... a site the resolver does not read, that binds the module's attribute
    # — at module scope, or under `global` — ...
    ("import asyncio\n"
     "from scripts.util import timeout\n"
     "timeout = getattr(asyncio, 'timeout')\n",
     ["src/clause_and_effect/x.py:3: timeout is bound here (store), which the resolver does not read"]),
    ("import asyncio\n"
     "from scripts.util import timeout\n"
     "def rebind():\n"
     "    global timeout\n"
     "    timeout = getattr(asyncio, 'timeout')\n",
     ["src/clause_and_effect/x.py:5: timeout is bound here (store), which the resolver does not read"]),
    # ... but not a parameter or a local, which leaves `x.timeout` as the
    # table says: the module is read for an attribute, not for a scope.
    ("from asyncio import timeout\n"
     "def other(timeout):\n"
     "    return timeout\n",
     []),
    # ... and an alias the resolver did not record, where the resolution stops
    # at `x.timeout`, unchecked (the sweep of class B).
    ("import asyncio\n"
     "if True:\n"
     "    a = asyncio.timeout\n"
     "timeout = a\n",
     ["src/clause_and_effect/x.py:4: timeout is an alias the resolver did not record"]),
    # Inside a module-level block too, which binds the module's attribute;
    # the target deeper than the alias, so the one pass meets the alias first.
    ("import asyncio\n"
     "if True:\n"
     "    if True:\n"
     "        a = asyncio.timeout\n"
     "try:\n"
     "    timeout = a\n"
     "except NameError:\n"
     "    pass\n",
     ["src/clause_and_effect/x.py:6: timeout is an alias the resolver did not record"]),
])
def test_a_module_a_governed_name_resolves_through_is_held_to_one_binding(hop, expected):
    """
    The resolver reads every pool module a governed name passes through, so
    each such table is a premise of the governed resolution; checking the
    governed files alone left those premises unread (#499 review round 7).
    """
    sources = _sources({
        _STAGE_PATH: _STAGE,
        "scripts/util.py": _UTIL,
        "src/clause_and_effect/x.py": hop,
        "scripts/probe.py": (
            "from src.clause_and_effect.x import timeout\n"
            "async def cell(c):\n"
            "    async with timeout(5):\n"
            "        pass\n"
        ),
    })

    assert _twice_bound(sources) == expected


# ---- class F: every attribute rule, against every spelling -----------------
#
# #499 review round 5: each attribute rule had been written against one
# spelling, and each round found another. The rules now read one triple —
# (owner, attribute, read or write) — that :func:`_attribute_accesses` builds
# from all four spellings: `x.a`, `from x import a`, `getattr`/`hasattr`/
# `setattr`/`delattr(x, "a")` through any spelling of the tool, and
# `vars(x)["a"]` / `x.__dict__["a"]`. This matrix is each rule against each
# spelling, so a rule that reads fewer is one red row.
# A `*` or `**` splat on any of those tools says neither owner nor attribute,
# and is refused as a call, for every lookup tool at once (#499 review round 7;
# the "splats on every lookup tool" row of the next test).

_MATRIX_HEAD = "import asyncio\nimport builtins\nfrom builtins import getattr as ga\ndef cell():\n    pass\ndef f(k, v):\n"


@pytest.mark.parametrize("statement, expected", [
    pytest.param("    return cell.__globals__\n", ["scripts/probe.py:7: __globals__ cannot be read"], id="namespace x.a"),
    pytest.param("    from scripts.util import __globals__\n", ["scripts/probe.py:7: __globals__ cannot be read"], id="namespace import"),
    pytest.param("    return getattr(cell, '__globals__')\n", ["scripts/probe.py:7: the string '__globals__' names a namespace attribute"], id="namespace getattr"),
    pytest.param("    return builtins.getattr(cell, '__globals__')\n", ["scripts/probe.py:7: the string '__globals__' names a namespace attribute"], id="namespace builtins.getattr"),
    pytest.param("    return ga(cell, '__globals__')\n", ["scripts/probe.py:7: the string '__globals__' names a namespace attribute"], id="namespace aliased getattr"),
    pytest.param("    return hasattr(cell, '__globals__')\n", ["scripts/probe.py:7: the string '__globals__' names a namespace attribute"], id="namespace hasattr"),
    pytest.param("    setattr(cell, '__globals__', v)\n", ["scripts/probe.py:7: writing __globals__ on scripts.probe.cell cannot be read", "scripts/probe.py:7: the string '__globals__' names a namespace attribute"], id="namespace setattr"),
    pytest.param("    return vars(cell)['__globals__']\n", ["scripts/probe.py:7: the string '__globals__' names a namespace attribute"], id="namespace vars"),
    pytest.param("    return cell.__dict__['__globals__']\n", ["scripts/probe.py:7: __dict__ on scripts.probe.cell cannot be read", "scripts/probe.py:7: the string '__globals__' names a namespace attribute"], id="namespace __dict__"),
    pytest.param("    return asyncio.Timeout.__dict__\n", ["scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read"], id="dunder x.a"),
    pytest.param("    from asyncio import __dict__\n", ["scripts/probe.py:7: __dict__ on asyncio cannot be read"], id="dunder import"),
    pytest.param("    return getattr(asyncio.Timeout, '__dict__')\n", ["scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read"], id="dunder getattr"),
    pytest.param("    return builtins.getattr(asyncio.Timeout, '__dict__')\n", ["scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read"], id="dunder builtins.getattr"),
    pytest.param("    return ga(asyncio.Timeout, '__dict__')\n", ["scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read"], id="dunder aliased getattr"),
    pytest.param("    return vars(asyncio.Timeout)['__dict__']\n", ["scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read"], id="dunder vars"),
    pytest.param("    return asyncio.Timeout.__dict__['__dict__']\n", ["scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read", "scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read"], id="dunder __dict__"),
    pytest.param("    asyncio.Timeout.reschedule = v\n", ["scripts/probe.py:7: writing reschedule on asyncio.Timeout cannot be read"], id="write x.a"),
    pytest.param("    del asyncio.Timeout.reschedule\n", ["scripts/probe.py:7: writing reschedule on asyncio.Timeout cannot be read"], id="write del x.a"),
    pytest.param("    setattr(asyncio.Timeout, 'reschedule', v)\n", ["scripts/probe.py:7: writing reschedule on asyncio.Timeout cannot be read"], id="write setattr"),
    pytest.param("    builtins.setattr(asyncio.Timeout, 'reschedule', v)\n", ["scripts/probe.py:7: writing reschedule on asyncio.Timeout cannot be read"], id="write builtins.setattr"),
    pytest.param("    delattr(asyncio.Timeout, 'reschedule')\n", ["scripts/probe.py:7: writing reschedule on asyncio.Timeout cannot be read"], id="write delattr"),
    pytest.param("    vars(asyncio.Timeout)['reschedule'] = v\n", ["scripts/probe.py:7: writing reschedule on asyncio.Timeout cannot be read"], id="write vars"),
    pytest.param("    asyncio.Timeout.__dict__['reschedule'] = v\n", ["scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read", "scripts/probe.py:7: writing reschedule on asyncio.Timeout cannot be read"], id="write __dict__"),
    pytest.param("    return getattr(asyncio.Timeout, k)\n", ["scripts/probe.py:7: an attribute of asyncio.Timeout named at run time cannot be read"], id="computed getattr"),
    pytest.param("    setattr(asyncio.Timeout, k, v)\n", ["scripts/probe.py:7: an attribute of asyncio.Timeout named at run time cannot be read"], id="computed setattr"),
    pytest.param("    return vars(asyncio.Timeout)[k]\n", ["scripts/probe.py:7: an attribute of asyncio.Timeout named at run time cannot be read"], id="computed vars"),
    pytest.param("    return asyncio.Timeout.__dict__[k]\n", ["scripts/probe.py:7: __dict__ on asyncio.Timeout cannot be read", "scripts/probe.py:7: an attribute of asyncio.Timeout named at run time cannot be read"], id="computed __dict__"),
    pytest.param("    return getattr(asyncio, k)\n", ["scripts/probe.py:7: getattr on asyncio cannot be read"], id="computed on a module: the value rule, once"),
    pytest.param("    return asyncio.Timeout.reschedule, getattr(asyncio.Timeout, 'reschedule')\n", [], id="control read member"),
    pytest.param("    v.attr = 1\n    setattr(v, 'b', 2)\n    return getattr(v, 'a'), vars(v)['c']\n", [], id="control local"),
    # #499 review round 6: a computed name on any owner, since nothing says it
    # is not a namespace attribute — `getattr(g, k)`, `k == "__globals__"` at
    # run time; measured `[]` at 2d94d3b. The trade: `getattr(v, k)` on a
    # plain local is refused with it (0 in scope when written).
    pytest.param("    g = lambda: 0\n    return getattr(g, k)[v].wait_for, vars(v)[k]\n",
                 ["scripts/probe.py:8: an attribute of g named at run time cannot be read",
                  "scripts/probe.py:8: an attribute of v named at run time cannot be read"],
                 id="computed on a local"),
    # A fifth spelling of the namespace attributes: any other tool given the
    # name as a string, refused by the string.
    pytest.param("    import operator, inspect\n    return operator.attrgetter('f_globals'), inspect.getattr_static(cell, '__builtins__')\n",
                 ["scripts/probe.py:8: the string 'f_globals' names a namespace attribute",
                  "scripts/probe.py:8: the string '__builtins__' names a namespace attribute"],
                 id="namespace by any other tool"),
])
def test_every_attribute_rule_reads_every_spelling(statement, expected):
    sources = _sources({
        JUDGE_ADAPTER: _ADAPTER,
        "src/call_log/call.py": "async def llm_call(r, p):\n    pass\n",
        "scripts/util.py": _UTIL,
        "scripts/probe.py": _MATRIX_HEAD + statement,
    })

    assert _unreadable_lookups(sources) == expected


@pytest.mark.parametrize("probe, expected", [
    # The builtins the net reads by name, in every spelling: bare, through
    # `builtins`, under an alias imported from it, and held as a value (F3).
    pytest.param("def f(k):\n    return eval(k), builtins.eval(k)\nimport builtins\n",
                 ["scripts/probe.py:2: eval cannot be read", "scripts/probe.py:2: builtins.eval cannot be read"],
                 id="eval bare and dotted"),
    pytest.param("from builtins import eval as ev\ndef f(k):\n    return ev(k)\n",
                 ["scripts/probe.py:3: ev cannot be read"], id="eval imported under an alias"),
    pytest.param("from builtins import globals as g\ndef f(k):\n    return g()[k]\n",
                 ["scripts/probe.py:3: g() cannot be read"], id="globals imported under an alias"),
    pytest.param("def f():\n    ev = eval\n    sa = setattr\n    return ev, sa\n",
                 ["scripts/probe.py:2: eval cannot be read", "scripts/probe.py:3: setattr used as a value cannot be read"],
                 id="eval and setattr held as values"),
    # The class-body position, against every binding kind that binds a read
    # name: an alias (A4), an import of a module or of a name from one (F1).
    pytest.param("import asyncio\nclass K:\n    m = asyncio\n",
                 ["scripts/probe.py:3: asyncio used as a value cannot be read"], id="class body alias"),
    pytest.param("class K:\n    import asyncio\n    from asyncio import wait_for\n    from src.call_log.call import llm_call\n",
                 ["scripts/probe.py:2: an import in a class body is reached as K.name, which cannot be read",
                  "scripts/probe.py:3: an import in a class body is reached as K.name, which cannot be read",
                  "scripts/probe.py:4: an import in a class body is reached as K.name, which cannot be read"],
                 id="class body imports"),
    pytest.param("class K:\n    x: int = 1\n    def m(self):\n        import asyncio\n        return asyncio.sleep(0)\n",
                 [], id="control: an import in a method body"),
    # The import roots the resolver assumes (#499 review round 5, sys.path).
    pytest.param("import sys\nsys.path.insert(0, 'src/eval/sufficiency')\nsys.meta_path = []\n",
                 ["scripts/probe.py:2: sys.path changes the import roots the net assumes",
                  "scripts/probe.py:2: the string 'src/eval/sufficiency' names a module the net reads",
                  "scripts/probe.py:3: sys.meta_path changes the import roots the net assumes"],
                 id="sys.path and sys.meta_path"),
    pytest.param("from sys import path\npath.append('src/eval/sufficiency')\n",
                 ["scripts/probe.py:2: sys.path changes the import roots the net assumes",
                  "scripts/probe.py:2: the string 'src/eval/sufficiency' names a module the net reads"],
                 id="sys.path imported"),
    # #499 review round 7, class F: a `*` or `**` splat on a lookup tool,
    # whose arguments cannot be read; the getattr row measured `[]` at 5599e18.
    pytest.param("import importlib\ndef f(g, k, kw):\n"
                 "    return (getattr(*(g, k)), setattr(*(g, 'a', k)), vars(*(g,))[k], globals(*())[k],\n"
                 "            importlib.import_module(*(k,)), __import__(**kw))\n",
                 ["scripts/probe.py:3: getattr with splatted arguments cannot be read",
                  "scripts/probe.py:3: setattr with splatted arguments cannot be read",
                  "scripts/probe.py:3: vars with splatted arguments cannot be read",
                  "scripts/probe.py:3: globals with splatted arguments cannot be read",
                  "scripts/probe.py:4: importlib.import_module with splatted arguments cannot be read",
                  "scripts/probe.py:4: __import__ with splatted arguments cannot be read"],
                 id="splats on every lookup tool"),
    # #499 review round 7, class A: the resolvers accept more than one
    # spelling of a name, and the string net matched one; measured `[]` at
    # 5599e18. Now a read root followed by a separator or the end, anywhere
    # whitespace and separators are accepted around it.
    pytest.param("import pkgutil, pydoc, site\ndef f():\n"
                 "    return (pkgutil.resolve_name('asyncio:'), pkgutil.resolve_name('src.call_log.call:llm_call\\n'),\n"
                 "            pydoc.locate('asyncio..wait_for'), pydoc.locate('.asyncio'), site.addsitedir('src/eval/sufficiency'))\n",
                 ["scripts/probe.py:3: the string 'asyncio:' names a module the net reads",
                  "scripts/probe.py:3: the string 'src.call_log.call:llm_call\\n' names a module the net reads",
                  "scripts/probe.py:4: the string 'asyncio..wait_for' names a module the net reads",
                  "scripts/probe.py:4: the string '.asyncio' names a module the net reads",
                  "scripts/probe.py:4: the string 'src/eval/sufficiency' names a module the net reads"],
                 id="the resolvers' other spellings of a name"),
    pytest.param("def f():\n    return ('asyncio_helper', 'sys is down', 'see src/call_log/call.py', 'scripts_dir')\n",
                 [], id="control: a read root as part of a longer word or of prose"),
])
def test_the_builtins_the_positions_and_the_import_roots_in_every_spelling(probe, expected):
    sources = _sources({
        JUDGE_ADAPTER: _ADAPTER,
        "src/call_log/call.py": "async def llm_call(r, p):\n    pass\n",
        "scripts/probe.py": probe,
    })

    assert _unreadable_lookups(sources) == expected


# ---- the deadline clauses, on literal sources -----------------------------

_PROBE_HEAD = (
    "import asyncio\n"
    "from src.eval.sufficiency.stage_x import tag_claims\n"
    "from src.call_log.capture.context import deadline_in_force, with_case, with_deadline, without_deadline\n"
    "T = 240\n"
)


def _deadline_sources(body: str) -> list[_Source]:
    return _sources({_STAGE_PATH: _STAGE, "scripts/probe.py": _PROBE_HEAD + body})


@pytest.mark.parametrize("body, expected", [
    # The shape probe_a2_panel has.
    ("async def cell(c):\n"
     "    await with_deadline(T, with_case(c, tag_claims('q', 'a', {})))\n",
     []),
    # The shape round 1 checked, M1 of round 1 included.
    ("async def cell(c):\n"
     "    with deadline_in_force(T):\n"
     "        await asyncio.wait_for(with_case(c, tag_claims('q', 'a', {})), timeout=T)\n",
     ["scripts/probe.py:7: asyncio.wait_for imposes a deadline outside with_deadline",
      "scripts/probe.py:6: deadline_in_force named outside the wrappers"]),
    # N1 of round 2: built in the block, awaited after it.
    ("async def cell(c):\n"
     "    with deadline_in_force(T):\n"
     "        pending = asyncio.wait_for(with_case(c, tag_claims('q', 'a', {})), timeout=T)\n"
     "    return await pending\n",
     ["scripts/probe.py:7: asyncio.wait_for imposes a deadline outside with_deadline",
      "scripts/probe.py:6: deadline_in_force named outside the wrappers"]),
    # The root as a block, as round 2 left it: named, so refused.
    ("async def _run():\n"
     "    with deadline_in_force(None):\n"
     "        await with_case('c', tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:6: deadline_in_force named outside the wrappers"]),
    # N3c: another module path to the same object; and the tasks spelling.
    ("import asyncio.timeouts\n"
     "async def cell(c):\n"
     "    async with asyncio.timeouts.timeout(60):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:7: asyncio.timeouts.timeout imposes a deadline outside with_deadline"]),
    ("from asyncio import tasks\n"
     "async def cell(c):\n"
     "    await tasks.wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:7: asyncio.tasks.wait_for imposes a deadline outside with_deadline"]),
    # N9a (#459): a function-local alias of the module.
    ("async def cell(c):\n"
     "    aio = asyncio\n"
     "    await aio.wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:7: asyncio.wait_for imposes a deadline outside with_deadline"]),
    # N9b (#459): getattr on the module, whose attribute cannot be read.
    ("async def cell(c):\n"
     "    await getattr(asyncio, 'wait_for')(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:6: getattr on asyncio cannot be read"]),
    ("async def cell(c, obj):\n"
     "    return getattr(obj, 'case_id')\n",
     []),
    # #460 item 2: the module reached other than by a dotted name, measured
    # permitted before the fix. Passed to a call, `vars` as `getattr` was ...
    ("async def cell(c):\n"
     "    await vars(asyncio)['wait_for'](with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:6: vars on asyncio cannot be read"]),
    ("import inspect\n"
     "async def cell(c):\n"
     "    return dict(inspect.getmembers(asyncio))['wait_for']\n",
     ["scripts/probe.py:7: inspect.getmembers on asyncio cannot be read"]),
    # ... held where the resolver does not follow it ...
    ("MODULES = [asyncio]\n"
     "async def cell(c):\n"
     "    aio: object = asyncio\n"
     "    await aio.wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:5: asyncio used as a value cannot be read",
      "scripts/probe.py:7: asyncio used as a value cannot be read"]),
    # ... through a dunder attribute ...
    ("async def cell(c):\n"
     "    await asyncio.__dict__['wait_for'](with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:6: __dict__ on asyncio cannot be read"]),
    # ... or named by a string, or by a name computed at run time.
    ("import importlib\n"
     "async def cell(c):\n"
     "    await importlib.import_module('asyncio').wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:7: the string 'asyncio' names a module the net reads"]),
    ("import importlib\n"
     "async def cell(c):\n"
     "    await importlib.import_module('asyncio.tasks').wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:7: the string 'asyncio.tasks' names a module the net reads"]),
    ("async def cell(c):\n"
     "    await __import__('asyncio').wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:6: the string 'asyncio' names a module the net reads"]),
    ("import sys\n"
     "async def cell(c):\n"
     "    await sys.modules['asyncio'].wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:7: the string 'asyncio' names a module the net reads"]),
    ("import importlib\n"
     "async def cell(c, name):\n"
     "    await importlib.import_module(name).wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:7: importlib.import_module on a computed name cannot be read"]),
    # The namespaces a module is read from by key: every read but a literal
    # key naming another module, or an `in` test, is refused.
    ("import sys\n"
     "async def cell(c):\n"
     "    await sys.modules.get('asyncio').wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:7: sys.modules used other than by a literal key cannot be read",
      "scripts/probe.py:7: the string 'asyncio' names a module the net reads"]),
    ("async def cell(c):\n"
     "    await globals()['asyncio'].wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:6: globals() cannot be read",
      "scripts/probe.py:6: the string 'asyncio' names a module the net reads"]),
    ("import anyio\n"
     "import importlib\n"
     "async def cell(c):\n"
     "    with vars(anyio)['fail_after'](5):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n"
     "    with anyio.__dict__['fail_after'](5):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n"
     "    with importlib.import_module('anyio').fail_after(5):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:8: vars on anyio cannot be read",
      "scripts/probe.py:10: __dict__ on anyio cannot be read",
      "scripts/probe.py:12: the string 'anyio' names a module the net reads"]),
    # The trade: a benign use is refused with the rest.
    ("import sys\n"
     "def describe():\n"
     "    return asyncio.__name__, sys.modules[__name__]\n",
     ["scripts/probe.py:7: __name__ on asyncio cannot be read",
      "scripts/probe.py:7: sys.modules used other than by a literal key cannot be read"]),
    # Another module by a string, and the module by a dotted name, are read.
    ("import importlib\n"
     "import sys\n"
     "def codec():\n"
     "    return importlib.import_module('json'), sys.modules['json'], asyncio.run, 'anyio' in sys.modules\n",
     []),
    # #460 item 7: a `**` splat on a primitive that is one when given a
    # deadline, whose arguments cannot be read; measured permitted before the fix.
    ("async def cell(c):\n"
     "    await asyncio.wait([asyncio.ensure_future(with_case(c, tag_claims('q', 'a', {})))], **{'timeout': 60})\n",
     ["scripts/probe.py:6: asyncio.wait imposes a deadline outside with_deadline"]),
    ("async def cell(c, kw):\n"
     "    for f in asyncio.as_completed([with_case(c, tag_claims('q', 'a', {}))], **kw):\n"
     "        await f\n",
     ["scripts/probe.py:6: asyncio.as_completed imposes a deadline outside with_deadline"]),
    ("import anyio\n"
     "async def cell(c, opts):\n"
     "    with anyio.CancelScope(**opts):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:7: anyio.CancelScope imposes a deadline outside with_deadline"]),
    # N3a, N3b: given a timeout (keyword-only on 3.13, #459); and none given.
    ("async def cell(c):\n"
     "    await asyncio.wait([asyncio.ensure_future(with_case(c, tag_claims('q', 'a', {})))], timeout=60)\n",
     ["scripts/probe.py:6: asyncio.wait imposes a deadline outside with_deadline"]),
    ("async def cell(c):\n"
     "    for f in asyncio.as_completed([with_case(c, tag_claims('q', 'a', {}))], timeout=60):\n"
     "        await f\n",
     ["scripts/probe.py:6: asyncio.as_completed imposes a deadline outside with_deadline"]),
    ("async def cell(c):\n"
     "    await asyncio.wait([asyncio.ensure_future(with_case(c, tag_claims('q', 'a', {})))])\n"
     "    for f in asyncio.as_completed([with_case(c, tag_claims('q', 'a', {}))], timeout=None):\n"
     "        await f\n",
     []),
    # The absolute forms, and a reference whose arguments cannot be read.
    ("async def cell(c, when):\n"
     "    async with asyncio.timeout_at(when):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:6: asyncio.timeout_at imposes a deadline outside with_deadline"]),
    ("import functools\n"
     "bounded = functools.partial(asyncio.wait, timeout=5)\n",
     ["scripts/probe.py:6: asyncio.wait imposes a deadline outside with_deadline"]),
    # anyio, by name and by a CancelScope given a deadline; one without is none.
    ("import anyio\n"
     "async def cell(c):\n"
     "    with anyio.fail_after(5):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n"
     "    with anyio.CancelScope(deadline=5):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n"
     "    with anyio.CancelScope():\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:7: anyio.fail_after imposes a deadline outside with_deadline",
      "scripts/probe.py:9: anyio.CancelScope imposes a deadline outside with_deadline"]),
    # #499 review round 1, class B: a primitive, or deadline_in_force, as the
    # inner part of a dotted name is one named and not called.
    ("async def cell(c):\n"
     "    await asyncio.wait_for.__call__(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:6: asyncio.wait_for imposes a deadline outside with_deadline",
      "scripts/probe.py:6: __call__ on asyncio.wait_for cannot be read"]),
    ("async def cell(c):\n"
     "    with deadline_in_force.__wrapped__(T):\n"
     "        await with_case(c, tag_claims('q', 'a', {}))\n",
     ["scripts/probe.py:6: deadline_in_force named outside the wrappers",
      "scripts/probe.py:6: __wrapped__ on src.call_log.capture.context.deadline_in_force cannot be read"]),
    # #499 review round 3, class D: an alias the resolver never recorded —
    # `b = a` walked before the `if` that binds `a` — was exempt as one it
    # follows; measured `[]` at df2b782, in a function and at module level.
    ("async def cell(c):\n"
     "    if True:\n"
     "        a = asyncio\n"
     "    b = a\n"
     "    await b.wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:8: asyncio used as a value cannot be read"]),
    ("if True:\n"
     "    a = asyncio\n"
     "b = a\n"
     "async def cell(c):\n"
     "    await b.wait_for(with_case(c, tag_claims('q', 'a', {})), 60)\n",
     ["scripts/probe.py:7: asyncio used as a value cannot be read"]),
])
def test_clause_4_admits_no_deadline_but_the_wrappers(body, expected):
    assert _raw_deadlines(_deadline_sources(body)) == expected


_MAIN = "async def main():\n    await with_case('c', tag_claims('q', 'a', {}))\n"


@pytest.mark.parametrize("body, expected", [
    # The root every judged entry point has.
    (_MAIN +
     "async def _run():\n"
     "    await without_deadline(main())\n"
     "asyncio.run(_run())\n",
     []),
    (_MAIN + "asyncio.run(without_deadline(main()))\n", []),
    # The root forgotten: the root use is named.
    (_MAIN +
     "async def _run():\n"
     "    await main()\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:9: scripts.probe._run"]),
    # Inside with_deadline's coroutine: covered, and nothing above needs to.
    ("async def main():\n"
     "    await with_deadline(T, with_case('c', tag_claims('q', 'a', {})))\n"
     "asyncio.run(main())\n",
     []),
    # R3-1 and its siblings: main() built where no wrapper takes it.
    (_MAIN +
     "async def _run():\n"
     "    coros = []\n"
     "    coros.append(main())\n"
     "    await without_deadline(asyncio.gather(*coros))\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:11: scripts.probe._run"]),
    (_MAIN +
     "async def _run():\n"
     "    pending = main()\n"
     "    await without_deadline(pending)\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:10: scripts.probe._run"]),
    # Scheduled on the way to the wrapper: the Task starts outside it.
    (_MAIN +
     "async def _run():\n"
     "    await without_deadline(asyncio.ensure_future(main()))\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:9: scripts.probe._run"]),
    # A sync function in the slot runs its body at the call, outside the wrapper.
    (_MAIN +
     "def start():\n"
     "    return asyncio.ensure_future(main())\n"
     "async def _run():\n"
     "    await without_deadline(start())\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:11: scripts.probe._run"]),
    # An async def on the way only creates a coroutine: read through.
    (_MAIN +
     "async def wrap(c):\n"
     "    return await c\n"
     "async def _run():\n"
     "    await without_deadline(wrap(main()))\n"
     "asyncio.run(_run())\n",
     []),
    # The stage call in with_case's case-id slot is not on the coroutine's path.
    ("async def main(other):\n"
     "    await without_deadline(with_case(tag_claims('q', 'a', {}), other))\n"
     "asyncio.run(main(None))\n",
     ["scripts/probe.py:7: scripts.probe.main"]),
    # One branch declared and one not is undeclared.
    ("async def main(flag):\n"
     "    if flag:\n"
     "        await without_deadline(with_case('c', tag_claims('q', 'a', {})))\n"
     "    await with_case('c', tag_claims('q', 'a', {}))\n"
     "asyncio.run(main(True))\n",
     ["scripts/probe.py:9: scripts.probe.main"]),
    # From a lambda, or a nested function, is a root use.
    (_MAIN + "asyncio.run(asyncio.gather(*map(lambda _: main(), [1])))\n",
     ["scripts/probe.py:7: scripts.probe.main"]),
    ("async def main(cases):\n"
     "    async def one(c):\n"
     "        return await with_case(c, tag_claims('q', 'a', {}))\n"
     "    await without_deadline(asyncio.gather(*[one(c) for c in cases]))\n",
     ["scripts/probe.py:7: src.eval.sufficiency.stage_x.tag_claims"]),
    # A library function no one calls is no violation until someone does.
    ("async def library(c):\n"
     "    return await with_case(c, tag_claims('q', 'a', {}))\n",
     []),
    # #499 review round 1, class B: the stage reached through an attribute
    # of it, at a root, is a use and is undeclared.
    ("asyncio.run(without_deadline(tag_claims.__call__('q', 'a', {})))\n",
     ["scripts/probe.py:5: src.eval.sufficiency.stage_x.tag_claims"]),
    # #499 review round 3, a sibling of class D: an async def read through as
    # create-only on the claim that its name is still the async def; a
    # decorator, or a later rebinding, may put a function that runs code
    # there. Measured `[]` at df2b782.
    (_MAIN +
     "def deco(f):\n"
     "    return f\n"
     "@deco\n"
     "async def wrap(c):\n"
     "    return await c\n"
     "async def _run():\n"
     "    await without_deadline(wrap(main()))\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:14: scripts.probe._run"]),
    # Rebound by a call the resolver does not read as a binding; an alias
    # (`wrap = asyncio.ensure_future`) it reads, and was refused before.
    (_MAIN +
     "def deco(f):\n"
     "    return f\n"
     "async def wrap(c):\n"
     "    return await c\n"
     "wrap = deco(wrap)\n"
     "async def _run():\n"
     "    await without_deadline(wrap(main()))\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:14: scripts.probe._run"]),
    # #499 review round 4, class D1: the name is still that async def,
    # checked by node and not by name, so a later `def`, a later decorated
    # `async def` or a later `class` of the name passed; measured `[]` at 72bbb04.
    (_MAIN +
     "async def wrap(c):\n"
     "    return await c\n"
     "def wrap(c):\n"
     "    return asyncio.ensure_future(c)\n"
     "async def _run():\n"
     "    await without_deadline(wrap(main()))\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:13: scripts.probe._run"]),
    (_MAIN +
     "def deco(f):\n"
     "    return f\n"
     "async def wrap(c):\n"
     "    return await c\n"
     "@deco\n"
     "async def wrap(c):\n"
     "    return await c\n"
     "async def _run():\n"
     "    await without_deadline(wrap(main()))\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:16: scripts.probe._run"]),
    (_MAIN +
     "async def wrap(c):\n"
     "    return await c\n"
     "class wrap:\n"
     "    def __init__(self, c):\n"
     "        asyncio.ensure_future(c)\n"
     "async def _run():\n"
     "    await without_deadline(wrap(main()))\n"
     "asyncio.run(_run())\n",
     ["scripts/probe.py:14: scripts.probe._run"]),
])
def test_clause_5_wants_a_wrapper_on_every_path_from_a_root_to_a_stage(body, expected):
    sources = _deadline_sources(body)

    assert _undeclared_roots(sources, _entry_points(sources)) == expected


@pytest.mark.parametrize("writer, expected", [
    ({}, []),  # the control: nothing writes over `wrap`, which is read through
    # #499 review round 4, class D1: written over from another file, governed
    # or not; measured `[]` at 72bbb04.
    ({"scripts/patch.py": "import scripts.util3\nscripts.util3.wrap = print\n"},
     ["scripts/probe.py:10: scripts.probe._run"]),
    ({"src/clause_and_effect/z.py": "from scripts import util3\nsetattr(util3, 'wrap', print)\n"},
     ["scripts/probe.py:10: scripts.probe._run"]),
    ({"src/clause_and_effect/z.py": "from scripts import util3\ndel util3.wrap\n"},
     ["scripts/probe.py:10: scripts.probe._run"]),
    # #499 review round 5: the other spellings of a write, read through the
    # same attribute triple as the governed rules; measured `[]` at e2b3455.
    ({"src/clause_and_effect/z.py": "from scripts import util3\nutil3.__dict__['wrap'] = print\n"},
     ["scripts/probe.py:10: scripts.probe._run"]),
    ({"src/clause_and_effect/z.py": "from scripts import util3\nvars(util3)['wrap'] = print\n"},
     ["scripts/probe.py:10: scripts.probe._run"]),
    ({"src/clause_and_effect/z.py": "import builtins\nfrom scripts import util3\nbuiltins.setattr(util3, 'wrap', print)\n"},
     ["scripts/probe.py:10: scripts.probe._run"]),
    ({"src/clause_and_effect/z.py": "from scripts import util3\ndef f(c):\n    return c\nutil3.wrap.__code__ = f.__code__\n"},
     ["scripts/probe.py:10: scripts.probe._run"]),
    # #499 review round 6: through a re-export, matched by the defining name
    # and not the spelling; measured `[]` at 2d94d3b.
    ({"scripts/reexp.py": "from scripts.util3 import wrap\n",
      "src/clause_and_effect/z.py": "from scripts import reexp\nreexp.wrap = print\n"},
     ["scripts/probe.py:10: scripts.probe._run"]),
    # Open outside the governed scope: a write in any spelling
    # `_attribute_accesses` does not read. Two examples, not the boundary.
    ({"src/clause_and_effect/z.py": "from scripts import util3\ndef f(k):\n    setattr(util3, k, print)\n"}, []),
    ({"src/clause_and_effect/z.py": "from scripts import util3\nsa = setattr\nsa(util3, 'wrap', print)\n"}, []),
])
def test_clause_5_does_not_read_through_an_async_def_another_file_writes_over(writer, expected):
    sources = _sources({
        _STAGE_PATH: _STAGE,
        "scripts/util3.py": "async def wrap(c):\n    return await c\n",
        "scripts/probe.py": _PROBE_HEAD + _MAIN + (
            "from scripts import util3\n"
            "async def _run():\n"
            "    await without_deadline(util3.wrap(main()))\n"
            "asyncio.run(_run())\n"
        ),
        **writer,
    })

    assert _undeclared_roots(sources, _entry_points(sources)) == expected


@pytest.mark.parametrize("body, expected", [
    (_MAIN +
     "async def _run():\n"
     "    await without_deadline(main())\n"
     "asyncio.run(_run())\n",
     []),
    # Below a root, inside a caller's bound: a claim of no deadline where there is one.
    ("async def cell():\n"
     "    await without_deadline(with_case('c', tag_claims('q', 'a', {})))\n"
     "async def main():\n"
     "    await with_deadline(T, cell())\n",
     ["scripts/probe.py:6"]),
    (_MAIN + "asyncio.run(without_deadline(main()))\n", []),
    # R4-1 of #435 review round 4: called from module level, under a bound.
    ("async def cell():\n"
     "    await without_deadline(with_case('c', tag_claims('q', 'a', {})))\n"
     "asyncio.run(with_deadline(T, cell()))\n",
     ["scripts/probe.py:6"]),
    # The first argument of a call that is not asyncio.run is not the start.
    ("async def cell():\n"
     "    await without_deadline(with_case('c', tag_claims('q', 'a', {})))\n"
     "asyncio.get_event_loop().run_until_complete(cell())\n",
     ["scripts/probe.py:6"]),
    # Named at module level is used from above too.
    ("async def cell():\n"
     "    await without_deadline(with_case('c', tag_claims('q', 'a', {})))\n"
     "HANDLERS = [cell]\n",
     ["scripts/probe.py:6"]),
    # The process's own start, under the usual guard and with options.
    (_MAIN +
     "async def _run():\n"
     "    await without_deadline(main())\n"
     "if __name__ == '__main__':\n"
     "    asyncio.run(_run(), debug=True)\n",
     []),
    # #499 review round 1, a sibling of class B: without_deadline named other
    # than as a callee, which clause 6, reading calls only, did not see.
    ("import functools\n"
     "async def cell():\n"
     "    await without_deadline.__call__(with_case('c', tag_claims('q', 'a', {})))\n"
     "    await functools.partial(without_deadline)(with_case('c', tag_claims('q', 'a', {})))\n"
     "async def main():\n"
     "    await with_deadline(T, cell())\n",
     ["scripts/probe.py:7", "scripts/probe.py:8"]),
])
def test_clause_6_declares_none_only_at_a_root(body, expected):
    assert _none_below_a_root(_deadline_sources(body)) == expected


# ---- the rule, on the tree -------------------------------------------------


def test_the_derivation_finds_at_least_the_five_stages_and_no_caller_of_them():
    """
    Held to literals so a derivation that broke and found nothing cannot pass
    the clauses below vacuously. A superset, so a sixth stage needs no edit
    here; and the two aggregators, which call stages and not ``stage_call``,
    are absent — the derivation is non-transitive.
    """
    entries = _entry_points(_sources(_on_disk()))

    assert entries >= {
        "src.eval.sufficiency.stage_a1.write_shortest_answer",
        "src.eval.sufficiency.stage_a2.tag_claims",
        "src.eval.sufficiency.stage_a.decompose",
        "src.eval.sufficiency.stage_b.answer_blind",
        "src.eval.sufficiency.stage_c.adjudicate",
    }
    assert "src.eval.sufficiency.stage_a_twocall.decompose" not in entries
    assert "src.eval.sufficiency.judge.probe_case" not in entries


def test_every_stage_call_site_in_scope_is_case_wrapped():
    sources = _sources(_on_disk())
    sites = list(_sites(sources, _entry_points(sources)))

    assert [site for site, wrapped in sites if not wrapped] == []
    # 15 when written (#21's count): 10 probes, judge.py's three,
    # stage_a_twocall.py's two. A floor, so the check cannot pass on none.
    assert len(sites) >= 15


def test_every_stage_call_is_in_a_function_the_derivation_can_name():
    assert _unnameable_stage_calls(_sources(_on_disk())) == []


def test_no_stage_function_in_scope_is_used_by_reference():
    sources = _sources(_on_disk())

    assert _references(sources, _entry_points(sources)) == []


def test_only_the_judge_adapter_calls_the_wrappers_in_scope():
    """Clause 3 — the premise under which phase 1 is exhaustive."""
    sources = _sources(_on_disk())

    assert _wrapper_callers(sources) == []
    assert _wrapper_references(sources) == []


def test_no_name_in_scope_is_bound_to_two_targets_in_one_file():
    """
    #460 item 3: the premise under which one target per name per file is a
    resolution. Zero when written, over 33 governed files, 701 bindings, 474
    of them imports; the floors below hold both counts to literals, so a
    collection that broke, or dropped a kind of binding, cannot pass on less.
    """
    sources = _sources(_on_disk())
    governed = _governed(sources)
    imports = [b for s in governed for b in s.bindings if b[3] == "import"]

    assert _twice_bound(sources) == []
    assert _star_imports(sources) == []
    assert _module_getattrs(sources) == []
    assert len(governed) >= 33
    assert sum(len(s.bindings) for s in governed) >= 701
    assert len(imports) >= 474


def test_no_outer_deadline_in_scope_is_imposed_but_by_with_deadline():
    """
    Clause 4. Five ``with_deadline`` calls when written: the two probes whose
    deadline wraps a stage call and the three wire probes'. A floor, so the
    clause cannot pass on a tree that imposes no deadline at all; and the
    vocabulary is held to literals, so it cannot empty unseen.
    """
    sources = _sources(_on_disk())
    imposed = [
        c for s in _governed(sources) for c in s.calls() if s.qualify(c.func) == WITH_DEADLINE
    ]

    assert _raw_deadlines(sources) == []
    assert len(imposed) >= 5
    # The string net read 2617 literals when written, none naming a read
    # module (#499 review round 1); a floor, so it cannot pass reading none.
    assert sum(1 for s in _governed(sources) for n in ast.walk(s.tree) if _literal(n) is not None) >= 2617
    assert {asyncio.wait_for, asyncio.timeout, asyncio.timeout_at} <= ALWAYS_A_DEADLINE
    assert {asyncio.wait, asyncio.as_completed} <= set(A_DEADLINE_WHEN_GIVEN)


def test_every_path_from_a_root_to_a_stage_site_crosses_a_declaration():
    """
    Clause 5. The functions that reach a stage undeclared are held to a floor
    of literals, so a derivation that broke and found none cannot pass vacuously:
    ``judge.main`` is below its root's declaration and reaches undeclared, and
    ``stage_a_twocall.decompose`` is the library function no one calls.
    """
    sources = _sources(_on_disk())
    entries = _entry_points(sources)

    assert _undeclared_roots(sources, entries) == []
    assert _reaching_undeclared(sources, entries) >= {
        "src.eval.sufficiency.judge.probe_case",
        "src.eval.sufficiency.judge.main",
        "src.eval.sufficiency.stage_a_twocall.decompose",
        "scripts.probe_a1_stability.main",
    }


def test_none_is_declared_only_at_a_root():
    """Clause 6. Eleven root declarations when written, one per judged entry point."""
    sources = _sources(_on_disk())
    nones = [
        c for s in _governed(sources) for c in s.calls() if s.qualify(c.func) == WITHOUT_DEADLINE
    ]

    assert _none_below_a_root(sources) == []
    assert len(nones) >= 11
