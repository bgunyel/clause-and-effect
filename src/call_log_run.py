"""
Where this repository meets its call log: it registers the log's settings, and
wraps the log's seam in the logging setup that is an application's to do.

Every entry point enters ``call_log_run`` or ``call_log_run_sync``
(``tests/test_call_log_run_adoption.py``) and imports it from here, not from the
log (``tests/test_call_log_run_entry.py``).
What the seam does is :mod:`src.call_log.run`'s subject.

**The settings are registered when this module is imported** (#588), not when a
seam is entered, because the log is also asked outside one: ``build_structured_llm``
warns of a model built with the log enabled and no seam open, the migrations take
their URL from the log, and the analysis reads its rows. Each of the three
imports this module for that. Registering reads nothing: the values are asked for
when the log needs them, and ``get_settings`` is ``lru_cache``'d.

**Logging is configured on entry**, before the log's own first step, because
logging is the exit report's only channel and an unconfigured root logger drops
INFO. That configures the *process*: root at INFO on stdout, so on an entry point
that configured no logging of its own — 19 of the 26 before the seam (#433) —
every library's INFO records reach stdout too, ``httpx``'s line per request among
them, beside whatever the entry point prints. The log did this itself until #588.
A library must not, and whether this repository's entry points should is still
open (#450, open question 1).

**Import cost: stdlib only**, as the seam's: the configuration and ``git_state``
are imported inside the functions that need them.
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import AsyncIterator, Iterator

from src import logging_setup
from src.call_log import run
from src.call_log.settings import CallLogSettings, register

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _db_url() -> str:
    from src.config import get_settings

    return get_settings().DB_URL.get_secret_value()


def _openrouter_api_key() -> str:
    from src.config import get_settings

    return get_settings().OPENROUTER_API_KEY.get_secret_value()


def _code_version() -> tuple[str, list[str]]:
    """``chunk_store`` costs 0.181s, which a process that logs nothing should not pay."""
    from src.clause_and_effect.chunking.chunk_store import git_state

    return git_state(_REPO_ROOT)


SETTINGS = CallLogSettings(
    project="clause-and-effect",
    db_url=_db_url,
    openrouter_api_key=_openrouter_api_key,
    code_version=_code_version,
)
register(SETTINGS)


@asynccontextmanager
async def call_log_run(*, capture_attempts: bool = True) -> AsyncIterator[bool]:
    """:func:`src.call_log.run.call_log_run`, with logging configured first."""
    logging_setup.setup_logging()
    async with run.call_log_run(capture_attempts=capture_attempts) as connected:
        yield connected


@contextmanager
def call_log_run_sync(*, capture_attempts: bool = True) -> Iterator[bool]:
    """:func:`src.call_log.run.call_log_run_sync`, with logging configured first."""
    logging_setup.setup_logging()
    with run.call_log_run_sync(capture_attempts=capture_attempts) as connected:
        yield connected
