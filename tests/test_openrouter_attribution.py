"""
OpenRouter requests carry this project's app attribution, not LangChain's (#25).

``ChatOpenRouter`` sends ``app_url`` / ``app_title`` as the ``HTTP-Referer`` /
``X-Title`` headers, which OpenRouter's dashboard attributes spend to. Left
unset they default to ``https://docs.langchain.com`` and ``LangChain`` — what
every request this project made carried until #25, visible in the committed
``2026-09-05-openrouter-body-observations/base-1.json`` that the transport
below replays as its answer.

**The seam is the wire.** The library builds its own ``httpx.Client`` and
``httpx.AsyncClient`` and exposes no hook for a transport, so the tests replace
the two default transports' handlers and read the request each one received.
A field on the model object would prove only that a value was set; the header
is what OpenRouter reads. Both clients are covered because the library builds
both, and each gets the headers separately.

**Expected values are literals** (CLAUDE.md), never imported from
:mod:`src.llm.attribution`, so a changed definition disagrees with a test
rather than with itself.
"""
import ast
import asyncio
import json
import socket
from pathlib import Path

import httpx
import pytest
from ai_common.enums import LlmServers, ModelNames
from pydantic import BaseModel, SecretStr

from src.llm.channels import FUNCTION_CALLING
from src.llm.structured import build_structured_llm

ROOT = Path(__file__).resolve().parents[1]
BASE_1 = (
    ROOT / "docs" / "eval-reports" / "2026-09-05-openrouter-body-observations"
    / "base-1.json"
)

EXPECTED_TITLE = "clause-and-effect"
EXPECTED_REFERER = "https://github.com/bgunyel/clause-and-effect"
LANGCHAIN_VALUES = ("LangChain", "https://docs.langchain.com")


class Capital(BaseModel):
    city: str


def _model_params() -> dict:
    # Shaped like one `get_llm_config` entry, written out so no `.env` is read.
    return {
        "model": ModelNames.DEEPSEEK_V_4_FLASH_0731,
        "model_provider": LlmServers.OPENROUTER,
        "api_key": SecretStr("sk-or-test"),
        "model_args": {
            "temperature": 0,
            "reasoning_effort": "high",
            "top_p": 0.95,
            "provider": {"require_parameters": True},
        },
        "structured_output": FUNCTION_CALLING,
    }


def _replayed() -> httpx.Response:
    """base-1's answer, decoded: the captured gzip headers would make httpx
    try to gunzip plain JSON."""
    wire = json.loads(BASE_1.read_text())["wire"][0]
    headers = {
        k: v for k, v in wire["response_headers"].items()
        if k not in ("content-encoding", "transfer-encoding", "content-length")
    }
    return httpx.Response(
        200, headers=headers, content=json.dumps(wire["response_body"]).encode()
    )


@pytest.fixture
def wire(monkeypatch):
    """Every request either default transport is handed, answered from base-1."""
    seen: dict[str, list[httpx.Request]] = {"sync": [], "async": []}

    def handle_request(self, request):
        seen["sync"].append(request)
        return _replayed()

    async def handle_async_request(self, request):
        seen["async"].append(request)
        return _replayed()

    # Fail closed. Should the library ever send through something other than
    # httpx's default transports, the patches below would never fire and the
    # request would go to openrouter.ai; this refuses the connection instead.
    def refuse(*args, **kwargs):
        raise AssertionError("a request left the patched transports for the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_request)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request
    )
    monkeypatch.delenv("OPENROUTER_APP_URL", raising=False)
    monkeypatch.delenv("OPENROUTER_APP_TITLE", raising=False)
    return seen


def _assert_attributed_to_this_project(request: httpx.Request) -> None:
    assert request.url == "https://openrouter.ai/api/v1/chat/completions"
    assert request.headers["x-title"] == EXPECTED_TITLE
    assert request.headers["http-referer"] == EXPECTED_REFERER
    for name, value in request.headers.items():
        for langchain in LANGCHAIN_VALUES:
            assert langchain not in value, f"{name}: {value}"


def test_the_sync_client_sends_this_projects_attribution(wire):
    build_structured_llm(_model_params(), Capital).invoke("Capital of Türkiye?")

    assert wire["async"] == []
    assert len(wire["sync"]) == 1
    _assert_attributed_to_this_project(wire["sync"][0])


def test_the_async_client_sends_this_projects_attribution(wire):
    asyncio.run(
        build_structured_llm(_model_params(), Capital).ainvoke("Capital of Türkiye?")
    )

    assert wire["sync"] == []
    assert len(wire["async"]) == 1
    _assert_attributed_to_this_project(wire["async"][0])


# --- every call site passes the one definition --------------------------------

#: The `get_llm` call sites under `src/`, written out. A new one turns
#: `test_the_get_llm_call_sites_are_the_known_ones` red, so whoever adds it
#: decides whether it may build an OpenRouter model. `scripts/probe_*.py` are
#: outside `src/` and deliberately unchanged: each is a dated measurement.
GET_LLM_SITES = {
    "src/llm/structured.py",
    "src/main_dev.py",
    "src/scripts/gdpr_test_data_generation.py",
}


def _get_llm_calls() -> dict[str, list[ast.Call]]:
    calls: dict[str, list[ast.Call]] = {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name == "get_llm":
                calls.setdefault(str(path.relative_to(ROOT)), []).append(node)
    return calls


def _imports_from_attribution(path: str) -> set[str]:
    tree = ast.parse((ROOT / path).read_text())
    return {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "src.llm.attribution"
        for alias in node.names
    }


def test_the_get_llm_call_sites_are_the_known_ones():
    assert set(_get_llm_calls()) == GET_LLM_SITES


@pytest.mark.parametrize("path", sorted(GET_LLM_SITES))
def test_every_get_llm_call_passes_the_one_definition(path):
    calls = _get_llm_calls()[path]
    assert calls
    for call in calls:
        keywords = {
            k.arg: k.value.id for k in call.keywords if isinstance(k.value, ast.Name)
        }
        assert keywords.get("app_url") == "APP_URL", ast.unparse(call)
        assert keywords.get("app_title") == "APP_TITLE", ast.unparse(call)
    assert {"APP_URL", "APP_TITLE"} <= _imports_from_attribution(path)
