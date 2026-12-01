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
adopts the seam, which costs a third of a second where it is unnecessary and
nothing else: no ``DB_URL``, no patch, one INFO line. An exemption list is a
maintained artifact whose wrong entries are silent, which is the defect this
test exists to catch, rebuilt inside it. To exempt a file, delete its
``__main__``; that is an honest edit that says what it means.

**The first exemption request will be for ``src/main_dev.py``** — "a living file
that may change abruptly". It is the wrong file to exempt: it is the only caller
of ``ComplianceAgent.ask()``, so the only thing that exercises the sync product
path at all, and a file that changes abruptly is the one least likely to keep a
seam through an edit unless something checks.

**What this cannot prove**: that the seam wraps the part of ``main()`` that
calls models, only that the file enters it. The runtime net is
``build_structured_llm``'s warning (``src/llm/structured.py``), which a direct
``get_llm`` caller never reaches — so for ``main_dev.py`` and the product path,
this test is the only net there is. This one is
worth having beside it because a probe run spends money, and commit time is
before the spend.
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


def _seams_entered(tree: ast.Module) -> set[tuple[str, str]]:
    """``(statement, called)`` for every ``with`` item that calls a function."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            kind = "async with" if isinstance(node, ast.AsyncWith) else "with"
            for item in node.items:
                name = _called_name(item.context_expr)
                if name is not None:
                    found.add((kind, name))
    return found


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


@pytest.mark.parametrize("path", ENTRY_POINTS)
def test_every_entry_point_enters_the_seam_of_its_shape(path):
    tree = _tree(path)
    expected = ("async with", "call_log_run") if _runs_a_loop(tree) else ("with", "call_log_run_sync")

    assert expected in _seams_entered(tree), (
        f"{path} is an entry point and does not `{expected[0]} {expected[1]}()`. "
        "Every entry point enters the call-log seam; see this test's docstring."
    )
