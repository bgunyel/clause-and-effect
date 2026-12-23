"""
The call log imports nothing of what reads it (#587).

The log is to move to ``ai-common``, where other projects use it, and the
analysis of its rows stays here. An import from the one to the other, also one
deferred into a function, would come to light only at the move, or later still
on the path that reaches it. So the files are read rather than imported.

The other direction is the intended one and is not held.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
#: What moves.
LOG = ["src/db", "src/call_log_run.py", "src/llm/call.py"]
#: What stays, and must not be reached from it.
STAYS = ("src.log_analysis", "src.eval")


def log_files(root: Path) -> list[Path]:
    found = []
    for entry in LOG:
        path = root / entry
        found += sorted(path.rglob("*.py")) if path.is_dir() else [path]
    return found


def modules_named(source: str, package: str) -> set[str]:
    """
    Every module ``source`` imports, wherever in the file, by its full name:
    ``from src import eval`` is ``src.eval``, a relative import is resolved
    against ``package``, and a string that is a module's name counts, since
    ``importlib.import_module`` takes one.
    """
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parents = package.split(".")
                parents = parents[: len(parents) - node.level + 1]
                base = ".".join([*parents, *([base] if base else [])])
            names |= {base} | {f"{base}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.startswith("src."):
                names.add(node.value)
    return names


def crossings(source: str, package: str) -> set[str]:
    return {
        name
        for name in modules_named(source, package)
        if any(name == kept or name.startswith(f"{kept}.") for kept in STAYS)
    }


def test_the_call_log_imports_neither_the_analysis_nor_the_eval():
    files = log_files(ROOT)
    # A renamed folder would leave nothing to read, and nothing to find.
    assert {"engine.py", "call_log.py", "socket_patch.py", "sweep.py", "call_log_run.py", "call.py"} <= {
        path.name for path in files
    }

    found = {
        str(path.relative_to(ROOT)): crossed
        for path in files
        if (crossed := crossings(
            path.read_text(encoding="utf-8"), ".".join(path.relative_to(ROOT).parent.parts)
        ))
    }

    assert found == {}


@pytest.mark.parametrize(
    ("source", "crossed"),
    [
        ("import src.eval.pinned", {"src.eval.pinned"}),
        ("from src.eval.pinned import git_is_ancestor", {"src.eval.pinned", "src.eval.pinned.git_is_ancestor"}),
        ("from src import log_analysis", {"src.log_analysis"}),
        ("from ...log_analysis import reads", {"src.log_analysis", "src.log_analysis.reads"}),
        ("def f():\n    from src.log_analysis import reads", {"src.log_analysis", "src.log_analysis.reads"}),
        ("if TYPE_CHECKING:\n    import src.eval", {"src.eval"}),
        ("importlib.import_module('src.eval.pinned')", {"src.eval.pinned"}),
        ("from src.db import engine", set()),
        ("from src.evaluation import x", set()),
        ("from . import statements", set()),
        ('"""See src.eval."""', set()),
    ],
)
def test_what_counts_as_a_crossing(source, crossed):
    assert crossings(source, "src.db.repos") == crossed
