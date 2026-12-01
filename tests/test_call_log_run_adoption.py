"""
Every entry point enters the call-log seam (#12, #433). The static net.

**Enumerated, never listed.** The entry points are the tracked ``.py`` files
under ``src/`` and ``scripts/`` with an ``if __name__ == "__main__"`` block,
found by ``git ls-files`` and read with ``ast``. Not a filesystem walk: a walk of
this repository also finds the untracked full copies under ``.claude/worktrees/``,
which are stale by construction and would turn this red on files nobody edited.
Not by directory: ``src/eval/sufficiency/judge.py``, ``src/eval/golden_qa.py``
and ``src/main_dev.py`` sit in neither ``scripts/`` nor ``src/scripts/``, and a
hand-derived list once missed exactly those three. The scope is ``src/`` and
``scripts/`` because that is where code that can reach a model lives;
``.github/scripts/check_hooks_ci.py`` is CI tooling for the hook suite, outside
it, and imports nothing from ``src/``.

**Which seam is derived too**: a file that calls ``asyncio.run`` runs a loop and
must ``async with call_log_run()``; any other must ``with call_log_run_sync()``.
The split is process shape, not whether the file calls a model, which is what
makes it checkable without judgement.

**There is no exemption list, and there will not be one.** Every entry point
adopts the seam, which costs a third of a second where it is unnecessary: no
``DB_URL``, no patch, one INFO line of the seam's own — and the logging it
configures, which on an entry point that prints its report lets library
INFO records onto stdout beside it (``src/logging_setup.py``). An exemption list is a
maintained artifact whose wrong entries are silent, which is the defect this
test exists to catch, rebuilt inside it. To exempt a file, delete its
``__main__``; that is an honest edit that says what it means.

**The first exemption request will be for ``src/main_dev.py``** — "a living file
that may change abruptly". It is the wrong file to exempt: it is the only caller
of ``ComplianceAgent.ask()``, so the only thing that exercises the sync product
path at all, and a file that changes abruptly is the one least likely to keep a
seam through an edit unless something checks.

**Entered means reached and wrapping.** A ``with`` item that names the seam is
not enough: a seam in a function nothing calls, or a ``with`` whose body does
nothing beside a bare ``main()``, both mention it and neither enters it — and
both passed this test once (#450 review round 1, G2). So the seam counts only
where it is **reached** from the ``__main__`` block, through calls to the
file's own module-level functions — ``asyncio.run(_run())`` is a call to
``_run`` like any other — and only when its body **calls one of those
functions**. That takes in all three shapes the entry points use today: the
seam in the ``__main__`` block (``with call_log_run_sync(): code = main()``),
in a coroutine ``asyncio.run`` is handed (``_run``), and in a coroutine handed
to ``asyncio.run`` by a ``main()`` the block calls
(``gdpr_test_data_generation.py``). It refuses one correct shape, a seam in a
function defined *inside* the ``__main__`` block, because reachability follows
module-level functions only; no entry point is written that way, and the fix
is to move the function out. ``SHAPES`` pins each, the trade included.

**What this cannot prove**: that the function the seam's body calls is the one
that reaches models, that nothing calls it again after the block, or that a
call reached through an import does anything at all — reachability stops at
the file's edge. The runtime net is ``build_structured_llm``'s warning
(``src/llm/structured.py``), which a direct ``get_llm`` caller never reaches —
so for an entry point that builds its models only that way, this test is the
only net there is (the product path builds through ``build_structured_llm``
since #434, and ``main_dev.py`` is warned on that path). This one is worth
having beside it because a probe run spends money, and commit time is before
the spend.

**A probe that wraps ``send`` says which side of the seam's patch it wants.**
The seam's patch is installed before ``main()``, so it sits inside any wrapper
a probe puts on ``httpx``'s ``send``: right for a fault injector, wrong for a
probe that measures the wire (``src/call_log_run.py`` has the measurement). So
a file that assigns ``httpx.AsyncClient.send`` or ``httpx.Client.send`` must
pass ``capture_attempts=`` to its seam explicitly — the default is not a
decision anybody made — and which files say ``False`` is pinned as a literal,
because that set is the decision.
"""
import ast
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def tracked_entry_points() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "--", "src/*.py", "scripts/*.py"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()
    return sorted(path for path in listed if _has_main_guard(_tree(path)))


def _tree(path: str) -> ast.Module:
    return ast.parse((REPO_ROOT / path).read_text(), filename=path)


def _has_main_guard(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            names = [node.test.left, *node.test.comparators]
            if any(isinstance(n, ast.Name) and n.id == "__name__" for n in names) and any(
                isinstance(n, ast.Constant) and n.value == "__main__" for n in names
            ):
                return True
    return False


def _called_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _runs_a_loop(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "asyncio"
        for node in ast.walk(tree)
    )


SEAMS = {"call_log_run", "call_log_run_sync"}


def _main_block(tree: ast.Module) -> ast.If:
    return next(
        node for node in tree.body
        if isinstance(node, ast.If) and _has_main_guard(ast.Module(body=[node], type_ignores=[]))
    )


def _module_functions(tree: ast.Module) -> dict[str, ast.AST]:
    return {
        node.name: node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _executed(root: ast.AST):
    """
    The nodes that run when ``root`` does: ``ast.walk`` without descending into
    a nested definition, whose body runs only if something calls it. A
    function's own body is walked, since reaching it is what calling it means.
    """
    stack = list(root.body) if isinstance(root, (ast.FunctionDef, ast.AsyncFunctionDef)) else [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(
            child for child in ast.iter_child_nodes(node) if not isinstance(child, _DEFINITIONS)
        )


def _calls_into(nodes: list[ast.AST], functions: dict[str, ast.AST]) -> set[str]:
    """The file's own module-level functions called wherever ``nodes`` run."""
    return {
        node.func.id
        for root in nodes for node in _executed(root)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in functions
    }


def _seams_entered(tree: ast.Module) -> list[tuple[str, str, ast.AST]]:
    """
    ``(statement, called, call)`` for every ``with`` item naming a seam that is
    reached from the ``__main__`` block and whose body calls into the file.
    """
    functions = _module_functions(tree)
    reached: list[ast.AST] = [_main_block(tree)]
    seen: set[str] = set()
    frontier = _calls_into(reached, functions)
    while frontier - seen:
        name = (frontier - seen).pop()
        seen.add(name)
        reached.append(functions[name])
        frontier |= _calls_into([functions[name]], functions)

    found = []
    for root in reached:
        for node in _executed(root):
            if not isinstance(node, (ast.With, ast.AsyncWith)):
                continue
            if not _calls_into(node.body, functions):
                continue
            kind = "async with" if isinstance(node, ast.AsyncWith) else "with"
            for item in node.items:
                name = _called_name(item.context_expr)
                if name in SEAMS:
                    found.append((kind, name, item.context_expr))
    return found


def _patches_send(tree: ast.Module) -> bool:
    """Whether the file assigns ``httpx.AsyncClient.send`` or ``httpx.Client.send``."""
    return any(
        isinstance(target, ast.Attribute)
        and target.attr == "send"
        and isinstance(target.value, ast.Attribute)
        and target.value.attr in ("AsyncClient", "Client")
        and isinstance(target.value.value, ast.Name)
        and target.value.value.id == "httpx"
        for node in ast.walk(tree) if isinstance(node, ast.Assign)
        for target in node.targets
    )


def _capture_attempts(call: ast.Call) -> object:
    """The literal ``capture_attempts=`` a seam call passes, or ``MISSING``."""
    for keyword in call.keywords:
        if keyword.arg == "capture_attempts" and isinstance(keyword.value, ast.Constant):
            return keyword.value.value
    return MISSING


MISSING = object()


ENTRY_POINTS = tracked_entry_points()


def test_the_enumeration_finds_the_entry_points_a_list_once_missed():
    """
    A floor, not a count: the three files outside the scripts directories that
    the first hand-made list left out, and one of each kind beside them. A
    count would be a list in disguise and go red on every new probe.
    """
    assert {
        "src/eval/sufficiency/judge.py",
        "src/eval/golden_qa.py",
        "src/main_dev.py",
        "scripts/probe_a2_panel.py",
        "src/scripts/generate_chunks.py",
    } <= set(ENTRY_POINTS)
    assert "scripts/probe_spend.py" not in ENTRY_POINTS


def test_the_standalone_enrichment_sweep_is_enumerated():
    """
    #436: the standalone sweep enters the seam itself, so the per-file test
    below holds it to the sync seam. Named here because the enumeration reads
    tracked files only: an uncommitted command would be missing from it
    silently, and this would be the line that says so.
    """
    assert "src/scripts/enrichment_sweep.py" in ENTRY_POINTS


@pytest.mark.parametrize("path", ENTRY_POINTS)
def test_every_entry_point_enters_the_seam_of_its_shape(path):
    tree = _tree(path)
    expected = ("async with", "call_log_run") if _runs_a_loop(tree) else ("with", "call_log_run_sync")

    assert expected in {(kind, name) for kind, name, _ in _seams_entered(tree)}, (
        f"{path} is an entry point and does not `{expected[0]} {expected[1]}()` "
        "on the path its `__main__` block runs, around a call into the file. "
        "Every entry point enters the call-log seam; see this test's docstring."
    )


SHAPES = {
    "the seam in the block": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        code = main()\n",
        True,
    ),
    "the seam in the coroutine asyncio.run is handed": (
        "async def main():\n    pass\n"
        "async def _run():\n    async with call_log_run():\n        await main()\n"
        "if __name__ == '__main__':\n    asyncio.run(_run())\n",
        True,
    ),
    "the seam one call further, through main()": (
        "async def work():\n    pass\n"
        "async def _run():\n    async with call_log_run():\n        await work()\n"
        "def main():\n    asyncio.run(_run())\n"
        "if __name__ == '__main__':\n    main()\n",
        True,
    ),
    "a seam around nothing, the work after it": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        pass\n    code = main()\n",
        False,
    ),
    "a seam in a module-level function nothing calls": (
        "def main():\n    pass\n"
        "def _never_called():\n    with call_log_run_sync():\n        main()\n"
        "if __name__ == '__main__':\n    main()\n",
        False,
    ),
    "a seam in a function defined in the block and never called": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n    main()\n"
        "    def _never_called():\n        with call_log_run_sync():\n            main()\n",
        False,
    ),
    # The trade: reachability follows the file's module-level functions only,
    # so a seam in a function defined inside the block is refused even when the
    # block calls it. No entry point is written that way; move the function out.
    "TRADE: a seam in a function defined in the block, called": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    def _go():\n        with call_log_run_sync():\n            main()\n"
        "    _go()\n",
        False,
    ),
}


@pytest.mark.parametrize("shape", SHAPES)
def test_the_seam_counts_only_where_it_is_reached_and_wraps(shape):
    source, counts = SHAPES[shape]
    entered = bool(_seams_entered(ast.parse(source)))
    assert entered is counts


SEND_PATCHERS = sorted(path for path in ENTRY_POINTS if _patches_send(_tree(path)))


def test_the_send_patchers_are_found():
    """A floor, so the next test cannot pass by finding nothing."""
    assert {
        "scripts/probe_header_ab.py",
        "scripts/probe_retry_visibility.py",
        "scripts/probe_three_shape_pool.py",
        "scripts/probe_wire_params.py",
    } <= set(SEND_PATCHERS)


@pytest.mark.parametrize("path", SEND_PATCHERS)
def test_a_probe_that_wraps_send_says_which_side_of_the_patch_it_wants(path):
    choices = {_capture_attempts(call) for _, _, call in _seams_entered(_tree(path))}

    assert MISSING not in choices and choices <= {True, False}, (
        f"{path} wraps httpx's `send` and enters the seam without a literal "
        "`capture_attempts=`. Say True or False; see this test's docstring."
    )


def test_the_entry_points_that_measure_the_wire_leave_the_patch_off():
    """The decision itself, as a literal: these two time or read the wire."""
    assert {
        path for path in SEND_PATCHERS
        if False in {_capture_attempts(call) for _, _, call in _seams_entered(_tree(path))}
    } == {
        "scripts/probe_header_ab.py",
        "scripts/probe_three_shape_pool.py",
    }
