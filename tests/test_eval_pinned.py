"""
Case text read from a git tree by hash, and commit ancestry (#430).

The case-text amendment (2026-11-25, #412) requires that acquisition read every
case's text from ``data/tier-1`` at one pinned tree, **by hash, never from the
working copy**, and that ``llm_call.case_id`` resolve only against that tree.
These tests build their own repositories in ``tmp_path``, so a working copy that
disagrees with the tree can be made on purpose, and one test reads the real
pinned tree out of this repository's object store.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

from src.eval import pinned

PREREGISTRATION = (
    Path(__file__).resolve().parent.parent
    / "docs/eval-reports/2026-09-05-provider-acceptance-pre-registration.md"
).read_text(encoding="utf-8")
REPO = Path(__file__).resolve().parent.parent


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def article(number: int | str, quotes: list[str]) -> str:
    return json.dumps(
        {
            "article_number": number,
            "article_title": f"Article {number}",
            "test_cases": [
                {"question": f"q{i}", "answer": f"a{i}", "supporting_quote": quote}
                for i, quote in enumerate(quotes, start=1)
            ],
        }
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "config", "user.name", "test")
    return tmp_path


def commit_tier1(repo: Path, files: dict[str, str]) -> tuple[str, str]:
    """Commit ``files`` under ``data/tier-1`` and return (commit, tree of the dir)."""
    directory = repo / "data/tier-1"
    directory.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (directory / name).write_text(body, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "tier-1")
    return git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD:data/tier-1")


def test_cases_are_read_from_the_tree_and_not_from_the_working_copy(repo):
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["as committed"])})
    (repo / "data/tier-1/article_05_test_cases.json").write_text(
        article(5, ["edited since", "and a case added"]), encoding="utf-8"
    )

    cases = pinned.load_pinned_cases(tree, repo=repo)

    assert cases.tree == tree
    assert list(cases.cases) == ["gdpr_art5_case1"]
    assert cases.cases["gdpr_art5_case1"].supporting_quote == "as committed"
    assert cases.cases["gdpr_art5_case1"].question == "q1"
    assert cases.cases["gdpr_art5_case1"].answer == "a1"


def test_case_ids_follow_the_golden_set_loaders_scheme_in_file_order(repo):
    """``gdpr_art<number>_case<position>``, files in name order, as ``load_tier1``."""
    _, tree = commit_tier1(
        repo,
        {
            "article_10_test_cases.json": article(10, ["x"]),
            "article_02_test_cases.json": article(2, ["y", "z"]),
            "README.md": "not a case file",
        },
    )

    cases = pinned.load_pinned_cases(tree, repo=repo)

    assert list(cases.cases) == ["gdpr_art2_case1", "gdpr_art2_case2", "gdpr_art10_case1"]


def test_an_abbreviated_hash_is_refused(repo):
    """An abbreviation can come to name another object as the store grows."""
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["q"])})

    with pytest.raises(ValueError, match="40 hex"):
        pinned.load_pinned_cases(tree[:12], repo=repo)


def test_a_hash_that_names_a_commit_and_not_a_tree_is_refused(repo):
    commit, _ = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["q"])})

    with pytest.raises(ValueError, match="not a tree"):
        pinned.load_pinned_cases(commit, repo=repo)


def test_the_registered_tree_holds_the_registered_population():
    """
    The real pinned tree, out of this repository's object store: 433 cases,
    the case-list amendment's population, and its first listed case among them.
    """
    phrase = "git tree **`6348d8f7b452816f88beab7c5a9e18660e3977f7`**"
    assert phrase in PREREGISTRATION
    assert "population: 433 (src.eval.dataset.load_tier1, over data/tier-1 at git tree" in PREREGISTRATION
    assert "  1 gdpr_art10_case4" in PREREGISTRATION

    cases = pinned.load_pinned_cases("6348d8f7b452816f88beab7c5a9e18660e3977f7", repo=REPO)

    assert len(cases.cases) == 433
    assert "gdpr_art10_case4" in cases.cases


def test_ancestry_is_read_from_git(repo):
    first, _ = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["one"])})
    second, _ = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["two"])})

    assert pinned.git_is_ancestor(first, second, repo=repo) is True
    assert pinned.git_is_ancestor(second, first, repo=repo) is False
    assert pinned.git_is_ancestor(first, first, repo=repo) is True


def test_an_unknown_commit_raises_rather_than_reading_as_not_an_ancestor(repo):
    """Not descending and not knowing are different answers."""
    first, _ = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["one"])})

    with pytest.raises(ValueError, match="ancestry"):
        pinned.git_is_ancestor("0" * 40, first, repo=repo)


def test_a_case_with_no_supporting_quote_is_refused_rather_than_read_as_empty(repo):
    """An empty quote would be measured as 0 tokens: a missing value read as zero."""
    body = json.dumps({"article_number": 5, "test_cases": [{"question": "q", "answer": "a"}]})
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": body})

    with pytest.raises(ValueError, match="supporting_quote"):
        pinned.load_pinned_cases(tree, repo=repo)


def test_a_case_file_with_no_cases_key_is_refused(repo):
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": json.dumps({"article_number": 5})})

    with pytest.raises(ValueError, match="test_cases"):
        pinned.load_pinned_cases(tree, repo=repo)


@pytest.mark.parametrize("field", ["question", "answer", "supporting_quote"])
@pytest.mark.parametrize("value", [None, 5, ["a quote"]], ids=["null", "a number", "a list"])
def test_a_case_field_that_is_there_but_not_text_is_refused(repo, field, value):
    """
    A null quote reaches the tokenizer as surely as a missing one, so present
    is not enough: each of the three fields must be text (#441 round 2, W7).
    """
    case = {"question": "q", "answer": "a", "supporting_quote": "a quote", field: value}
    body = json.dumps({"article_number": "5", "test_cases": [case]})
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": body})

    with pytest.raises(ValueError, match=f"{field} of case 1 is"):
        pinned.load_pinned_cases(tree, repo=repo)


@pytest.mark.parametrize("number", [None, True, 5.0], ids=["null", "a bool", "a float"])
def test_an_article_number_that_would_misname_its_cases_is_refused(repo, number):
    """``str(None)`` would build ``gdpr_artNone_case1``, and 5.0 ``gdpr_art5.0_case1``."""
    body = json.dumps({"article_number": number, "test_cases": [{"question": "q", "answer": "a", "supporting_quote": "x"}]})
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": body})

    with pytest.raises(ValueError, match="article_number is"):
        pinned.load_pinned_cases(tree, repo=repo)


def test_an_article_number_as_the_golden_set_writes_it_names_the_same_case(repo):
    """The control for the refusals above: the tree's own `"5"` and an int 5 both give `gdpr_art5_case1`."""
    as_text = json.dumps({"article_number": "5", "test_cases": [{"question": "q", "answer": "a", "supporting_quote": "x"}]})
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": as_text})

    assert list(pinned.load_pinned_cases(tree, repo=repo).cases) == ["gdpr_art5_case1"]


# --------------------------------------------------------------------------
# A repeated case id, and the loader as the sole constructor (#444)
# --------------------------------------------------------------------------

# The refusals' whole messages, as literals: a fragment would let the rest
# change unread, and the rest says what to do instead (#483 round 2, N5).
ONLY_BY_THE_LOADER = (
    "PinnedCases is built only by load_pinned_cases, so that its tree "
    "attests its text; read the tree instead of building one"
)
NO_SUBCLASS = (
    "PinnedCases cannot be subclassed: a subclass could build from any "
    "tree and any text and still pass as one read by load_pinned_cases"
)


def whole(message: str) -> str:
    """A ``pytest.raises`` pattern that matches ``message`` and nothing longer."""
    return f"^{re.escape(message)}$"


@pytest.mark.parametrize(
    "first, second",
    [
        ("article_05_test_cases.json", "article_5_test_cases.json"),
        # Names that share nothing: the id comes from the number inside, not the file.
        ("article_alpha_test_cases.json", "article_omega_test_cases.json"),
    ],
)
def test_two_files_that_build_one_case_id_are_refused_naming_the_id_and_both_files(repo, first, second):
    """
    An int 5 and a string "5" build the same id. Before #444 the second file
    sorted overwrote the first, and the difficulty read counted the wrong quote.
    """
    _, tree = commit_tier1(repo, {first: article(5, ["FIRST quote"]), second: article("5", ["SECOND"])})

    with pytest.raises(ValueError) as refused:
        pinned.load_pinned_cases(tree, repo=repo)

    # Whole, so the files cannot swap: the earlier in name order is named
    # first (#483 round 2, N5).
    assert str(refused.value) == (
        f"gdpr_art5_case1 at tree {tree} is built by both {first} "
        f"and {second}: their article_numbers build one id"
    )


@pytest.mark.parametrize(
    "loader",
    [
        pytest.param({}, id="omitted"),
        # Not None and not the sentinel: a guard that refused only None, or
        # only a falsy value, accepts this (#483 round 1, G1).
        pytest.param({"_loader": object()}, id="another-object"),
    ],
)
def test_the_loader_is_the_only_constructor(loader):
    """``tree`` attests ``cases`` only if nothing else can pair the two."""
    case = pinned.PinnedCase("gdpr_art5_case1", "q", "a", "working-copy text")

    with pytest.raises(TypeError, match=whole(ONLY_BY_THE_LOADER)):
        pinned.PinnedCases(tree="f" * 40, cases={"gdpr_art5_case1": case}, **loader)


def test_a_subclass_cannot_be_defined():
    """
    A subclass that skipped the guard would build from any tree and any text
    and still pass ``require_pinned_cases``'s ``isinstance`` (#483 round 2, G2).
    """
    with pytest.raises(TypeError, match=whole(NO_SUBCLASS)):
        class TestDouble(pinned.PinnedCases):
            def __post_init__(self, _loader: object) -> None:
                pass


@pytest.mark.parametrize("replace", [dataclasses.replace, copy.replace], ids=["dataclasses", "copy"])
@pytest.mark.parametrize("change", ["tree", "cases", "nothing"])
def test_replace_cannot_repoint_a_loaded_set_at_another_tree_or_other_text(repo, replace, change):
    """
    ``replace`` builds through ``__init__``, so a guard that only copied a
    field along would hand back an accepted object with a different tree or
    different text. It raises with no change too, as the class says: the
    init-only sentinel is not copied whether or not a field moves.
    """
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["as committed"])})
    loaded = pinned.load_pinned_cases(tree, repo=repo)
    changes = {
        "tree": {"tree": "f" * 40},
        "cases": {"cases": {"gdpr_art5_case1": pinned.PinnedCase("gdpr_art5_case1", "q1", "a1", "edited")}},
        "nothing": {},
    }[change]

    with pytest.raises(TypeError, match=whole(ONLY_BY_THE_LOADER)):
        replace(loaded, **changes)


def test_a_shallow_copy_is_not_refused_and_pairs_nothing_new(repo):
    """
    The class says ``copy.copy`` gets past the guard and why that is harmless:
    it skips ``__init__``, and what it returns holds the same tree and text.
    """
    _, tree = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["as committed"])})
    loaded = pinned.load_pinned_cases(tree, repo=repo)

    copied = copy.copy(loaded)

    assert copied.tree == tree
    assert copied.cases is loaded.cases
    assert copied.cases["gdpr_art5_case1"].supporting_quote == "as committed"


def test_a_loaded_set_is_accepted_by_the_reads(repo):
    """The control for the refusals above: what the loader returns still passes."""
    from src.log_analysis.pin_read import require_pinned_cases

    _, tree = commit_tier1(repo, {"article_05_test_cases.json": article(5, ["as committed"])})
    loaded = pinned.load_pinned_cases(tree, repo=repo)

    assert require_pinned_cases(loaded) is loaded


# --------------------------------------------------------------------------
# A git that hangs (#482)
# --------------------------------------------------------------------------


def put_fake_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    """
    Put a ``git`` that runs ``script`` first on ``PATH``.

    A script hangs with ``exec sleep``, so the sleep is the process the timeout
    kills. Run as the shell's child it would outlive the test as an orphan.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    fake.write_text(f"#!/bin/sh\n{script}", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def test_a_hung_git_raises_cannot_tell_at_the_bound_and_says_it_timed_out(tmp_path, monkeypatch):
    """Before #482 this waited for git with no bound, and the read never finished."""
    put_fake_git(tmp_path, monkeypatch, "exec sleep 30\n")
    monkeypatch.setattr(pinned, "GIT_TIMEOUT_SECONDS", 0.2)

    started = time.monotonic()
    with pytest.raises(ValueError) as refused:
        pinned.git_is_ancestor("a" * 40, "b" * 40, repo=tmp_path)
    elapsed = time.monotonic() - started

    assert str(refused.value) == (
        "git timed out after 0.2 s, so it cannot tell: git merge-base --is-ancestor "
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    )
    # Far above the 0.2 s bound, so a loaded machine passes, and under both the
    # 30 s sleep and the module's own 10 s, so a call that kept that bound and
    # not the lowered one fails here.
    assert elapsed < 5


@pytest.mark.parametrize(
    ("hangs_on", "command"),
    [
        ("cat-file -t", "git cat-file -t cccccccccccccccccccccccccccccccccccccccc"),
        ("ls-tree -z", "git ls-tree -z cccccccccccccccccccccccccccccccccccccccc"),
        ("cat-file blob", "git cat-file blob dddddddddddddddddddddddddddddddddddddddd"),
    ],
)
def test_each_git_call_of_a_case_text_load_is_bounded(tmp_path, monkeypatch, hangs_on, command):
    """
    The fake answers the calls before ``hangs_on`` as git would, and hangs there.

    So a loader call that stopped going through the bounded ``_git`` fails its
    own row. The bound is 1 s and not 0.2 s because the answered calls must
    finish inside it too, on a loaded machine as well.
    """
    put_fake_git(
        tmp_path,
        monkeypatch,
        'case "$1 $2" in\n'
        f'  "{hangs_on}") exec sleep 30 ;;\n'
        '  "cat-file -t") echo tree ;;\n'
        f"""  "ls-tree -z") printf '100644 blob {"d" * 40}\\tarticle_05_test_cases.json\\0' ;;\n"""
        "  *) exit 2 ;;\n"
        "esac\n",
    )
    monkeypatch.setattr(pinned, "GIT_TIMEOUT_SECONDS", 1.0)

    with pytest.raises(ValueError) as refused:
        pinned.load_pinned_cases("c" * 40, repo=tmp_path)

    assert str(refused.value) == f"git timed out after 1.0 s, so it cannot tell: {command}"
