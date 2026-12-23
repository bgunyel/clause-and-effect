"""
Tests for the console handler installed by the command-line entry points.

The claim under test is *where a record goes*, which is the whole reason the
parameter exists: `score_retrieval` prints its report to stdout by hand and logs
only diagnostics, so a logger on stdout would drop progress lines into whatever
a redirect of the report captures. Every other caller — each entry point,
through the call-log seam, and `migrations/env.py` — keeps the stdout default,
and those that log their report must.

No expected value here is obtained by calling `setup_logging` — the streams are
named directly and the handler count and level are literals.

The call log's `quiet_httpx` (#466) is tested here too, at its own boundary: the `httpx`
logger's level inside and after the block, from NOTSET, INFO and ERROR and
through a raise, and which records reach a captured stream. That the sweep's
three call sites use it is tested where they are, in `test_call_log_run.py`
and `test_db_sweep.py`.
"""
import io
import logging
import sys

import pytest

from src.call_log.quiet import quiet_httpx
from src.logging_setup import setup_logging


@pytest.fixture(autouse=True)
def _restore_root_logger():
    """
    `setup_logging` clears and repopulates the root logger, which pytest also
    uses. Put back exactly what was there, so one test cannot silence another's
    captured output.
    """
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers.clear()
    root.handlers.extend(handlers)
    root.setLevel(level)


def test_the_default_stream_is_stdout():
    """
    The callers that log their report emit it *through* the logger, and that
    report was on stdout when it was `print`. Defaulting anywhere else would
    silently change what a redirect of those scripts captures.
    """
    setup_logging()

    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert root.handlers[0].stream is sys.stdout


def test_the_default_is_read_at_call_time_not_bound_at_import(monkeypatch):
    """
    `sys.stdout` as a default *argument* would be bound once, at import, and
    every test above would still pass — so the distinction needs its own check.
    It matters because a caller that has already replaced `sys.stdout` (a
    harness capturing output, a script redirecting its own report) would
    otherwise get the interpreter's original stream and write past the
    redirection it just installed.
    """
    replacement = io.StringIO()
    monkeypatch.setattr(sys, "stdout", replacement)

    setup_logging()

    assert logging.getLogger().handlers[0].stream is replacement


def test_a_named_stream_is_the_one_written_to():
    """
    Not merely stored on the handler — a record has to come out of the stream
    that was asked for. `score_retrieval` depends on this: its diagnostics go to
    stderr so that stdout carries the report alone.
    """
    stream = io.StringIO()

    setup_logging(stream=stream)
    logging.getLogger("scripts.score_retrieval").info("retrieved 25/433")

    assert "retrieved 25/433" in stream.getvalue()
    assert logging.getLogger().handlers[0].stream is stream


def test_a_second_call_does_not_add_a_second_handler():
    """
    Idempotence, restated for the parameter: a second call with a *different*
    stream is still a no-op. Two handlers would double every line, which is the
    failure the marker on the handler was added to prevent.
    """
    first, second = io.StringIO(), io.StringIO()

    setup_logging(stream=first)
    setup_logging(stream=second)

    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert root.handlers[0].stream is first


def test_the_level_asked_for_is_the_level_set():
    """
    `migrations/env.py` relies on the root level reaching INFO. Pinned as a
    literal so a changed default is a failure here rather than a quiet loss of
    every INFO record in an alembic run.
    """
    setup_logging(level=logging.WARNING, stream=io.StringIO())

    assert logging.getLogger().level == 30


# --------------------------------------------------------------------------
# quiet_httpx (#466): `httpx` at WARNING or above for the block, and back after it
# --------------------------------------------------------------------------


@pytest.fixture
def httpx_logger():
    """The `httpx` logger, its level put back whatever a test left it at."""
    logger = logging.getLogger("httpx")
    level = logger.level
    yield logger
    logger.setLevel(level)


@pytest.fixture
def captured():
    """The real handler, on a stream the test reads, at the level entry points run at."""
    stream = io.StringIO()
    logging.getLogger().handlers.clear()
    setup_logging(stream=stream)
    return stream


@pytest.mark.parametrize("before", [0, 20])
def test_the_httpx_level_is_warning_inside_and_the_earlier_one_after(httpx_logger, before):
    """
    NOTSET (0) is the level `httpx` has when nobody configured it, and the one
    the exit sweep meets; INFO (20) is a level somebody set. Either comes back.
    """
    httpx_logger.setLevel(before)

    with quiet_httpx():
        assert httpx_logger.level == 30

    assert httpx_logger.level == before


def test_the_earlier_level_comes_back_when_the_block_raises(httpx_logger):
    httpx_logger.setLevel(0)

    with pytest.raises(RuntimeError, match="the sweep raised"):
        with quiet_httpx():
            raise RuntimeError("the sweep raised")

    assert httpx_logger.level == 0


def test_a_level_above_warning_is_not_lowered(httpx_logger):
    """Raising is the whole job: an `httpx` someone set to ERROR stays at ERROR."""
    httpx_logger.setLevel(40)

    with quiet_httpx():
        assert httpx_logger.level == 40

    assert httpx_logger.level == 40


def test_inside_a_request_line_is_dropped_and_a_warning_is_not(httpx_logger, captured):
    httpx_logger.setLevel(0)

    with quiet_httpx():
        httpx_logger.info('HTTP Request: GET https://openrouter.ai/x "HTTP/1.1 404 Not Found"')
        httpx_logger.warning("an httpx warning still comes through")

    assert "HTTP Request:" not in captured.getvalue()
    assert "an httpx warning still comes through" in captured.getvalue()


def test_outside_a_request_line_is_emitted_as_before(httpx_logger, captured):
    """The scope: only what runs inside is quieted; the line after is not."""
    httpx_logger.setLevel(0)

    with quiet_httpx():
        pass
    httpx_logger.info('HTTP Request: GET https://example.test/ "HTTP/1.1 200 OK"')

    assert 'HTTP Request: GET https://example.test/ "HTTP/1.1 200 OK"' in captured.getvalue()
