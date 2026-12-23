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
# ``.github``), any directory holding a ``pyvenv.cfg`` (a virtualenv not named
# with a dot), the top-level ``tests/``, and ``scripts/probe_*.py`` — the one
# exemption :mod:`src.llm.attribution` states.
#
# **What makes a file a site.** Any import of ``get_llm``, used or not, and
# any other reference to it: the name itself, any attribute ``.get_llm``, and
# a star import from ``ai_common``. In a site, every reference must be a call
# passing both keywords, and every import must bind the name ``get_llm``
# itself. An import counts because a binding is what another module imports
# (review round 2 of #487: ``from ai_common import get_llm as build_model``,
# never called, and a second file calling ``build_model`` from it, survived
# green). The rename is refused because a renamed binding re-exported is no
# longer findable by name in the file that imports it; with the name kept, that
# file holds ``get_llm`` too and is a site.
#
# **The trades.** Two shapes that would attribute correctly are refused anyway,
# and nothing here writes either: ``partial(get_llm, app_url=APP_URL,
# app_title=APP_TITLE)``, which is not a call, and following a partial to the
# call it ends in is what a static check cannot do; and
# ``from ai_common import get_llm as build_model`` called correctly, which is
# the rename above. Write the call out, under its own name.
#
# **What it cannot read**, by design: a name spelled at run time
# (``getattr(ai_common, "get_llm")``), an endpoint or a key not spelled in the
# file (assembled at run time, or passed in, as with ``httpx.post(url, ...)``
# whose ``url`` is a parameter), and the OpenAI SDK's own ``OPENAI_BASE_URL``
# environment variable.
# ``test_every_other_route_to_openrouter_is_a_known_one`` holds the routes that
# do not pass through ``get_llm`` to the spellings it can read.

#: The files that import or reference `get_llm`, written out. A new one turns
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
            if not d.startswith(".")
            and not (here == ROOT and d == "tests")
            and not (here / d / "pyvenv.cfg").exists()
        )
        for name in sorted(filenames):
            rel = (here / name).relative_to(ROOT)
            if name.endswith(".py") and not _exempt(rel):
                files.append(rel)
    return files


def _get_llm_uses(
    tree: ast.AST,
) -> tuple[list[str], list[tuple[ast.AST, ast.Call | None]]]:
    """``(imports, references)`` of ``get_llm`` in ``tree``: the name each
    import binds (``*`` for a star import from ``ai_common``), and every other
    reference, each paired with the call it is the callee of, or ``None``."""
    names = {"get_llm"}
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "get_llm":
                    names.add(alias.asname or alias.name)
                    imports.append(alias.asname or alias.name)
                elif alias.name == "*" and (node.module or "").startswith("ai_common"):
                    imports.append("*")
    references = [
        node for node in ast.walk(tree)
        if (isinstance(node, ast.Name) and node.id in names)
        or (isinstance(node, ast.Attribute) and node.attr == "get_llm")
    ]
    callee_of = {
        id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)
    }
    return imports, [(ref, callee_of.get(id(ref))) for ref in references]


def _sites() -> dict[str, tuple[ast.AST, list[str], list[tuple[ast.AST, ast.Call | None]]]]:
    sites = {}
    for rel in _python_files():
        tree = ast.parse((ROOT / rel).read_text(), filename=str(rel))
        imports, references = _get_llm_uses(tree)
        if imports or references:
            sites[rel.as_posix()] = (tree, imports, references)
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
    tree, imports, references = _sites()[path]
    assert [name for name in imports if name != "get_llm"] == [], "renamed or star"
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


# --- every other route to OpenRouter ------------------------------------------
#
# Four spellings of a route that does not pass through `get_llm`, each a name
# no attribution can ride along on:
#
# * a **library** that builds an OpenRouter model: `ChatOpenRouter` (what
#   `get_llm` builds), `langchain_openrouter`, `openrouter` (the SDK beneath
#   it), `init_chat_model` (LangChain's generic builder);
# * the **endpoint**: a string constant naming `openrouter.ai`, docstrings
#   aside;
# * the **key**: `OPENROUTER_API_KEY` as a name, an attribute, or a whole
#   string;
# * an **OpenAI-compatible client**, which reaches OpenRouter by a `base_url`
#   that may come from anywhere, so the endpoint spelling alone would miss it:
#   `openai`, `langchain_openai`, `OpenAI`, `AsyncOpenAI`, `ChatOpenAI`,
#   `AzureChatOpenAI`.
#
# Review round 2 of #487 measured `ChatOpenAI(base_url="https://openrouter.ai
# /api/v1")` surviving green when only the libraries were read. Every spelling
# found is held to a literal inventory, one entry per occurrence, so a new
# route, or a second one in a file already listed, needs a decision.

LIBRARIES = {"ChatOpenRouter", "init_chat_model", "langchain_openrouter", "openrouter"}
OPENAI_COMPATIBLE = {
    "openai", "langchain_openai", "OpenAI", "AsyncOpenAI", "ChatOpenAI", "AzureChatOpenAI",
}
KEY = "OPENROUTER_API_KEY"
ENDPOINT = "openrouter.ai"

#: What each entry is: `config.py` declares the key; `llm_config.py` reads it
#: into the roster `get_llm` builds from; `call_log_run.py` registers it with the
#: call log, whose `sweep.py` names the endpoint, for the `/api/v1/generation`
#: metadata GET, which is not a model request; `socket_patch.py` names the endpoint as its capture predicate;
#: `embedding_generator.py` builds an OpenAI client for embeddings at
#: api.openai.com.
OTHER_ROUTES = [
    "src/call_log/capture/socket_patch.py openrouter.ai",
    "src/call_log/sweep.py openrouter.ai",
    "src/call_log_run.py OPENROUTER_API_KEY",
    "src/clause_and_effect/retrieval/embedding_generator.py OpenAI",
    "src/clause_and_effect/retrieval/embedding_generator.py OpenAI",
    "src/clause_and_effect/retrieval/embedding_generator.py openai",
    "src/config.py OPENROUTER_API_KEY",
    "src/llm_config.py OPENROUTER_API_KEY",
]


def _docstrings(tree: ast.AST) -> set[int]:
    owners = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return {
        id(node.body[0].value) for node in ast.walk(tree)
        if isinstance(node, owners) and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }


def _route_spellings(node: ast.AST, docstrings: set[int]) -> list[str]:
    if isinstance(node, ast.Import):
        spelled = [alias.name.split(".")[0] for alias in node.names]
    elif isinstance(node, ast.ImportFrom):
        spelled = [(node.module or "").split(".")[0]]
        spelled += [alias.name for alias in node.names]
    elif isinstance(node, ast.Name):
        spelled = [node.id]
    elif isinstance(node, ast.Attribute):
        spelled = [node.attr]
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        if id(node) in docstrings:
            return []
        if ENDPOINT in node.value.lower():
            return [ENDPOINT]
        return [KEY] if node.value == KEY else []
    else:
        return []
    return [s for s in spelled if s in LIBRARIES | OPENAI_COMPATIBLE | {KEY}]


def test_every_other_route_to_openrouter_is_a_known_one():
    found = []
    for rel in _python_files():
        tree = ast.parse((ROOT / rel).read_text(), filename=str(rel))
        docstrings = _docstrings(tree)
        for node in ast.walk(tree):
            found += [f"{rel} {s}" for s in _route_spellings(node, docstrings)]
    assert sorted(found) == OTHER_ROUTES
