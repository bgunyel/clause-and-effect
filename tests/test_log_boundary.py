"""
The call log knows nothing of the repository around it (#587, #588).

It is to move to ``ai-common``, where other projects use it. An import of
anything that stays here, also one deferred into a function, would come to light
only at the move, or later still on the path that reaches it. So the files are
read rather than imported. What the log needs of the application is registered
with it (:mod:`src.call_log.settings`).

The other direction is the intended one and is not held.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
#: What moves, and all it may import under ``src``.
LOG = "src/call_log"
ITSELF = "src.call_log"


def log_files() -> list[Path]:
    files = sorted((ROOT / LOG).rglob("*.py"))
    # A renamed folder would leave nothing to read, and nothing to find.
    assert {"settings.py", "run.py", "call.py", "engine.py", "call_log.py", "socket_patch.py", "sweep.py"} <= {
        path.name for path in files
    }
    return files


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
        if name.startswith("src.") and name != ITSELF and not name.startswith(f"{ITSELF}.")
    }


def test_the_call_log_imports_nothing_of_the_repository_but_itself():
    files = log_files()

    found = {
        str(path.relative_to(ROOT)): crossed
        for path in files
        if (crossed := crossings(
            path.read_text(encoding="utf-8"), ".".join(path.relative_to(ROOT).parent.parts)
        ))
    }

    assert found == {}


def test_the_call_log_finds_nothing_by_where_its_files_lie():
    """
    ``__file__`` counted up to the repository's root names the environment's
    folder in an installed package, and raises nothing (#588): the run row
    would have recorded no usable commit.
    """
    assert [
        str(path.relative_to(ROOT))
        for path in log_files()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Name) and node.id == "__file__"
    ] == []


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
        ("def f():\n    from src.config import get_settings", {"src.config", "src.config.get_settings"}),
        ("from src import logging_setup", {"src.logging_setup"}),
        ("import src.call_log_run", {"src.call_log_run"}),
        ("from src.call_log import engine", set()),
        ("import src.call_log.engine", set()),
        ("from srcs.evaluation import x", set()),
        ("from . import statements", set()),
        ('"""See src.eval."""', set()),
    ],
)
def test_what_counts_as_a_crossing(source, crossed):
    assert crossings(source, "src.call_log.repos") == crossed
