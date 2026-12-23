"""
What every entry point imports: the log's seam with this repository's logging
setup before it, and this repository's settings registered (#588).

The log's seam is replaced by a recorder. ``tests/test_call_log_run.py`` owns
what it does.
"""
import ast
import asyncio
import subprocess
import sys
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from src import call_log_run as entry
from src import config, logging_setup
from src.clause_and_effect.chunking import chunk_store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def events(monkeypatch):
    seen: list = []

    @asynccontextmanager
    async def seam_async(*, capture_attempts):
        seen.append(("enter", capture_attempts))
        try:
            yield "the verdict"
        finally:
            seen.append("exit")

    @contextmanager
    def seam_sync(*, capture_attempts):
        seen.append(("enter", capture_attempts))
        try:
            yield "the verdict"
        finally:
            seen.append("exit")

    monkeypatch.setattr(logging_setup, "setup_logging", lambda: seen.append("setup_logging"))
    monkeypatch.setattr(entry.run, "call_log_run", seam_async)
    monkeypatch.setattr(entry.run, "call_log_run_sync", seam_sync)
    return seen


def enter(flavour, body, **options):
    if flavour == "sync":
        with entry.call_log_run_sync(**options) as verdict:
            return body(verdict)

    async def main():
        async with entry.call_log_run(**options) as verdict:
            return body(verdict)

    return asyncio.run(main())


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize(("options", "captures"), [({}, True), ({"capture_attempts": False}, False)])
def test_logging_is_configured_before_the_seam_is_entered(events, flavour, options, captures):
    """Its first line, a broken set-up's warning included, needs somewhere to go."""
    verdict = enter(flavour, lambda verdict: events.append("body") or verdict, **options)

    assert verdict == "the verdict"
    assert events == ["setup_logging", ("enter", captures), "body", "exit"]


@pytest.mark.parametrize("flavour", ["async", "sync"])
def test_what_the_body_raises_passes_through_the_seam_to_the_caller(events, flavour):
    raised = SystemExit(3)

    def body(_):
        raise raised

    with pytest.raises(SystemExit) as caught:
        enter(flavour, body)

    assert caught.value is raised
    assert events[-1] == "exit"


def test_the_registered_settings_are_this_repositorys(monkeypatch):
    """Literals, and the root as this file sees it: the log stamps and records these."""
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(
        DB_URL=SecretStr("postgresql://h/d"), OPENROUTER_API_KEY=SecretStr("sk-or-x")
    ))
    asked = []
    monkeypatch.setattr(
        chunk_store, "git_state", lambda root: asked.append(root) or ("c6cf492", ["a.py"])
    )

    assert entry.SETTINGS.project == "clause-and-effect"
    assert entry.SETTINGS.db_url() == "postgresql://h/d"
    assert entry.SETTINGS.openrouter_api_key() == "sk-or-x"
    assert entry.SETTINGS.code_version() == ("c6cf492", ["a.py"])
    assert asked == [ROOT]


@pytest.mark.parametrize("first", [
    "import src.call_log_run",
    # The three that ask the log outside a seam: the analysis, the warning of a
    # model built outside one, and the migrations (below).
    "import src.log_analysis.queries",
    "from src.llm.structured import _warn_outside_the_seam as ask; ask()",
])
def test_the_settings_are_registered_before_the_log_is_asked(first):
    """In a process of its own: this one's registration may be another test's."""
    project = subprocess.run(
        [sys.executable, "-c", (
            f"{first}\n"
            "from src.call_log.settings import registered\n"
            "print(registered().project)"
        )],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert project == "clause-and-effect"


def imported(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {f"{node.module}.{alias.name}" for alias in node.names}
    return names


def test_the_migrations_register_the_settings_they_take_their_url_from():
    """Read, not run: ``env.py`` runs only inside the ``alembic`` command."""
    assert "src.call_log_run" in imported(ROOT / "migrations" / "env.py")


def test_nothing_enters_the_logs_own_seam_around_this_one():
    """
    An entry point that did would run with no logging configured, so with no
    exit report, and with nothing registered. The adoption test reads the
    seam's name and not where it was imported from.
    """
    inner = {"src.call_log.run", "src.call_log.run.call_log_run", "src.call_log.run.call_log_run_sync"}
    files = [*(ROOT / "src").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")]
    found = {
        str(path.relative_to(ROOT))
        for path in files
        if not path.is_relative_to(ROOT / "src" / "call_log") and imported(path) & inner
    }
    assert found == {"src/call_log_run.py"}
