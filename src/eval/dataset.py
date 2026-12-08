"""
Typed loaders for the evaluation datasets.

Two sources feed the eval framework:

    - The **golden set** — LLM-generated Tier-1 test cases in
      `data/tier-1/article_NN_test_cases.json`. Each case carries a gold
      `answer`, an `answer_type`, an exact `supporting_quote`, and a list of
      `key_phrases`. This is our ground truth (once validated — see `golden_qa`).

    - The **article source** — the regulation text the golden set is drawn
      from, in `data/regulations/gdpr_articles.json`. Needed to verify that a
      `supporting_quote` really is a substring of its source article (§7.3).

Everything downstream (scorers, harness, reports) consumes the typed objects
defined here rather than raw dicts, so the on-disk shape is decoupled from the
rest of the framework.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

# Repo root, resolved from this file: src/eval/dataset.py -> src -> <root>.
_REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = _REPO_ROOT / "data"
TIER1_DIR = DATA_DIR / "tier-1"
GDPR_ARTICLES_FILE = DATA_DIR / "regulations" / "gdpr_articles.json"

# The four answer-type tags every Tier-1 case is expected to carry. All
# generation metrics are sliced by these (plan §3.2).
ANSWER_TYPES = ("timeline", "definition", "conditional", "scope")


@dataclass(frozen=True)
class TestCase:
    """A single Tier-1 golden test case, plus the gold article it belongs to."""

    # Not a pytest test class despite the name (no annotation -> not a dataclass field).
    __test__ = False

    case_id: str  # stable, e.g. "gdpr_art5_case2"
    article_number: str  # gold article, as a string ("5")
    article_title: str
    question: str
    answer: str  # gold reference answer
    answer_type: str  # timeline | definition | conditional | scope
    supporting_quote: str  # gold evidence span; exact substring of the article
    key_phrases: List[str]


@dataclass(frozen=True)
class Article:
    """A source regulation article — the ground truth a test case is drawn from."""

    number: str
    title: str
    content: str

    @property
    def full_text(self) -> str:
        """Title + content, matching how the indexer builds the chunk text."""
        return f"{self.title}\n\n{self.content}"


def load_tier1(tier1_dir: Path | str = TIER1_DIR) -> List[TestCase]:
    """
    Load every Tier-1 test case into a flat list of :class:`TestCase`.

    Args:
        tier1_dir: Directory holding the ``article_NN_test_cases.json`` files.

    Returns:
        All test cases across all articles, ordered by file name, which is
        article-number order only while every name carries its own file's
        ``article_number``, zero-padded alike, then by their position within
        the file. ``case_id`` is stable across runs.

    Raises:
        ValueError: when two files build one ``case_id``, naming the id and
            both files, the earlier in name order first (#470). The id is
            built from the ``article_number`` *inside* the file, through
            ``str()``, so the int ``5`` and the string ``"5"`` collide
            whatever the files are called. Returned as two cases, they split
            the callers: one keying on ``case_id`` (the judge's case lookup)
            keeps only the later file's case, one counting the list
            (``scripts/score_retrieval.py``) counts both, and one doing
            both (``golden_qa``'s clean count, the list's length less a set
            of flagged ids) comes out high. None of them says so. This is
            the working-copy counterpart of
            :func:`src.eval.pinned.load_pinned_cases`'s refusal (#444), and
            matches it only where each file alone would pass both loaders,
            which needs, among other things, an int or string
            ``article_number`` and cases whose question, answer and quote
            are text. Any other number, null, a bool, a float or a list
            among them, is accepted here and refused there, so ``null``
            twice is this collision here and "not a case file" there;
            validating the number is #523's.

            ``ValueError`` is not this refusal alone. A file that is not
            JSON (``json.JSONDecodeError``) or not UTF-8
            (``UnicodeDecodeError``) raises a subclass of it, and other
            malformed input can raise it too, so only the message tells
            this one apart.
        FileNotFoundError: when ``tier1_dir`` holds no case file.

    Nothing else is checked. A file that cannot be read, or whose JSON is
    not shaped like a case file, raises whatever opening, decoding or
    indexing it raises, unwrapped: an ``OSError``, a ``KeyError`` for a
    missing ``article_number``, ``question`` or ``answer``, or a
    ``TypeError`` where a value is indexed or iterated and cannot be, among
    others. A value of the wrong type that is only stored, a question that
    is not text for one, loads.
    """
    tier1_dir = Path(tier1_dir)
    files = sorted(tier1_dir.glob("article_*_test_cases.json"))
    if not files:
        raise FileNotFoundError(f"No Tier-1 test-case files found in {tier1_dir}")

    cases: List[TestCase] = []
    built_by: Dict[str, str] = {}
    for path in files:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)

        article_number = str(payload["article_number"])
        article_title = payload.get("article_title", "")

        for i, raw in enumerate(payload.get("test_cases", []), start=1):
            case_id = f"gdpr_art{article_number}_case{i}"
            if case_id in built_by:
                raise ValueError(
                    f"{case_id} in {tier1_dir} is built by both {built_by[case_id]} "
                    f"and {path.name}: their article_numbers build one id"
                )
            built_by[case_id] = path.name
            cases.append(
                TestCase(
                    case_id=case_id,
                    article_number=article_number,
                    article_title=article_title,
                    question=raw["question"],
                    answer=raw["answer"],
                    answer_type=raw.get("answer_type", ""),
                    supporting_quote=raw.get("supporting_quote", ""),
                    key_phrases=list(raw.get("key_phrases", [])),
                )
            )

    return cases


def load_gdpr_articles(
    articles_file: Path | str = GDPR_ARTICLES_FILE,
) -> Dict[str, Article]:
    """
    Load the GDPR source articles, keyed by article number (as a string).

    Args:
        articles_file: Path to ``gdpr_articles.json``.

    Returns:
        Mapping of ``article_number -> Article``.
    """
    articles_file = Path(articles_file)
    with open(articles_file, "r", encoding="utf-8") as f:
        raw_articles = json.load(f)

    return {
        str(a["number"]): Article(
            number=str(a["number"]),
            title=a.get("title", ""),
            content=a.get("content", ""),
        )
        for a in raw_articles
    }