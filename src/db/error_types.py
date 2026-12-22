"""
``error_type``: the name a raised exception is stored under, and what a stored
name says about the failure.

Both tables carry the column, ``llm_attempt`` from the socket and ``llm_call``
from the recorder, and :func:`qualified_name` writes both. Until #383 the
recorder wrote ``type(error).__name__`` instead, so the one timeout was
``httpx.ReadTimeout`` on its attempt and ``ReadTimeout`` on its call.

**This imports the standard library and nothing else**, so either writer and
any reader can have it for free. It sits beside ``capture/`` rather than inside
it because the write half and the read half are two sides of one string format.
"""
from __future__ import annotations

from enum import Enum


def qualified_name(exc: BaseException) -> str:
    """
    ``module.QualName`` of the exception's class, verbatim, never classified.

    httpx sets its public exceptions' ``__module__`` to ``httpx``, so a read
    timeout is ``httpx.ReadTimeout``; asyncio does not, so a cancellation is
    ``asyncio.exceptions.CancelledError``; a builtin is ``builtins.TimeoutError``.
    No shortening is applied to any of them: a mapping applied at write time
    cannot be revised (#385).
    """
    cls = type(exc)
    return f"{cls.__module__}.{cls.__qualname__}"


class FailureKind(Enum):
    """
    What a stored ``error_type`` names, as far as the name alone can say.

    **A cancellation is reported as one, and never as a timeout.** An outer
    ``asyncio.wait_for`` reaches the code inside it as ``CancelledError``, and so
    does a cancellation with no deadline behind it; the name is the same. Which
    of them should count as a timeout is not decided here or anywhere (#383). A
    reader that needs to decide has ``llm_call.outer_deadline_declared`` and
    ``outer_deadline_seconds`` on the same row (#385, #435).
    """

    TIMEOUT = "timeout"
    CANCELLATION = "cancellation"
    OTHER = "other"


# The names a timeout is stored under, each a literal and none matched by
# pattern. Measured 2026-12-22 on Python 3.13.15, in two ways.
#
# The classes were listed from the installed packages: httpx 0.29.0, httpx2
# 2.18.1, openai 3.66.0, anthropic 2.19.0, groq 1.7.0. Of all of these only
# `builtins.TimeoutError` is a `TimeoutError`, which is why asking
# `isinstance(exc, TimeoutError)` found none of them (#383).
#
# Then every client `ai_common.get_llm` can build was pointed at a local socket
# that accepts and never answers, sync and async, and what the runnable raised
# was read off:
#
#     ChatOpenRouter 0.3.0, ChatOllama 1.2.0  httpx.ReadTimeout
#     ChatGoogleGenerativeAI 4.6.0            httpx2.ReadTimeout
#     ChatGroq 1.2.1                          groq.APITimeoutError
#     ChatOpenAI 1.8.8                        langchain_openai...OpenAITimeoutError
#     ChatAnthropic 1.9.0                     langchain_anthropic...AnthropicTimeoutError
#
# So for the last two the SDK's own class is not the name a row holds, and a
# set of SDK names alone would have read them as OTHER. The two integrations'
# `StreamChunkTimeoutError` is left out: only a streamed call raises it, and no
# caller streams. `tests/test_db_error_types.py` holds the set to the installed
# packages in both directions.
_TIMEOUTS = frozenset({
    "builtins.TimeoutError",
    "httpx.TimeoutException",
    "httpx.ConnectTimeout",
    "httpx.ReadTimeout",
    "httpx.WriteTimeout",
    "httpx.PoolTimeout",
    "httpx2.TimeoutException",
    "httpx2.ConnectTimeout",
    "httpx2.ReadTimeout",
    "httpx2.WriteTimeout",
    "httpx2.PoolTimeout",
    "openai.APITimeoutError",
    "anthropic.APITimeoutError",
    "groq.APITimeoutError",
    "langchain_openai.chat_models.base.OpenAITimeoutError",
    "langchain_anthropic.chat_models.AnthropicTimeoutError",
})
_CANCELLATIONS = frozenset({"asyncio.exceptions.CancelledError"})


def _class_names(names: frozenset[str]) -> frozenset[str]:
    return frozenset(name.rpartition(".")[2] for name in names)


_BARE_TIMEOUTS = _class_names(_TIMEOUTS)
_BARE_CANCELLATIONS = _class_names(_CANCELLATIONS)


def failure_kind(error_type: str | None) -> FailureKind | None:
    """
    Which kind of failure a stored ``error_type`` names, from either table.

    ``None`` for null, because null is not a failure of some other kind: it is
    what an ``OK`` call holds, and an attempt that got a response.

    **A name without a dot is a row from before #383**, when ``llm_call`` was
    written with ``__name__`` alone, and it is read by class name. That loses
    which library raised it and not what it was: every class in the set that
    shares a name is the same kind of failure. A full name always has a dot and
    is looked up whole, so a timeout class of a library not listed is
    ``OTHER`` until it is added, never guessed at from its last word.

    A read and not a column on purpose: a name missing from the set today is
    corrected by adding it, over every row already written.
    """
    if error_type is None:
        return None
    bare = "." not in error_type
    if error_type in (_BARE_TIMEOUTS if bare else _TIMEOUTS):
        return FailureKind.TIMEOUT
    if error_type in (_BARE_CANCELLATIONS if bare else _CANCELLATIONS):
        return FailureKind.CANCELLATION
    return FailureKind.OTHER
