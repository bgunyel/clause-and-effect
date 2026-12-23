"""
The one way the git fixtures run ``git``: cut off from the caller's git setup.

A fixture builds a throwaway repository and expects to get what it wrote.
``git`` takes instructions from the environment and from config files that
belong to whoever runs pytest, so without this the fixture can hold something
else, or be another repository altogether (#484).

**Measured** on 2026-12-23 at ``f3ed2b1`` (git 2.43.0), before this helper, on
the three modules that build repositories: ``test_db_pin_read`` (390 tests),
``test_eval_pinned`` (39) and ``test_chunk_store`` (58).

* A global ``commit.gpgsign = true`` with a ``gpg.program`` that fails: 31
  failed and 15 errors. The same two options in ``GIT_CONFIG_PARAMETERS``, which
  is how ``git -c`` hands them to a hook: the same.
* A global ``core.excludesFile`` ignoring ``*.json``: the pin-read module
  stopped at collection and 31 tests of ``test_eval_pinned`` failed.
* ``GIT_DIR``, which a git hook can set, naming a bystander repository: all 390
  pin-read tests **passed** while staging the deletion of the bystander's file,
  and the other two modules committed into it and rewrote its ``user.email``.
* ``GIT_INDEX_FILE`` alone: all three modules passed, and left the bystander's
  index naming objects it does not have.

So ``git`` is handed no ``GIT_*`` variable of the caller's, then two of our
own: ``GIT_CONFIG_GLOBAL=/dev/null`` and ``GIT_CONFIG_NOSYSTEM=1``. **Clearing
the global and system config is what turns ``commit.gpgsign`` off.** Nothing
here names that option.

**Rejected: removing only ``GIT_DIR``, ``GIT_INDEX_FILE`` and
``GIT_WORK_TREE``.** It leaves ``GIT_CONFIG_PARAMETERS``, which outranks every
config file, and the list of other variables that redirect git
(``GIT_OBJECT_DIRECTORY``, ``GIT_TEMPLATE_DIR``, …) is git's to extend.
``test_call_log_run_adoption`` clears by the same prefix.

**Still the caller's to pass**, because this changes how ``git`` is run and not
what a fixture builds:

* ``add -f``. The default excludes file, ``~/.config/git/ignore``, is read with
  no config at all: ``add -A`` under one ignoring ``*.json`` staged nothing
  with the global config cleared.
* ``init --object-format=sha1``, so the 40-hex hashes a fixture expects do not
  rest on git's default staying what it is.

**A plain module and not a** ``conftest.py``: the fixtures call it by name,
one of them while its module is being imported, which a conftest fixture cannot
serve, and #444 chose not to add a shared conftest.

`tests/test_git_helper.py` tests it.
"""
import os
import subprocess
from pathlib import Path


def git(cwd: Path, *args: str) -> str:
    """Run ``git args`` in ``cwd`` and return its stdout, stripped."""
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("GIT_")
    }
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    return subprocess.run(
        ["git", *args], cwd=cwd, env=environment, check=True, capture_output=True, text=True
    ).stdout.strip()
