# 2026-12-03 · dev-agent-456 — `get_system_info()` reads `model_name`; the agent module imports no `ai_common`

2026-12-03 10:15 +03. Branch `worktree-issue-456`, cut with `--no-track` from
`origin/dev-06` at `bb69985`. Range `bb69985..` this entry's commit: three
commits ahead of `origin/dev-06`, the entry included. Closes #456.

## The two defects

`ComplianceAgent.get_system_info()` read `self.generator.model`, and
`Generator` has only ever had `model_name`, so every call raised
`AttributeError`. It now reads `model_name`. `tests/test_compliance_agent.py`
builds the agent through `__new__` with a fake vector DB, and the generator
through its own constructor with `build_structured_llm` replaced at the
generator's reference. The test pins the whole returned dict as a literal,
including `"generator_model": "fake-model"`. The assistant put the old `.model`
read back and ran the test, which went red on the `AttributeError`, then
restored the fix.

`compliance_agent.py` imported `calculate_token_cost` from `ai_common` at module
scope and never called it. The import is gone, and
`git grep -nE "^[[:space:]]*(from|import) ai_common" -- src/clause_and_effect`
returns nothing. `src/main_dev.py` still imports `get_llm` at module scope, so
this says nothing about how fast the product entry point imports.

## What the import cost: almost nothing, and why the triage figure does not reproduce

The issue quoted line 9 as `from ai_common import calculate_token_cost, get_llm`.
At `bb69985` it read `from ai_common import calculate_token_cost` alone, because
#487 (`59a494c`) had already removed the dead `get_llm`. The triage's 1.62 s
for that step measured `get_llm` too, which is the name that loads
`langchain_core`.

The assistant measured with the triage's method: one process, `perf_counter`
around each import in order, `PYTHONPATH=. uv run python`, four runs on each
side, on the same machine and in the same worktree venv. These are **warm-cache**
figures, except that the first "before" run was the first import after the
worktree's venv was created, and it is left out of the ranges below (its
retrieval step was 2.33 s). The "after" runs were taken under heavier machine
load, so their retrieval range is wider. The "after" step that changed is the
last row, and it is the one to compare.

| step | before (`bb69985`), 3 warm runs | after, 4 runs |
|---|---|---|
| import `generators.generator` | 0.10–0.11 s · 211 modules | 0.09–0.21 s · 211 |
| import `retrieval` | 1.02–1.06 s · 1,252 | 1.07–1.83 s · 1,252 |
| `from ai_common import calculate_token_cost` | 0.00 s · 1,255 | — |
| import `agents.compliance_agent` (remainder) | 0.00 s · 1,257 | 0.00–0.01 s · 1,254 |

`torch` and `langchain_core` were loaded in neither case. `ai_common` was
loaded before and is not loaded after. Alone, in a fresh process,
`from ai_common import calculate_token_cost` took 0.095 s and loaded
`ai_common`, `ai_common.enums` and `ai_common.price`, 196 modules in total, with
no `langchain_core`: `ai_common`'s top level no longer pulls its model layer.
So the removal saves three modules and no measurable time. The agent module's
import cost is now almost all `retrieval`, which the issue puts out of scope.

## Prose that named the import

CLAUDE.md's `src/llm/` paragraph and `src/llm/structured.py`'s module docstring
each named `compliance_agent.py` as a direct `ai_common` importer, beside a
`git grep` that lists every importer. The first commit replaced the name with
`main_dev.py`. The Standards reviewer pointed out that the named file was the
part that went stale, and that the same sentence lived in two places, so the
second commit names no file and leaves the listing to the `git grep`.

`docs/design/llm-call-log.md` said `compliance_agent.py` and
`gdpr_test_data_generation.py` "use `calculate_token_cost` today for their own
reporting". The assistant checked with `git grep`. Neither had ever called it.
The paragraph now says nothing computes a cost with it, and its Verified-against
line records that check. The first rewrite kept a clause about the removal in
#456, which is history in a current-state document, and the second commit
dropped it. `docs/evaluation-plan.md` called `compliance_agent.py` untested; it
now says one regression test each for it and `generator.py` is the accepted
state.

## Checks

- `make test`: 2116 passed, 5 xfailed. The first full run had one failure,
  `test_installed_packages_match_uv_lock`, because the new worktree venv lacked
  the `migrations` group. `uv sync --frozen --all-groups` fixed the venv. The
  code was not at fault.
- `bash .claude/hooks/check-hooks.sh`, first run: one FAIL, the CPU-timing
  check "fail is not linear in many lines" (15 ms at 2,500 lines, 142 ms at
  10,000, against at most eight times). The assistant also edited CLAUDE.md
  while that run was going, so the run is not evidence. The re-run on the
  committed tree: ALL CHECKS PASSED, 8,508 `ok` and no `FAIL`.
- Two-axis review, with Standards and Spec as separate subagents. Spec found
  nothing missing or wrong. Standards found no hard violation. Its three
  judgement calls were all taken in the second commit.

## Open

- `src/scripts/gdpr_test_data_generation.py` imports `calculate_token_cost` and
  never calls it. Out of scope for #456 and not filed.
- `get_system_info()`'s `embedding_model` reads
  `self.vector_db.embedding_generator.model` through two objects. It was not
  touched.
