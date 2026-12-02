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
import os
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
#
# **What the guard reads.** Every ``*.py`` under the repository except hidden
# directories (``.venv``, ``.git``, ``.claude`` and the worktrees in it,
# ``.github``), the top-level ``tests/``, and ``scripts/probe_*.py`` — the one
# exemption :mod:`src.llm.attribution` states. In each file, a *site* is any
# reference to ``get_llm``, not only a call: the name itself, any name an
# ``import ... get_llm as x`` binds, and any attribute ``.get_llm``. So
# ``build_model(...)`` after ``from ai_common import get_llm as build_model``,
# ``partial(get_llm, ...)`` and ``ai_common.llm.get_llm(...)`` are all sites,
# and a reference that is not a call with both keywords fails. Round 1 of #487
# measured the first two, and a non-probe ``scripts/`` file, surviving green
# under the previous guard, which matched a callee spelled ``get_llm`` under
# ``src/`` only.
#
# **The trade.** ``partial(get_llm, app_url=APP_URL, app_title=APP_TITLE)``
# would attribute correctly, and it is refused anyway: it is not a call, and
# following a partial to the call it ends in is what a static check cannot do.
# Nothing here writes one; write the call out instead.
#
# **What it cannot read**, by design: a name spelled at run time
# (``getattr(ai_common, "get_llm")``), and a request to openrouter.ai written
# by hand. Neither is a shape anyone here writes; the second is what
# ``test_nothing_else_builds_an_openrouter_model`` narrows to the libraries.

#: The files that reference `get_llm`, written out. A new one turns
#: `test_the_get_llm_sites_are_the_known_ones` red, so whoever adds it decides
#: whether it may build an OpenRouter model.
GET_LLM_SITES = {
    "src/llm/structured.py",
    "src/main_dev.py",
    "src/scripts/gdpr_test_data_generation.py",
}

#: Each keyword → the one name it must pass, bound only by the import of it.
ATTRIBUTION = {"app_url": "APP_URL", "app_title": "APP_TITLE"}


def _exempt(rel: Path) -> bool:
    return rel.parent == Path("scripts") and rel.name.startswith("probe_")


def _python_files() -> list[Path]:
    files = []
    for directory, dirnames, filenames in os.walk(ROOT):
        here = Path(directory)
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and not (here == ROOT and d == "tests")
        )
        for name in sorted(filenames):
            rel = (here / name).relative_to(ROOT)
            if name.endswith(".py") and not _exempt(rel):
                files.append(rel)
    return files


def _get_llm_references(tree: ast.AST) -> list[tuple[ast.AST, ast.Call | None]]:
    """Every reference to ``get_llm`` in ``tree``, each paired with the call
    it is the callee of, or ``None`` when it is not one."""
    names = {"get_llm"}
    references: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "get_llm":
                    names.add(alias.asname or alias.name)
                elif alias.name == "*" and (node.module or "").startswith("ai_common"):
                    # Binds `get_llm` with no name in the file to find it by.
                    references.append(node)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id in names) or (
            isinstance(node, ast.Attribute) and node.attr == "get_llm"
        ):
            references.append(node)
    callee_of = {
        id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)
    }
    return [(ref, callee_of.get(id(ref))) for ref in references]


def _sites() -> dict[str, tuple[ast.AST, list[tuple[ast.AST, ast.Call | None]]]]:
    sites = {}
    for rel in _python_files():
        tree = ast.parse((ROOT / rel).read_text(), filename=str(rel))
        references = _get_llm_references(tree)
        if references:
            sites[rel.as_posix()] = (tree, references)
    return sites


def _bindings(tree: ast.AST, name: str) -> list[str]:
    """Every statement in ``tree`` that binds ``name``, as text."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if (alias.asname or alias.name.split(".")[0]) == name:
                    found.append(ast.unparse(node))
        elif isinstance(node, ast.Name) and node.id == name and not isinstance(
            node.ctx, ast.Load
        ):
            found.append(f"line {node.lineno}: {name} rebound")
        elif isinstance(node, ast.arg) and node.arg == name:
            found.append(f"line {node.lineno}: {name} is a parameter")
        elif isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ) and node.name == name:
            found.append(f"line {node.lineno}: {name} is a definition")
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            found.append(f"line {node.lineno}: {name} is an exception")
    return found


def test_the_guard_reads_scripts_but_not_the_probes():
    walked = {rel.as_posix() for rel in _python_files()}

    assert "scripts/score_retrieval.py" in walked
    assert "src/llm/structured.py" in walked
    assert "scripts/probe_three_shape_pool.py" not in walked
    assert not any(p.startswith(("tests/", ".")) for p in walked)


def test_the_get_llm_sites_are_the_known_ones():
    assert set(_sites()) == GET_LLM_SITES


@pytest.mark.parametrize("path", sorted(GET_LLM_SITES))
def test_every_get_llm_reference_is_a_call_passing_the_one_definition(path):
    tree, references = _sites()[path]
    assert references
    for ref, call in references:
        assert call is not None, f"not a call: {ast.unparse(ref)}"
        keywords = {
            k.arg: k.value.id for k in call.keywords if isinstance(k.value, ast.Name)
        }
        for keyword, constant in ATTRIBUTION.items():
            assert keywords.get(keyword) == constant, ast.unparse(call)
    for constant in ATTRIBUTION.values():
        # Bound once, by the import: a local `APP_URL = ...` would pass the
        # keyword check above with some other value.
        assert _bindings(tree, constant) == [
            "from src.llm.attribution import APP_TITLE, APP_URL"
        ]


#: Libraries that build an OpenRouter model without `get_llm`, and so without
#: the attribution: `ChatOpenRouter` is what `get_llm` builds, `openrouter` the
#: SDK beneath it, `init_chat_model` LangChain's generic builder.
OTHER_ROUTES = {"ChatOpenRouter", "init_chat_model", "langchain_openrouter", "openrouter"}


def test_nothing_else_builds_an_openrouter_model():
    found = []
    for rel in _python_files():
        tree = ast.parse((ROOT / rel).read_text(), filename=str(rel))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                spelled = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                spelled = [(node.module or "").split(".")[0]]
                spelled += [alias.name for alias in node.names]
            elif isinstance(node, ast.Name):
                spelled = [node.id]
            elif isinstance(node, ast.Attribute):
                spelled = [node.attr]
            else:
                continue
            found += [f"{rel}:{node.lineno} {s}" for s in spelled if s in OTHER_ROUTES]
    assert found == []
