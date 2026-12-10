"""
Every tracked Python file compiles with ``SyntaxWarning`` as an error.

**Why a test and not a review item.** On #454 a review-round-1 fix put a shell
regex, ``"^\\s*(from|import) ai_common"``, into a module docstring that was not
a raw string, and review round 2 found it. Python 3.12 compiles that with ``SyntaxWarning: invalid escape
sequence '\\s'``, a later Python makes it a ``SyntaxError``, and the suite stayed
green: the warning count went from 1 to 7 and nothing reads that count. The
class is any backslash in a non-raw literal, and a docstring that quotes a
command is where one lands — so the whole tree is checked, not the file it was
found in. The whole tree was clean when this was written;
``test_there_are_python_files_to_check`` holds the floor, so no count is
written here to go stale.

Compiled, never imported: the check costs no import time and runs no module
code. Files are found by ``git ls-files``, so a virtualenv or a scratch file
in the tree is not swept up. The listing is decoded as text, which a tracked
name that is not UTF-8 would fail; ``tests/test_call_log_run_adoption.py``
reads git's output as bytes since #494, and #496 is this module's.
"""
import subprocess
import warnings
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _tracked_python_files():
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.py"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    )
    # NUL-separated, so a tracked path with a space in it is one path.
    return [path for path in listed.stdout.split("\0") if path]


def test_there_are_python_files_to_check():
    """A `git ls-files` that found nothing would make the check below vacuous."""
    assert len(_tracked_python_files()) > 100


def test_every_tracked_python_file_compiles_without_a_syntax_warning():
    failures = []
    for path in _tracked_python_files():
        source = (REPO_ROOT / path).read_text(encoding="utf-8")
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            try:
                compile(source, path, "exec")
            except SyntaxError as exc:
                failures.append(f"{path}:{exc.lineno}: {exc.msg}")

    assert failures == []
