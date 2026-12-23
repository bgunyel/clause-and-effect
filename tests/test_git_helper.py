"""
`tests/_git.py`, the one way the git fixtures run ``git`` (#484).

A helper for tests has tests of its own because of what a failure does: an
inherited ``GIT_DIR`` or ``GIT_INDEX_FILE`` makes a fixture write into a
repository that is not its own, and the suites that did so passed while it
happened. `tests/_git.py` records the measurement.
"""
import os
from pathlib import Path

import pytest

from tests._git import git


def fixture_directory(tmp_path: Path) -> Path:
    """A directory holding one JSON file, as a case fixture does before ``init``."""
    repo = tmp_path / "fixture"
    repo.mkdir()
    (repo / "case.json").write_text("{}", encoding="utf-8")
    return repo


@pytest.mark.parametrize(
    ("variable", "target"),
    [
        ("GIT_DIR", "elsewhere/.git"),
        ("GIT_INDEX_FILE", "elsewhere/index"),
        ("GIT_WORK_TREE", "elsewhere"),
    ],
)
def test_an_inherited_repository_variable_does_not_move_the_fixture(
    tmp_path, monkeypatch, variable, target
):
    """A git hook hands these to whatever it runs, pytest included."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    repo = fixture_directory(tmp_path)
    monkeypatch.setenv(variable, str(tmp_path / target))

    git(repo, "init", "-q", "--object-format=sha1")
    git(repo, "add", "-f", "-A")

    assert git(repo, "ls-files") == "case.json"
    assert (repo / ".git/index").is_file()
    assert list(elsewhere.iterdir()) == []


#: A caller's config under which no commit can be made.
NO_COMMIT_CONFIG = "[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = /bin/false\n"


@pytest.mark.parametrize("route", ["home", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_PARAMETERS"])
def test_the_callers_git_config_does_not_reach_the_fixture(tmp_path, monkeypatch, route):
    """
    ``GIT_CONFIG_PARAMETERS`` is how ``git -c`` hands its options to a hook. It
    outranks every config file, so clearing the files does not clear it.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    if route == "home":
        (home / ".gitconfig").write_text(NO_COMMIT_CONFIG, encoding="utf-8")
    elif route == "GIT_CONFIG_GLOBAL":
        (tmp_path / "config").write_text(NO_COMMIT_CONFIG, encoding="utf-8")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "config"))
    else:
        monkeypatch.setenv(
            "GIT_CONFIG_PARAMETERS", "'commit.gpgsign'='true' 'gpg.program'='/bin/false'"
        )
    repo = fixture_directory(tmp_path)

    git(repo, "init", "-q", "--object-format=sha1")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "test")
    git(repo, "add", "-f", "-A")
    git(repo, "commit", "-q", "-m", "initial")

    assert git(repo, "log", "--format=%s") == "initial"


def test_git_is_handed_no_git_variable_but_the_two_that_clear_config(tmp_path, monkeypatch):
    """
    Read from inside a fake ``git``. It is the one view of
    ``GIT_CONFIG_NOSYSTEM``: showing it at work would take a system config, and
    a test cannot write one.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    fake.write_text('#!/bin/sh\nenv | grep "^GIT_" | sort\n', encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    for name in (
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_WORK_TREE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
    ):
        monkeypatch.setenv(name, "/from/the/caller")

    assert git(tmp_path).splitlines() == [
        "GIT_CONFIG_GLOBAL=/dev/null",
        "GIT_CONFIG_NOSYSTEM=1",
    ]
