"""
Case attribution and the deadline in force (#435): ``with_case``,
``deadline_in_force`` and the unattributed-case register.

**Observed at the call row.** Each test drives :func:`src.llm.call.llm_call`
(or the judge's :func:`~src.eval.sufficiency.llm.stage_call` over it) with a
fake runnable, and reads what reached the repository boundary, which is a list.
The log is enabled through the gate's own inputs, as ``test_db_capture``'s
``wrapper`` fixture does, so nothing here can reach a database.

Expected values are literals: the case ids, the deadline columns, the warning
text and the report line.
"""
import asyncio
import logging
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.db import engine as engine_module
from src.db.capture import context as context_module
from src.db.capture import recorder
from src.db.capture.context import deadline_in_force, reset_run, with_case
from src.db.models import LlmRun
from src.llm.call import llm_call, llm_call_sync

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


@pytest.mark.parametrize("seconds", [0, -1, -0.5, float("nan"), float("inf")])
def test_a_bound_that_is_not_a_positive_finite_number_raises_before_any_call(rows, seconds):
    """
    #385: a declaration of 0 or less raises at the declaration, so the bug is
    found on the first run and before a model call is paid for. NaN and
    infinity too: *no bound* is spelled ``None``, and a second spelling of it
    would be a fourth state the three-state columns cannot hold.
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
# The unattributed-case register
# --------------------------------------------------------------------------


@pytest.fixture
def judged(rows):
    """``stage_call`` over the same fake, with the register fresh before and after."""
    from src.db.capture.context import reset_unattributed
    from src.eval.sufficiency.llm import stage_call

    reset_unattributed()

    async def call(stage: str, case_id: str | None = None):
        coro = stage_call(_Runnable(), "p", model_params=MODEL_PARAMS, stage=stage)
        return await (with_case(case_id, coro) if case_id is not None else coro)

    yield call
    reset_unattributed()


def judge_records(caplog):
    return [
        (r.levelname, r.getMessage())
        for r in caplog.records if r.name == "src.eval.sufficiency.llm"
    ]


def test_an_unattributed_stage_call_warns_once_per_stage_and_counts_the_rest(judged, caplog):
    from src.db.capture.context import UNATTRIBUTED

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


def test_a_case_wrapped_stage_call_is_neither_warned_nor_counted(judged, rows, caplog):
    from src.db.capture.context import UNATTRIBUTED

    async def main():
        await judged("A2", "gdpr_art5_case1")
        await judged("C", "synthetic:a2_examples_1")

    with caplog.at_level(logging.INFO, logger="src.eval.sufficiency.llm"):
        asyncio.run(main())

    assert judge_records(caplog) == []
    assert UNATTRIBUTED.by_stage() == {}
    assert [r.case_id for r in rows] == ["gdpr_art5_case1", "synthetic:a2_examples_1"]


def test_the_product_path_is_never_counted(judged):
    """``llm_call_sync`` does not pass through the judge's adapter, so it cannot be seen."""
    from src.db.capture.context import UNATTRIBUTED

    _call("sync")
    _call("async")

    assert UNATTRIBUTED.by_stage() == {}


@pytest.mark.parametrize("counts, line", [
    ({}, "Call log: every judge call named its case."),
    ({"A2": 3, "B": 1},
     "Call log: 4 judge calls named no case (A2: 3, B: 1); their rows have a null case_id."),
])
def test_the_register_s_report_line(counts, line):
    from src.db.capture.context import UNATTRIBUTED, reset_unattributed

    reset_unattributed()
    for stage, n in counts.items():
        for _ in range(n):
            UNATTRIBUTED.record(stage)

    assert UNATTRIBUTED.report() == line
    reset_unattributed()


# --------------------------------------------------------------------------
# The static net: every stage call site in scope is case-wrapped (#21)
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
# **Clause 2**: a call to an entry point may appear only as a direct argument
# of a call to `with_case`. An argument, not a block body, so it is one
# structural property. `decompose` names two functions (`stage_a` and
# `stage_a_twocall`); names are resolved to their defining module, so the two
# are told apart, and both are stage calls either way.
#
# **Clause 3**: nothing in scope calls `llm_call` or `llm_call_sync` except
# `src/eval/sufficiency/llm.py`. This is **not a second net; it is the premise
# under which phase 1 is exhaustive**, because phase 1 keys on the one name
# `stage_call`. Delete it and the derivation silently narrows.
#
# **The scope is `src/eval/` and `scripts/`**, and a scope is not an exemption
# list: it names the directories the rule governs. Most stage calls in the tree
# are unit tests calling stages against fakes, which would be testing the
# boundary rather than the stage if forced to wrap.
#
# Names are resolved through imports, aliases included (`import ... as`), and
# a binding is taken from anywhere in the file, deferred imports included; two
# different bindings of one name in one file would be conflated, which no file
# in scope does.

import ast  # noqa: E402 — the section's own imports, kept with it
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
STAGE_CALL = "src.eval.sufficiency.llm.stage_call"
WITH_CASE = "src.db.capture.context.with_case"
WRAPPERS = {"src.llm.call.llm_call", "src.llm.call.llm_call_sync"}
JUDGE_ADAPTER = "src/eval/sufficiency/llm.py"


def _module_of(path: str) -> str:
    dotted = path[: -len(".py")].replace("/", ".")
    return dotted[: -len(".__init__")] if dotted.endswith(".__init__") else dotted


class _Source:
    """One file: its tree, its module name, and what each local name resolves to."""

    def __init__(self, path: str, text: str):
        self.path = path
        self.module = _module_of(path)
        self.tree = ast.parse(text)
        self.parent = {
            child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)
        }
        self.names: dict[str, str] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    package = self.module.split(".")[: -node.level]
                    base = ".".join([*package, base] if base else package)
                for alias in node.names:
                    self.names[alias.asname or alias.name] = f"{base}.{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.names[alias.asname] = alias.name
                    else:
                        head = alias.name.split(".")[0]
                        self.names[head] = head
        for node in self.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.names[node.name] = f"{self.module}.{node.name}"

    def qualify(self, expr: ast.expr) -> str | None:
        """The dotted name an expression refers to, if it is a resolvable name."""
        attrs = []
        while isinstance(expr, ast.Attribute):
            attrs.append(expr.attr)
            expr = expr.value
        if not isinstance(expr, ast.Name) or expr.id not in self.names:
            return None
        return ".".join([self.names[expr.id], *reversed(attrs)])

    def calls(self, node: ast.AST = None):
        return [n for n in ast.walk(node or self.tree) if isinstance(n, ast.Call)]


def _own_calls(function: ast.AST):
    """The calls in a function's own body, not in a function defined inside it."""
    stack, found = list(ast.iter_child_nodes(function)), []
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            found.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return found


def _sources(texts: dict[str, str]) -> list[_Source]:
    return [_Source(path, text) for path, text in sorted(texts.items())]


def _entry_points(sources: list[_Source]) -> set[str]:
    """Phase 1: module-level functions whose own body calls ``stage_call``."""
    return {
        f"{s.module}.{node.name}"
        for s in sources
        for node in s.tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(s.qualify(c.func) == STAGE_CALL for c in _own_calls(node))
    }


def _unnameable_stage_calls(sources: list[_Source]) -> list[str]:
    """``stage_call`` sites phase 1 cannot name: outside any module-level function's own body."""
    named = {
        id(c)
        for s in sources
        for node in s.tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for c in _own_calls(node)
    }
    return [
        f"{s.path}:{c.lineno}"
        for s in sources for c in s.calls()
        if s.qualify(c.func) == STAGE_CALL and id(c) not in named
    ]


def _sites(sources: list[_Source], entries: set[str]):
    """Every call to an entry point, with whether ``with_case`` wraps it."""
    for s in sources:
        for call in s.calls():
            if s.qualify(call.func) not in entries:
                continue
            parent = s.parent.get(call)
            wrapped = (
                isinstance(parent, ast.Call)
                and s.qualify(parent.func) == WITH_CASE
                and call in parent.args
            )
            yield f"{s.path}:{call.lineno}", wrapped


def _references(sources: list[_Source], entries: set[str]) -> list[str]:
    """An entry point named other than as the callee of a call, which clause 2 cannot see."""
    found = []
    for s in sources:
        for node in ast.walk(s.tree):
            if not isinstance(node, (ast.Name, ast.Attribute)) or s.qualify(node) not in entries:
                continue
            parent = s.parent.get(node)
            if isinstance(parent, ast.Attribute):
                continue  # the inner part of a longer dotted name
            if isinstance(parent, ast.Call) and parent.func is node:
                continue
            found.append(f"{s.path}:{node.lineno}")
    return found


def _wrapper_callers(sources: list[_Source]) -> list[str]:
    """Clause 3: calls to ``llm_call``/``llm_call_sync`` outside the judge's adapter."""
    return [
        f"{s.path}:{c.lineno}"
        for s in sources if s.path != JUDGE_ADAPTER
        for c in s.calls() if s.qualify(c.func) in WRAPPERS
    ]


def _in_scope() -> dict[str, str]:
    listed = subprocess.run(
        ["git", "ls-files", "--", "src/eval", "scripts"],
        cwd=REPO, capture_output=True, text=True, check=True,
    ).stdout.split()
    return {p: (REPO / p).read_text() for p in listed if p.endswith(".py")}


# ---- the matcher, on literal sources --------------------------------------

_STAGE = (
    "from src.eval.sufficiency.llm import stage_call\n"
    "async def tag_claims(q, a, p):\n"
    "    return await stage_call(None, q, model_params=p, stage='A2')\n"
    "async def helper(q):\n"
    "    return q\n"
)


@pytest.mark.parametrize("probe, expected", [
    ("from src.eval.sufficiency.stage_x import tag_claims\n"
     "from src.db.capture.context import with_case\n"
     "async def main():\n"
     "    await with_case('gdpr_art5_case1', tag_claims('q', 'a', {}))\n",
     [("scripts/probe.py:4", True)]),
    ("from src.eval.sufficiency.stage_x import tag_claims as tc\n"
     "async def main():\n"
     "    await tc('q', 'a', {})\n",
     [("scripts/probe.py:3", False)]),
    ("from src.eval.sufficiency.stage_x import tag_claims\n"
     "from src.db.capture.context import with_case as wc\n"
     "async def main():\n"
     "    await wc('c', tag_claims('q', 'a', {}))\n",
     [("scripts/probe.py:4", True)]),
    ("from src.eval.sufficiency import stage_x\n"
     "from src.db.capture import context\n"
     "async def main():\n"
     "    await context.with_case('c', stage_x.tag_claims('q', 'a', {}))\n",
     [("scripts/probe.py:4", True)]),
    ("from src.eval.sufficiency.stage_x import tag_claims\n"
     "from src.db.capture.context import with_case\n"
     "async def main():\n"
     "    with case_context('c'):\n"
     "        await tag_claims('q', 'a', {})\n",
     [("scripts/probe.py:5", False)]),
    ("from src.eval.sufficiency.stage_x import tag_claims, helper\n"
     "from src.db.capture.context import with_case\n"
     "async def main():\n"
     "    await with_case('c', helper(tag_claims('q', 'a', {})))\n",
     [("scripts/probe.py:4", False)]),
])
def test_the_matcher_resolves_names_and_wants_a_direct_argument(probe, expected):
    """
    An alias, a module attribute and an aliased ``with_case`` resolve; a block
    around the call, or a wrap one call removed, does not count as wrapped.
    """
    sources = _sources({"src/eval/sufficiency/stage_x.py": _STAGE, "scripts/probe.py": probe})

    entries = _entry_points(sources)

    assert entries == {"src.eval.sufficiency.stage_x.tag_claims"}
    assert list(_sites(sources, entries)) == expected


def test_the_matcher_finds_a_stage_function_used_by_reference():
    probe = (
        "from src.eval.sufficiency.stage_x import tag_claims\n"
        "async def main():\n"
        "    fn = tag_claims\n"
        "    await fn('q', 'a', {})\n"
    )
    sources = _sources({"src/eval/sufficiency/stage_x.py": _STAGE, "scripts/probe.py": probe})

    assert _references(sources, _entry_points(sources)) == ["scripts/probe.py:3"]


# ---- the rule, on the tree -------------------------------------------------


def test_the_derivation_finds_at_least_the_five_stages_and_no_caller_of_them():
    """
    Held to literals so a derivation that broke and found nothing cannot pass
    the clauses below vacuously. A superset, so a sixth stage needs no edit
    here; and the two aggregators, which call stages and not ``stage_call``,
    are absent — the derivation is non-transitive.
    """
    entries = _entry_points(_sources(_in_scope()))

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
    sources = _sources(_in_scope())
    sites = list(_sites(sources, _entry_points(sources)))

    assert [site for site, wrapped in sites if not wrapped] == []
    # 15 when written (#21's count): 10 probes, judge.py's three,
    # stage_a_twocall.py's two. A floor, so the check cannot pass on none.
    assert len(sites) >= 15


def test_every_stage_call_is_in_a_function_the_derivation_can_name():
    assert _unnameable_stage_calls(_sources(_in_scope())) == []


def test_no_stage_function_in_scope_is_used_by_reference():
    sources = _sources(_in_scope())

    assert _references(sources, _entry_points(sources)) == []


def test_only_the_judge_adapter_calls_the_wrappers_in_scope():
    """Clause 3 — the premise under which phase 1 is exhaustive."""
    assert _wrapper_callers(_sources(_in_scope())) == []
