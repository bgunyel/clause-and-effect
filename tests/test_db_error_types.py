"""
Unit tests for :mod:`src.db.error_types`: what a stored ``error_type`` says.

**Every expected value is a literal**, the names included: they are the strings
the column holds, and a name built by :func:`~src.db.error_types.qualified_name`
would agree with the reader whatever both of them said.

The last two tests are about the installed packages and not about the function.
The reader compares strings, so a client that renames a timeout class, or an
integration that starts wrapping one, would turn every such row into *anything
else* with nothing raised (#383 is that failure, one layer up). CI runs this
suite on every pull request (#530), so a lock that does either is red there.
"""
import importlib

import pytest

from src.db.error_types import FailureKind, failure_kind

TIMEOUTS = [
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
    "langchain_google_genai.chat_models.GoogleTimeoutError",
    "langchain_core.exceptions.ModelTimeoutError",
    "langchain_openai.chat_models._client_utils.StreamChunkTimeoutError",
    "langchain_anthropic._stream_timeout.StreamChunkTimeoutError",
]


@pytest.mark.parametrize("error_type", TIMEOUTS)
def test_a_library_timeout_is_a_timeout(error_type):
    assert failure_kind(error_type) is FailureKind.TIMEOUT


def test_a_cancellation_is_its_own_kind_and_not_a_timeout():
    """
    What an outer deadline arrives as, and also what a Ctrl-C'd task or a
    cancelled sibling arrives as. Which it was is not in the name, so the
    reader is told *cancellation* and decides with the row's deadline columns.
    """
    assert failure_kind("asyncio.exceptions.CancelledError") is FailureKind.CANCELLATION


@pytest.mark.parametrize(
    "error_type",
    [
        "httpx.RemoteProtocolError",
        "httpx.ConnectError",
        "builtins.ConnectionError",
        "src.llm.call.LlmResponseError",
        # A 504: the server answered, and what it said was that something
        # behind it timed out. Nobody on this side stopped waiting.
        "anthropic.GatewayTimeoutError",
        # A timeout of a library the set does not name. A full name is looked
        # up in full and never by its last word, so this is the trade: unknown
        # until it is added, rather than guessed at.
        "requests.exceptions.ReadTimeout",
    ],
)
def test_any_other_name_is_neither(error_type):
    assert failure_kind(error_type) is FailureKind.OTHER


def test_no_name_is_no_failure_and_not_a_kind_of_one():
    """
    Null is what a call that ended ``OK`` holds, and an attempt that got a
    response. Counted as ``OTHER``, every success would be a failure.
    """
    assert failure_kind(None) is None


@pytest.mark.parametrize(
    ("bare", "kind"),
    [
        ("ReadTimeout", FailureKind.TIMEOUT),
        ("APITimeoutError", FailureKind.TIMEOUT),
        ("TimeoutError", FailureKind.TIMEOUT),
        ("CancelledError", FailureKind.CANCELLATION),
        ("RemoteProtocolError", FailureKind.OTHER),
        ("LlmResponseError", FailureKind.OTHER),
    ],
)
def test_a_bare_name_from_before_383_is_read_by_its_class_name(bare, kind):
    """
    ``llm_call`` rows written before #383 hold ``__name__`` alone. Which httpx a
    ``ReadTimeout`` came from is lost; that it is a timeout is not.
    """
    assert failure_kind(bare) is kind


@pytest.mark.parametrize("error_type", [*TIMEOUTS, "asyncio.exceptions.CancelledError"])
def test_each_name_is_the_name_of_an_installed_class(error_type):
    """A renamed or moved class leaves a string here that no row will ever hold."""
    module, _, name = error_type.rpartition(".")

    cls = getattr(importlib.import_module(module), name)

    assert issubclass(cls, BaseException)
    assert (cls.__module__, cls.__qualname__) == (module, name)


def test_every_class_under_a_timeout_root_is_in_the_set():
    """
    The other direction, and the one that has already happened: langchain-openai
    re-raises ``openai.APITimeoutError`` as a subclass of its own, so the SDK's
    name is not the one a ``ChatOpenAI`` call stores.

    **What it can find is a class under one of these roots**, in a client or an
    integration ``ai_common`` can build. ``ModelTimeoutError`` is among them
    because Google's wrapper descends from no SDK's timeout, and the first
    version of this test, which walked the SDKs alone, passed without it. An
    integration that raised a timeout under none of the roots would pass still.
    """
    for package in (
        "langchain_openai", "langchain_anthropic", "langchain_groq",
        "langchain_openrouter", "langchain_ollama", "langchain_google_genai",
    ):
        importlib.import_module(package)

    def with_subclasses(cls):
        yield cls
        for subclass in cls.__subclasses__():
            yield from with_subclasses(subclass)

    roots = (
        ("builtins", "TimeoutError"),
        ("httpx", "TimeoutException"),
        ("httpx2", "TimeoutException"),
        ("openai", "APITimeoutError"),
        ("anthropic", "APITimeoutError"),
        ("groq", "APITimeoutError"),
        ("langchain_core.exceptions", "ModelTimeoutError"),
    )
    # Clients and integrations only, so that neither a fake in another test
    # module nor an unrelated library another test imported can change the
    # answer with the order the suite runs in.
    clients = ("builtins", "httpx", "httpx2", "openai", "anthropic", "groq", "langchain_")
    installed = {
        f"{cls.__module__}.{cls.__qualname__}"
        for module, name in roots
        for cls in with_subclasses(getattr(importlib.import_module(module), name))
        if cls.__module__.partition(".")[0].startswith(clients)
    }

    assert installed == set(TIMEOUTS)
