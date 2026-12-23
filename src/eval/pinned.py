"""
What acquisition reads out of git **by hash**: the pinned case text, and commit
ancestry.

**Case text.** The case-text amendment of the provider-acceptance
pre-registration (2026-11-25, #412) fixes acquisition's case text to
``data/tier-1`` at one git tree, *"by hash, never from the working copy"*, and
requires that ``llm_call.case_id`` *"is resolved only against that tree"*.
:func:`src.eval.dataset.load_tier1` reads the working copy by default, and the
golden set goes on being corrected there, so it is the wrong source by
construction. :func:`load_pinned_cases` reads the tree's blobs with ``git
cat-file`` and has no path to the working copy at all. Which tree is the
pre-registration's to name; this module takes it as a parameter and names none.

**Ancestry.** R-i counts, for a re-test, only rows whose ``llm_run.commit_sha``
descends from the commit that records the cause, and the lapsed-pass amendment
reads a cause against the rows it may reach the same way. That is a question
about the commit graph, which no column holds, so it is asked of git.
:func:`git_is_ancestor` is the default the pin read is given.

Stdlib only, so importing this costs nothing the judge path would notice.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import InitVar, dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_CASE_FILE = re.compile(r"article_.*_test_cases\.json")
# Passed by :func:`load_pinned_cases` alone; see :class:`PinnedCases`.
_LOADER = object()

# How long one git call may run before it is read as hung (#482). It tells a
# hung git from a slow one, so it is set far above the slowest healthy call and
# is not a latency target: 10 s is 61 times the worst call measured.
#
# That worst was 163.3 ms, for `git -c core.commitGraph=false merge-base
# --is-ancestor <tip> <root>` across this repository's whole history (1,253
# commits, tip 005f369), cold. The same walk had a cold median of 107 to 114 ms,
# and warm a median of 22 ms and a max of 35.3 ms. With the commit-graph, which
# covered 689 of the commits, it took at most 18.6 ms cold and 2.3 ms warm, and
# the loader's `cat-file` and `ls-tree` calls at most 52.1 ms cold and 3.8 ms
# warm.
#
# Cold is git's object store and binary evicted from the page cache before each
# call. Warm is after one unmeasured call of the same command: without it the
# first call reads the packs from disk and is the max, which is how 113.1 ms was
# first recorded here as warm. Two rounds of 40 calls per command, both argument
# orders of the walk, git 2.43.0, i7-10750H (6 CPUs online), ext4 on NVMe,
# 6,249 loose objects and 5.8 MiB of packs, load average 3.4 to 4.0, on
# 2026-12-18. A max moves between runs: an earlier one that day had 128.5 ms
# for the worst call. Not measured: a network or spinning disk, a machine under
# heavy load, and evicted directory entries.
GIT_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class PinnedCase:
    """One case's text as the pinned tree holds it."""

    case_id: str
    question: str
    answer: str
    supporting_quote: str


@dataclass(frozen=True)
class PinnedCases:
    """
    Every case at one tree, keyed by case id in the golden-set loader's order.

    ``tree`` is the full hash the cases were read from, so a read that takes
    this can say which tree it resolved against.

    **Built only by** :func:`load_pinned_cases` (#444). A git tree hash is
    already a digest of its blobs, and the loader reads text from that tree's
    blobs and nowhere else, so ``tree`` attests ``cases`` exactly when nothing
    but the loader can pair the two. Everything else that pairs them raises
    ``TypeError``: the direct constructor, and every ``dataclasses.replace``
    or ``copy.replace``, which build through ``__init__`` too, with a changed
    ``tree`` or ``cases`` or with no change at all, so neither is a way to
    copy one. ``copy.copy`` does not call ``__init__`` and is not refused, but
    its copy holds the same tree and the same text, so it pairs nothing new.
    The guard is the ``_loader`` init-only argument, which must be the
    module-private ``_LOADER``. An init-only variable is not a field, so
    ``replace`` does not copy it, and its default of ``None`` is refused here.
    A field holding the sentinel was the rejected design: ``replace`` would
    copy it along and hand back an accepted object holding another tree or
    other text.

    **Nor can it be subclassed**: defining a subclass raises ``TypeError``
    (#483 round 2, G2). A subclass that overrode ``__post_init__`` would build
    from any tree and any text and still be an instance of this class. It is
    the test double a later suite would reach for, and the pin-read suite
    needed one in this change. Refusing it here keeps the whole guard in the
    class, so :func:`src.log_analysis.pin_read.require_pinned_cases` stays an
    ``isinstance`` check, and every read that takes ``cases`` goes through
    it. An exact-type check at the read was the other way to close it, and it
    was rejected because the subclass would still build and be passed around,
    and the guard would then live in two places.

    The standard is a mistake, not an adversary, and three deliberate routes
    get past it and are not meant to be stopped: passing ``_LOADER`` by hand,
    ``object.__setattr__`` on a loaded set, and ``object.__new__``, which
    returns an instance holding no tree and no text at all.
    """

    tree: str
    cases: Mapping[str, PinnedCase]
    _loader: InitVar[object] = None

    def __init_subclass__(cls, **kwargs: object) -> None:
        raise TypeError(
            "PinnedCases cannot be subclassed: a subclass could build from any "
            "tree and any text and still pass as one read by load_pinned_cases"
        )

    def __post_init__(self, _loader: object) -> None:
        if _loader is not _LOADER:
            raise TypeError(
                "PinnedCases is built only by load_pinned_cases, so that its tree "
                "attests its text; read the tree instead of building one"
            )


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """
    One git call, killed after ``GIT_TIMEOUT_SECONDS``: every call here is this one.

    A git that runs past the bound raises ``ValueError``, as one that does not
    know the object does in both callers, so a caller handles no new type and
    the message is what tells the two apart (#482).

    Two hangs are outside the bound, because ``subprocess.run`` waits for both
    with none of its own. Before the timeout starts, it waits for the child to
    enter ``repo`` and execute git, so either of them on a stalled mount is
    waited for and nothing is killed. After the kill, it waits for the process
    to end, so a git the kernel holds in an uninterruptible disk wait is waited
    for until the kernel lets it go.
    """
    command = ["git", *args]
    try:
        return subprocess.run(
            command, cwd=repo, capture_output=True, check=False, timeout=GIT_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(
            f"git timed out after {GIT_TIMEOUT_SECONDS} s, so it cannot tell: {' '.join(command)}"
        ) from exc


def load_pinned_cases(tree: str, *, repo: Path = _REPO_ROOT) -> PinnedCases:
    """
    The cases in the ``article_*_test_cases.json`` files of ``tree``.

    ``tree`` must be a **full** 40-hex hash naming a tree object. An
    abbreviation is refused because it can come to name another object as the
    store grows, and a commit is refused because the pre-registration pins the
    directory's tree, not a commit's.

    Case ids are ``gdpr_art<article_number>_case<position>``, files in name
    order, exactly as :func:`src.eval.dataset.load_tier1` builds them, so an id
    the log carries means the same case here.

    Two files that build one id are refused with ``ValueError`` naming the id
    and both files (#444). The id is built from the ``article_number`` inside
    the file, so the int ``5`` and the string ``"5"`` collide whatever the
    files are called. A dict keyed by id would keep the later file's case and
    drop the earlier one without a word, and the case-list check would still
    pass over the reduced set while the difficulty read counted the tokens of
    the wrong quote. Where each file alone would pass both loaders, which
    needs, among other things, an int or string article number and cases
    whose question, answer and quote are text, ``load_tier1`` refuses the
    same repeat with the same message, except that ``in <directory>`` stands
    where this has ``at tree <tree>`` (#470). It does not check the number,
    so any other one, null, a bool, a float or a list among them, that this
    refuses as not a case file loads there, or collides there as a repeat
    (#523).

    This is the only constructor of :class:`PinnedCases`; it says why.
    """
    if not isinstance(tree, str) or not _FULL_SHA.fullmatch(tree):
        raise ValueError(f"a pinned tree is named by its full 40 hex hash: {tree!r}")
    kind = _git(repo, "cat-file", "-t", tree)
    if kind.returncode != 0 or kind.stdout.strip() != b"tree":
        raise ValueError(f"{tree} is not a tree in {repo}")
    listing = _git(repo, "ls-tree", "-z", tree)
    if listing.returncode != 0:
        raise ValueError(f"cannot list tree {tree}: {listing.stderr.decode(errors='replace')}")
    blobs: list[tuple[str, str]] = []
    for entry in listing.stdout.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.decode().split("\t", 1)
        _mode, kind_, sha = meta.split(" ")
        if kind_ == "blob" and _CASE_FILE.fullmatch(name):
            blobs.append((name, sha))
    cases: dict[str, PinnedCase] = {}
    built_by: dict[str, str] = {}
    for file_name, sha in sorted(blobs):
        blob = _git(repo, "cat-file", "blob", sha)
        if blob.returncode != 0:
            raise ValueError(f"cannot read blob {sha} of tree {tree}")
        payload = json.loads(blob.stdout.decode("utf-8"))
        # Strict where `load_tier1` is lenient. It defaults a missing quote to
        # "" and missing cases to [], and here "" would be measured as a quote
        # of 0 tokens: a missing value read as zero. A file the tree holds
        # that lacks either is refused instead, and so is one whose value is
        # there but null or not text (#441 round 2, W7): a null quote reaches
        # the tokenizer as surely as a missing one, and a null article number
        # would build the id `gdpr_artNone_case1`.
        try:
            number = payload["article_number"]
            if isinstance(number, bool) or not isinstance(number, (str, int)):
                raise TypeError(f"article_number is {number!r}")
            raws = payload["test_cases"]
            for i, raw in enumerate(raws, start=1):
                case_id = f"gdpr_art{number}_case{i}"
                fields = {key: raw[key] for key in ("question", "answer", "supporting_quote")}
                for key, value in fields.items():
                    if not isinstance(value, str):
                        raise TypeError(f"{key} of case {i} is {value!r}")
                if case_id in cases:
                    raise ValueError(
                        f"{case_id} at tree {tree} is built by both {built_by[case_id]} "
                        f"and {file_name}: their article_numbers build one id"
                    )
                built_by[case_id] = file_name
                cases[case_id] = PinnedCase(case_id=case_id, **fields)
        except KeyError as exc:
            raise ValueError(f"{file_name} at tree {tree} is not a case file: missing {exc}") from exc
        except TypeError as exc:
            raise ValueError(f"{file_name} at tree {tree} is not a case file: {exc}") from exc
    return PinnedCases(tree=tree, cases=MappingProxyType(cases), _loader=_LOADER)


def git_is_ancestor(ancestor: str, descendant: str, *, repo: Path = _REPO_ROOT) -> bool:
    """
    Whether ``ancestor`` is ``descendant`` or one of its ancestors.

    ``git merge-base --is-ancestor`` exits 0 for yes and 1 for no. Anything
    else, an unknown object above all, raises ``ValueError``, and so does a git
    that hangs (:func:`_git`): *does not descend* and *cannot tell* are
    different answers, and reading the second as the first would silently drop
    a re-test's rows or keep a lapsed pass.
    """
    result = _git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    raise ValueError(
        f"git cannot read the ancestry of {ancestor!r} and {descendant!r}: "
        f"{result.stderr.decode(errors='replace').strip()}"
    )
