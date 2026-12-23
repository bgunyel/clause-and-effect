# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A question-answering system over regulatory text (GDPR first), built
**evaluation-first**: every architecture decision gets measured before it is
kept. Two halves live side by side and are held to different standards —

> **The algorithm does not need to be perfect. The evaluation pipeline does.**
> (`docs/evaluation-plan.md` §1, "the asymmetry of standards")

The eval is the durable asset; the RAG pipeline is replaceable. A defect in
`src/eval/` corrupts every decision taken on its output, so eval components
require tests and measured evidence. The generator and agent being tested only
where a specific property has to be pinned, and no further, is an accepted state.

## Commands

```bash
make test                                  # uv run --group test pytest tests/
uv run --group test pytest tests/test_chunker.py::test_name   # single test
uv run --group test pytest tests/ -k pattern

make audit          # tier 1: osv-scanner over the committed uv.lock
make scan           # tier 2: GuardDog static analysis on every locked dep (slow, cached)
make verify         # audit + scan
make upgrade-safe   # resolve an upgrade, run BOTH tiers, revert unless clean
```

`make upgrade-safe` must pass before a PR is merged into main branch. The five
gate targets run `supply-chain-guards`, installed once per machine as a uv tool
(the Makefile says how). `make scan`/`verify`/`upgrade-safe` accept
`GUARDDOG_BUDGET=<seconds>`; **exit 75 means unfinished, not pass** — `make`
collapses it to 2, so a caller that must tell the two apart runs
`supply-chain-guards scan --time-budget N` directly. Findings are adjudicated
with the `waiver-review` skill, which comes with the supply-chain-guards plugin.

### Corpus pipeline

```
gdpr.pdf → gdpr.docling.json → gdpr_articles.json → data/chunks/<snapshot> → Qdrant
```

```bash
python -m src.scripts.export_docling_json [--force]        # ~6 min CPU OCR; output committed
python -m src.scripts.generate_gdpr_articles [--source tree|markdown|pdf]
python -m src.scripts.generate_chunks [--dry-run] [--force]
python -m src.scripts.index_documents [--check] [--snapshot NAME]
```

### Eval and judge

```bash
python -m src.eval.golden_qa                 # deterministic golden-set gates, summary
python -m src.eval.sufficiency.judge         # A→B→C probe harness over 8 chosen cases
uv run python -m scripts.probe_a2_panel      # scripts/probe_*.py — one measurement each
```

### Migrations

```bash
uv run --group migrations alembic upgrade head
uv run --group migrations alembic upgrade head --sql    # print, apply nothing
uv run --group migrations alembic revision --autogenerate -m "..."
```

Alembic is a `migrations` dependency group, not a runtime dependency; the DB URL
comes from `DB_URL` in `.env` via `src.call_log.engine`, never from `alembic.ini`.
`include_object` in `migrations/env.py` is load-bearing — the Supabase project is
shared, and autogenerate without it writes a migration that drops someone else's
table.

## Architecture

**`src/clause_and_effect/`** — the product path. `parsers/` (docling → articles),
`chunking/` (`Chunker`, `Regulation`, `chunk_store` snapshots), `retrieval/`
(Qdrant + OpenAI embeddings), `generators/`, `agents/ComplianceAgent` (retrieve →
generate). Synchronous throughout.

**`src/eval/`** — `dataset.py` (typed loaders), `golden_qa.py` (deterministic
gates on the golden set), `sufficiency/` (the LLM judge). Async throughout.

**`src/llm/`** — the shared model-call tier, beside `config.py` because both the
product path and the judge reach it: `channels.py` (how a model is asked for a
schema), `structured.py` (`build_structured_llm` — how the judge and the
generator build a model, and their only route to `ai_common`'s model layer,
`get_llm`, the import that costs torch; the judge still loads `ai_common.enums`
through `llm_config.py`, and other modules import `ai_common` directly,
which
`git grep -lE "^[[:space:]]*(from|import) ai_common" -- src scripts` lists).
Everything here encodes a fact about
LangChain or OpenRouter. `src/eval/sufficiency/llm.py` is the judge's adapter
over it and over `src/call_log/call.py`, and holds the judge's vocabulary — `JudgeResponseError`,
`StageResponse`, the `stage=` labels — and, because `stage_call` is the one
place every judge call passes and no product call does, the backstop that
counts judge calls made with no case or no declared outer deadline (#435).

**`src/call_log/`** — the LLM call log: `llm_run` (per process) / `llm_call` (per
logical call) / `llm_attempt` (per upstream HTTP request). It sits directly under
`src/` because both the product and judge paths make model calls. `call.py` is
the wrapper every call goes through (`llm_call` / `llm_call_sync` — invoke, time,
log, unwrap; `CallRecord`, `LlmResponse`, `sum_costs`). `capture/` is
the write-side (context vars, response readers, recorder); `repos/`, `models/`,
`engine.py` are storage; `capture/socket_patch.py` is the patch on `httpx` that
writes `llm_attempt`. It is to move to `ai-common`, so it imports nothing under
`src/` but itself (`tests/test_log_boundary.py`); what it needs from here,
**`src/call_log_run.py`** registers (#588). That module is also what entry points
import the seam from (`src/call_log/run.py`), with `setup_logging()` before it —
`async with call_log_run()` / `with call_log_run_sync()` — which installs that
patch when the log is enabled — unless the entry point measures the wire and
passes `capture_attempts=False` — finishes the run and logs the exit report.
Every `__main__` under `src/` and `scripts/` enters it, with no exemption list,
and `tests/test_call_log_run_adoption.py` fails on a new one that does not;
call `sys.exit` after the block, not inside it, and parse arguments before it
(#462). See
`docs/design/llm-call-log.md` for what is built and what is still specification
— the enrichment sweep (`src/call_log/sweep.py`) is built and has not yet swept a
live row.

**`src/log_analysis/`** — what the log is read for: the acceptance reads and the
pin read, through the log's public `read`. It imports `src/call_log/` and never the
reverse, because the log is to move to `ai-common` and the analysis stays (#587).

**Two DB drivers on purpose.** asyncpg serves the async judge path, psycopg the
sync product path; an asyncpg connection is bound to the loop that opened it, so
a sync caller cannot borrow the async pool. Only one is ever built per process,
with one accepted exception: the socket patch writes through the engine that
matches the client it intercepts, so a process sending through both an
`httpx.AsyncClient` and an `httpx.Client` builds both
(`src/call_log/capture/socket_patch.py` says why).

**The sufficiency judge** is a three-stage protocol, each stage structurally
blinded to what would let it rationalize: A sees question + gold answer (never
the quote), B answers from the quote alone (never the gold answer), C adjudicates
claims against B's blind answer (never the quote). Blinding is enforced by which
fields a prompt builder interpolates — a prompt cannot leak what it was never
given, and the tests assert this as an invariance property. Panelists vote;
disagreement is signal, not noise. **The judge is a defect finder for the golden
set, not a classifier** — there is no held-out set, because the 433 Tier-1 cases
are the population.

## Rules that are not style preferences

**Import cost is a design constraint.** `ai_common` pulls langchain →
transformers → torch (8.34s measured). Hence: `src/config.py` (paths/keys, 0.21s)
is split from `src/llm_config.py` (models); `src/eval/sufficiency/__init__.py`,
`src/call_log/capture/__init__.py` and `src/llm/__init__.py` deliberately export
nothing, so importing a submodule does not run a heavy `__init__`;
`src/llm/structured.py` defers `get_llm` into the function body and hides
`langchain_core` behind `TYPE_CHECKING`; `llm_call()` imports the storage layer
lazily. Guarded by
`test_importing_a_judge_stage_does_not_load_torch`. Re-measure before assuming
either way — several of these claims have been checked and found stale.

**Never change identity derivations.** `Chunker._create_chunk_id` and
`VectorDatabase.POINT_ID_NAMESPACE` derive every stored vector's identity; a
change re-keys the corpus and a re-index writes a parallel set of points instead
of updating in place.

**One producer, one consumer.** `generate_chunks.py` is the only thing that makes
chunks; `index_documents.py` is the only thing that indexes them, and it indexes
a written snapshot, never a fresh chunking. Pruning orphaned points is not
optional. Metadata is written last, so a collection never advertises a snapshot
it only partly holds.

**The docling *tree* is the corpus source, not the markdown.** The markdown
serializer flattens nested lists, so a sub-item is severed from the stem that
governs it — invisible in the text, and it corrupted 43 of 99 articles for weeks.
`--source markdown` is kept only as a cross-check.

**Logging, never `print`.** Libraries call `logging.getLogger(__name__)` and
configure nothing; only entry-point scripts call `setup_logging()`. Not
`RichHandler` — it word-wraps and breaks a sha256 across two lines.

**Nothing in the call log raises.** A logging failure must never fail a judged
call and must never be silent: repositories catch, return a bool, and count
themselves in `LEDGER`. A caller's misuse is not a logging failure: the
wrappers in `src/call_log/capture/context.py` (`with_case`, `with_deadline`,
`without_deadline`) raise at the call on a wrong argument, on purpose, so the
mistake is found on the first run and before a model call is paid for (#385,
ADR 0007).

**Null means the provider did not report it, and null is never zero.** Cost is
`Numeric` and is bound as `Decimal(str(value))`, never `Decimal(float)`.

**Tests must not call the function under test.** Expected keys, formats,
constants and compiled SQL are written as literals. Tests use fakes and touch no
live Qdrant, database or model API. Mutation-check rewrites — several suites have
been green for the wrong reasons.

**Guard code is a third standard of care.** Eval code is held above product code
because a defect there corrupts every measurement taken on it. Guard code is
neither: a defect there corrupts no measurement, and it can permit an act that
closes every open pull request. The guards are no longer in this repository.
They are two plugins, installed from `.claude/settings.json`:
[agent-guards](https://github.com/bgunyel/agent-guards) (the hooks, and the
`branch-hygiene` and `housekeeping` skills) and
[supply-chain-guards](https://github.com/bgunyel/supply-chain-guards) (the
`waiver-review` skill and the `supply-chain-guards` command). Their check suites
and mutation harnesses run in those repositories' CI, and a defect in a guard is
fixed there, with a check that fails without the fix. Until the move, the guards
and their suite were built here: their history is this repository's, up to
`clause-and-effect--v0.1.0`, and ADR 0008 records the move.

## Documentation

Six directories with different jobs; the distinction erodes easily
(`docs/design/README.md` draws the record-vs-current-state split in full, and
the line between `docs/design/` and `docs/research/`):

| directory | answers | dated? |
|---|---|---|
| `docs/dev-log/` | what happened in a session, and why | yes, **append-only** |
| `docs/lessons-learned/` | how a specific failure happened | yes, **append-only** |
| `docs/eval-reports/` | what the numbers were at a point in time | yes, **append-only** |
| `docs/design/` | how a mechanism works **today** | no, revised in place |
| `docs/adr/` | why a decision was taken, and what was rejected | no, superseded rather than revised |
| `docs/research/` | what is true **outside** this repository — a provider, a library, a spec | no, revised in place; claims carry their source |

`docs/todo.md` is the backlog; `docs/evaluation-plan.md` is what the framework
*should* become, not evidence about what exists. Append-only means old entries
are history — corrections go in the newest entry, never backwards.

One exception, and it is one part of one line. The session segment of a
`docs/dev-log/` entry's `# <date> · <session> — <rest>` heading may be corrected
in place when it contradicts the session the file is named for, because a label
that disagrees with its own file name misfiles the record rather than recording
anything. ADR 0003 decides it (#177), `CONTEXT.md`'s *history entry* carries the
term, and agent-guards' `append-only-docs-edit.sh` computes it — so the narrowness is checked
rather than remembered. Nothing else about an existing entry moves. A `Write` of
one is refused when it carries a `content` string, which is every Write the
harness sends; one whose `content` is not a string is judged as the Edit its
other fields describe, which #248 owns. `append-only-docs.sh` makes no exception
for it, because a
command's text cannot show what it would leave unchanged: the Bash spellings it
refuses on an entry — `sed -i`, `rm`, `mv`, `cp`, `tee`, `truncate` and a `>` —
it refuses for the correction too. That is a list and not a boundary: an
interpreter or another in-place editor, `perl -pi` or `python3 -c` among them,
is not refused at all, which is #246's to close.

`ls docs/` returns seven directories, not six. `docs/agents/` is the seventh and
is deliberately not in the table: it holds agent configuration — the issue
tracker's conventions, the triage label mapping, the domain glossary — rather
than documentation of the system, and is described under **Agent skills** below.
It is counted here so that the next reader does not have to wonder whether it
was forgotten.

`docs/research/` holds the output of a `wayfinder:research` ticket: a question
answered against primary sources, every claim attributed, and anything not
actually observed marked `[NEEDS OBSERVATION]` so a later session can grep the
file and get a checklist. It is outside the append-only guard deliberately —
clearing a marker *is* the point, and freezing the file would make the
checklist unworkable; git holds the history. What it must not become is a
second `docs/design/`: a research document describes something this repository
does not control, and stops before the decision it unblocks.
`docs/research/README.md` states the conventions.

**Dev-log voice.** Sessions are worked jointly by Bertan and an AI assistant.
Never write a bare "I": name the agent ("the assistant", "Bertan"). Passive is
correct for facts about the system; active with a named agent is required for
decisions, errors and corrections. Never use passive to soften an error. These
directories are public and are read by people evaluating the work.

**Rationale lives next to the code.** Module and class docstrings here carry the
measurement and the rejected alternative, not just the description. When changing
such code, update the reasoning with it — a stale docstring here is a defect, and
a claim without a number is a claim to re-measure.

## Working conventions

- Sequential `dev-NN` branches; merge into `main` by PR only, never commit to `main`.
- Deliver one reviewable step at a time on multi-part builds.
- A red suite mid-refactor is acceptable — verify against the recorded snapshot
  in the dev-log rather than insisting on green first.

## What an unattended agent may do to this repository

The rules are agent-guards':
[`docs/agent-rules.md`](https://github.com/bgunyel/agent-guards/blob/agent-guards--v0.2.1/docs/agent-rules.md)
holds the working policy, the boundary (what an agent may push, and what it may
do to a pull request or a release), where a worktree branch starts, the terms
those use, and what the hooks deliberately leave open. They are not restated
here, because two copies of one rule, one in prose and one in the hooks, drift.
Read them before working in this repository. Where they say *active dev
branch*, here it is the highest `dev-NN`.

What this repository adds:

- **Its values, in `.claude/agent-guards.json`**, which is a person's edit: the
  plugin refuses an agent writing it, creating it included.
  - `docs/dev-log/` is kind `dev-log`: append-only, entries named
    `devlog_YYYY-MM-DD_SESSION-NAME.md`, and the one edit allowed on an entry
    is the correction of its heading's session segment (ADR 0003, #177).
  - `docs/lessons-learned/` and `docs/eval-reports/` are append-only.
  - `docs/research/` and `docs/design/` are deliberately not protected: they
    are revised in place, and a research document's `[NEEDS OBSERVATION]`
    markers are cleared as the observation is made (#61).
  - pytest runs through the uv group `test`, Alembic through `migrations`.
- **Who pushes what.** `main` and `dev-NN` are Bertan's to push. `main` is also
  protected server-side by the `main-branch-protection` ruleset, which requires
  a pull request.
- **Why `dev-NN` rests on hooks and not on a ruleset.** An agent currently acts
  with Bertan's credentials, so no server-side rule can tell the two apart.
  That is a configuration choice and not a constraint: giving the agent its own
  actor would move the rule to a ruleset. Why it was not done, and what would
  have to be checked first, is in `docs/adr/0001-hooks-not-ruleset.md`.
- **The plugins come from the local copy of each marketplace.** Before a
  session after a release, run `claude plugin marketplace update agent-guards`
  and `claude plugin marketplace update supply-chain-guards`: an old copy can
  resolve an older agent-guards, and supply-chain-guards then does not load,
  though the install reported success.

Hooks see only the tools Claude Code runs, so Bertan's own terminal is not
subject to any of this.

## Agent skills

### Issue tracker

GitHub Issues on `bgunyel/clause-and-effect`, via the `gh` CLI. See
`docs/agents/issue-tracker.md`.

### Triage labels

The five canonical roles, each label string equal to its name. See
`docs/agents/triage-labels.md`.

### Domain docs

Single-context: `docs/adr/` holds the ADRs; `CONTEXT.md` holds the glossary. It
is written lazily — a term is added when a collision has actually been resolved
— so it stays short enough to read whole, and this line deliberately does not
enumerate it: the sentence that did named two terms of five and went stale
without saying so. It does not count the ADRs either, for the same reason and
on the same evidence — the clause that did said one, and #143 added a second in
the commit that cites this sentence's own lesson back at it. See
`docs/agents/domain.md`.
