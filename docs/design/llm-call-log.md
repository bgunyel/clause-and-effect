# The LLM call log

> **Status: the logical-call half is built and wired; the attempt half's socket
> is built and installed by the entry-point seam, which every entry point
> enters, and the enrichment sweep that completes its rows runs at each exit.**
> As of 2026-12-01:
>
> | | |
> |---|---|
> | **Built** | the engines and the `DB_URL` gate (`src/call_log/engine.py`), the three tables at the map's column set (`src/call_log/models/`), Alembic and four revisions (`alembic.ini`, `migrations/`), the repository layer (`src/call_log/repos/`), the analysis over it (`src/log_analysis/`) with the descriptive acceptance reads (`reads.py`) and the pin read, positive control, acceptable set and failure rate against difficulty (`pin_read.py`), the pinned case text (`src/eval/pinned.py`), the contexts and the recorder (`src/call_log/capture/`), the async `llm_call()` wrapper (`src/call_log/call.py`), wired at all five judge stages, and its sync twin `llm_call_sync()` (#434), wired at the product path's one call (`Generator.generate()`, `stage='generate'`), the socket patch and its wire readers (`src/call_log/capture/socket_patch.py`, `response.py`, #432), tested over `httpx.MockTransport`, and the entry-point seam (`src/call_log/run.py`, #433) that installs it, finishes the run with `llm_run.seam_*` and logs the exit report, entered by all 27 entry points under `src/` and `scripts/`; case attribution (`with_case`, at all 15 judge and probe stage call sites, held by a scoped AST test) and the deadline declaration (`deadline_in_force`, declared by two coroutine wrappers — `without_deadline` at the root of all 11 judged entry points, and `with_deadline`, which imposes the bound too, at each of the 5 outer deadlines in scope — held by the same test), each with a register of judge calls that forgot it and an exit-report line (#435); the enrichment sweep (`src/call_log/sweep.py`, #436), one pass at every seam's normal exit and as the standalone command `src/scripts/enrichment_sweep.py`, tested over `httpx.MockTransport` and run once against a throwaway Postgres 17; no seamed run has yet been observed live, and no live row has been swept (*Known gaps*) |
> | **Applied** | two revisions of four, `f5c1763874f3` and `6c0e1d2a9b47`, are live on the Supabase instance. The other two are **not applied**: `9e4a467c0d21` (#467, the pending index's header arm) and `b7d3e1a5c942` (#520, its 200), written 2026-12-23. Until both are, the sweep's widened query is correct on the live table, but its `WHERE` no longer implies the live index's predicate. The planner can still use that index, for the body-id arm alone: on a throwaway Postgres 17.4, empty table, the query as of #520 read `pending_enrichment` as a `BitmapOr` of `ix_llm_attempt_pending_enrichment` and `ix_llm_attempt_generation_id` (`generation_id IS NULL`), the whole rule rechecked in `Filter`, with `enable_seqscan` on and off; `newest_pending` read a `Seq Scan` with it on and the same `BitmapOr` with it off. `9e4a467c0d21`'s predicate alone gave the same plans (footer, 2026-12-23). Supabase's major version was not checked. Either plan reads in proportion to the table, not to pending rows: the `Seq Scan` reads every row, and the `BitmapOr`'s second arm reads every row with no body id, on every server and stamped or not. That is the cost of the window between merging a predicate change and applying its revision, and the case for applying it with the merge. The two live revisions hold three tables at the map's column set. **0 rows in all three when last counted**, 2026-11-30, after the second revision's apply, its `alembic check` and a read-only `EXPLAIN` (#431). That is a snapshot: every probe deleted its own rows, but a judged run with `DB_URL` set should now write `llm_run` and `llm_call` rows that nothing deletes — reasoned from the code, not yet observed live (*Known gaps*) |
>
> So the document is part description and part specification, and the two are
> marked: a section describing code that exists names the file. Where the build
> contradicted the design the design has been corrected in place, with the
> correction marked and dated — this directory's documents are current state,
> not history, and the history is in git. Two such corrections and six
> deliberate departures are collected under [*What the build
> changed*](#what-the-build-changed).
>
> Statements marked **measured** are observations with numbers attached.
> Everything else is a decision or the argument for one.

---

## What this is for

**Which server answered a model call is not recorded anywhere, and it decides
the result.**

That sentence is the whole justification, and it was established on 2026-08-25
rather than assumed. Investigating why MiniMax M3 had started failing the
structured-output channel it was assigned on 6/6 evidence produced this:

| run | MiniMax score | upstream provider |
|---|---|---|
| 2026-08-23 `162138`, function_calling | **6/6** | **Venice** ×6 |
| 2026-08-23 `165801`, function_calling | **2/6** | **Parasail** ×5, Venice ×1 |
| 2026-08-23 `181319`, json_schema | **6/6** | **CoreWeave** ×6 |
| 2026-08-25 reasoning-channel | **0/2**, both channels | **Parasail** ×4 |

OpenRouter routes one model id to whichever upstream provider it picks, and the
providers differ in what they can actually do. For `minimax/minimax-m3`, from
OpenRouter's own endpoint listing (**measured**, `/api/v1/models/.../endpoints`):

| provider | `tools` | `response_format` | `structured_outputs` |
|---|---|---|---|
| Venice | ✅ | ❌ | ❌ |
| CoreWeave | ❌ | ✅ | ✅ |
| Parasail | ✅ | ✅ | ✅ |

Every MiniMax success on record came from Venice (tools) or CoreWeave
(`response_format`); every failure came from Parasail, which advertises both and
delivers neither. And OpenRouter reaches the working providers **by falling
back** — the routing chain for one 2026-08-23 call reads `Parasail:429 →
Venice:200`. The panel's structured-output channel for MiniMax was therefore
chosen on evidence produced by a rate limiter.

This generalises past MiniMax. Within a single four-minute run on 2026-08-25,
with the provider read back afterwards from the generation endpoint:

- DeepSeek V4 Pro was served by **Alibaba**, **Sail Research** and **Together**
- Qwen 3.8-27B by **AkashML**, **Phala** and **Io Net**, having also been served
  by **Reka** the day before, with **CoreWeave**, **Venice** and **Parasail**
  refusing at various points
- Qwen 3.8-2.4T by **DeepInfra**, **SiliconFlow** and **Modal**

`llm_config.py` states that every panelist runs identical settings so that a
disagreement between two of them is a disagreement *about the case*. That
premise is broken one layer below the configuration: the same panelist is not
the same server from one call to the next, and until 2026-08-25 nothing recorded
which one it was.

A second finding of the same shape sits alongside it. DeepSeek V4 Pro's clean
zero in the 2026-08-25 reasoning-token sample — one of the two observations that
produced the `INTERMITTENT` verdict — was the call **Together** served; its 2663
reasoning tokens on the other case came from **Sail Research**. A model
compared against itself was two different machines.

**So the log exists to make a call attributable.** Not to reproduce it — that is
a different and probably unreachable goal — but to answer, months later and
without a login to anyone's console, *which server answered, under what routing
constraint, at what price, and did it fall back to get there.*

**What counts as good enough is pre-registered elsewhere, and is not restated
here.** The tolerance a provider cell must clear, the n behind it, the six
pre-registration rules, the frozen case draw, the attribution invariants that run
before any reproduction, and the meaning of each outcome — including the
disconfirming one — are fixed in
[`docs/eval-reports/2026-09-05-provider-acceptance-pre-registration.md`](../eval-reports/2026-09-05-provider-acceptance-pre-registration.md),
written before the log held a single provider-attributed row. **This document
cites that entry and never repeats its numerals.** A threshold copied into a file
that is revised in place is a threshold that drifts, and `docs/design/` is the
copy that can be edited; the report is append-only, and it grows by dated appends
of two kinds — amendments, which owe an old value, and registrations, which have
none — under the shared timing rule that entry's own
[§The two kinds of append](../eval-reports/2026-09-05-provider-acceptance-pre-registration.md#the-two-kinds-of-append)
states and this document does not restate.

The MiniMax table above has a second job under that registration: reproducing it
from the log's own rows — in rank and direction, on terms the entry fixes — is the
**positive control** for provider attribution. It is prospective: the read is
built, and no acquisition for it to run over is on record.

### A second reason arrived on 2026-08-26

The design started as a provider-attribution problem. Measuring it turned up a
larger one: **most of what a failing call costs is currently invisible, and the
reported cost of such a call can be a third of the truth.** That is
[the retry finding](#what-each-layer-can-see) below, and it is why the log has
two levels rather than one.

### What made this urgent rather than merely desirable

Every fact in the first section was recovered by hand, after the fact, from
OpenRouter's web console and its generation endpoint, using generation ids that
only existed because they were added to `CallRecord` the same morning. The three
2026-08-23 panel reports carry **no generation ids at all**, so the provider that
served them was recoverable only by cost-matching console rows against report
totals — which worked (Venice ×6 sums to $0.008409 against the report's
$0.008409; CoreWeave ×6 to $0.002413 against $0.002412) but is not a method
anyone should have to use twice.

### The generation id is the only key, and nothing hands it back

**This is the reason the log has to exist rather than merely being useful, and
it is a fact about OpenRouter's API rather than an inference from our
experience.** Established 2026-08-26 by Bertan, from OpenRouter's own
documentation:

> The `/generation` and `/generation/content` endpoints only fetch a **single
> generation by its id** — there's no documented endpoint that lists or
> enumerates generation IDs within a date range.
>
> The closest thing for date-range querying is the Activity API
> (`GET /activity`), which returns **aggregated usage stats per day and
> endpoint** over a date range, but it does not return individual generation
> IDs. Individual generation records with IDs are otherwise viewable in the
> **Logs page in the dashboard**, not via a listing API.

The consequence is sharper than "the data is inconvenient to reach". **A
generation whose id we did not capture at call time is unreachable by API,
permanently.** Not slow to find — unreachable. The only lookup takes the id as
input, so there is no query that starts from a time, a model, a case or a run
and arrives at a generation. Nothing recovers an id that was never written down.

Three things follow, and each of them is load-bearing for a decision below.

**The capture must happen at call time or not at all.** There is no sweep that
could go back and collect what was missed, which is why the enrichment pass is
described as *completing* rows rather than *finding* them, and why an
`llm_attempt` row is written the moment the socket sees a response rather than
after the call resolves.

**`/api/v1/activity` cannot substitute for it on two independent counts.** It is
aggregated per day and endpoint, so it could not attribute a call to a case or a
panelist even if we could read it; and we cannot — it returns `403 — Only
management keys can fetch activity for an account`. Either failure alone would
be enough.

**The dashboard is not a fallback.** It is the one place individual records with
ids appear, and it is a web page: manual, unqueryable, unjoinable to a case id,
and subject to whatever retention OpenRouter chooses. The cost-matching
described above is what depending on it looks like in practice.

This compounds with [the retry finding](#a-callback-handler-cannot-see-the-retries)
in a way worth stating plainly. The attempts a retry swallowed produce real,
billed generations whose ids **no layer above the socket ever sees**. Under this
API those generations are not merely unaccounted — they are unreachable by any
means except scrolling a dashboard, with nothing to match them against. Every
one of them is money spent that no query will ever be able to name. That is what
`llm_attempt` is for.

---

## What each layer can see

**This section is what forces the mechanism's shape, and every claim in it was
measured rather than read off library source.** That distinction is not
pedantry: on 2026-08-25 the assistant asserted twice, from reading
`langchain_openrouter/chat_models.py:870`, that the served provider was available
on the returned message. It is not. The correction cost a session, and the rule
it produced is that a claim about a layer's behaviour is worth nothing until the
layer has been observed doing it.

Measurements below are from `scripts/probe_retry_visibility.py`, run 2026-08-26,
and from the 2026-08-25 probes named inline.

### There are four layers, and they see different things

| layer | sees | misses |
|---|---|---|
| the call site (`await llm.ainvoke(...)`) | the value, the last generation's id and cost, its own wall clock | every retried attempt |
| a LangChain callback handler | the same, plus the *outer* `.with_retry` attempts | every retry beneath it — **measured** |
| the HTTP socket | **every** upstream request: id, cost, tokens, **and the served provider** | which logical call it belonged to |
| `/api/v1/generation` | the routing chain, native finish reason, upstream latency | nothing, but only after **7–14 seconds** (five observations) |

### The served provider does not reach the message, but it is on the wire

`langchain_openrouter/chat_models.py:870` assigns
`message.response_metadata["provider"]`, and reading that line is what produced
the wrong claim. **Measured on the real judge path** (`build_structured_llm` with
`_A2Claims`, DeepSeek V4 Flash, function calling):

```
response_metadata keys: ['cost', 'cost_details', 'created', 'finish_reason',
                         'id', 'logprobs', 'model_name', 'model_provider', 'object']
provider -> None
```

The same call's raw HTTP response body, taken directly from
`/api/v1/chat/completions`:

```
top-level keys: ['choices', 'created', 'id', 'model', 'object', 'provider',
                 'service_tier', 'system_fingerprint', 'usage']
provider field: Morph
```

OpenRouter sends it and the client loses it. `_create_chat_result` calls
`response.model_dump(by_alias=True)` on the SDK response object; declared fields
such as `system_fingerprint` survive that dump and `provider` does not.

**This is the field the whole log was commissioned to record, and it is free at
the socket.** Confirmed again 2026-08-26: all ten requests the retry probe
forwarded carried `provider: Relace` in the body, retried attempts included.
Capturing at the HTTP layer therefore gets the served provider *immediately*,
with no enrichment lag — which demotes the two-phase sweep from essential to
supplementary.

### A callback handler cannot see the retries

This was proposed as the mechanism on 2026-08-26 and **the measurement killed
it**, which is why it is recorded here rather than quietly dropped.

The probe forwards each request to OpenRouter for real, records the response,
and only then replaces it with a 500 — so every attempt is a genuine, billed
generation. A synthetic failure that never leaves the machine would have made
the undercount unmeasurable by construction.

| scenario | upstream requests | callback runs | generations the caller can name | cost unaccounted |
|---|---|---|---|---|
| async, fails twice then succeeds | 3 | **1** | 1 | **$0.00003026 of $0.00004551 — 67%** |
| async, fails throughout (capped at 6) | 6 | 3 | **0** | **100%** |
| sync, clean first call | 1 | 1 | 1 | 0 |

The interleaved timeline is what settles *which* layer retried, and totals alone
could not have:

```
 0.00s  callback  chat_model_start run=…fa94b0db
 1.17s  wire      #1 gen-…X0lYRN3z  200 -> replaced with 500
 3.52s  wire      #2 gen-…JbnGFyiv  200 -> replaced with 500
 7.44s  wire      #3 gen-…wcoEo3zz  200 -> replaced with 500
11.03s  wire      #4 gen-…UYhmTo61  200 -> replaced with 500
14.48s  wire      #5 gen-…tYQ9lomA  200 -> replaced with 500
21.57s  wire      #6 gen-…hwAc8WXw  200 -> replaced with 500
26.14s  callback  llm_error run=…fa94b0db
27.61s  callback  chat_model_start run=…5a6a54f1     ← outer retry, 0 requests
29.71s  callback  chat_model_start run=…01ce04eb     ← outer retry, 0 requests
```

**All six requests happened inside the first callback run.** LangChain's outer
`.with_retry(stop_after_attempt=3)` is visible to a handler — three runs, three
errors — and everything beneath it is not. A handler sees one `llm_end` carrying
the last generation's id and cost, which is precisely what the call site already
has.

### `max_retries` is not a retry count

`chat_models.py:457-466` converts `max_retries` into a *time budget*:

```python
if self.max_retries > 0:
    client_kwargs["retry_config"] = RetryConfig(
        strategy="backoff",
        backoff=BackoffStrategy(initial_interval=500, max_interval=60000,
                                exponent=1.5,
                                max_elapsed_time=self.max_retries * 150_000),
        retry_connection_errors=True)
```

`max_retries` defaults to **2**, and nothing in `ai_common.get_llm` overrides it,
so every panelist retries with exponential backoff **for up to 300 seconds, with
no limit on the number of attempts**. The probe's own cap stopped scenario 2 at
six requests in 26 seconds; the layer itself was nowhere near finished.

Multiplied by the outer `.with_retry(3)`, one logical judge call has a
**fifteen-minute worst case and an unbounded number of billed generations**.
This is the mechanism behind an already-recorded symptom: GLM 5.3 was dropped
from the roster for timing out at 120s per case after the panel had once sat for
19 minutes, and `todo.md` separately notes that `ChatOpenRouter` is built with no
timeout. A 300-second retry budget with no deadline above it is how both happen.

`llm_config` carries `max_llm_retries: 3`, but `get_llm` accepts no such
argument and `build_structured_llm` does not pass it. **It is dead config** and is not
the layer described here.

### The generation record is not readable immediately

**Measured 2026-08-25** — three calls, polling `/api/v1/generation` every 100 ms
from the moment `ainvoke` returned:

```
call 1: readable after 9321ms (24 attempts)   chain: OpenInference:200
call 2: readable after 9735ms (27 attempts)   chain: Inceptron:200
call 3: readable after 8044ms (22 attempts)   chain: DeepInfra:200
```

**Observed twice more since**, n=1 each: first 200 at 6.84 s on 2026-09-05
(`docs/eval-reports/2026-09-05-openrouter-body-observations/generation_window.json`)
and at 13.84 s on 2026-12-01, polling every ~1.6 s (#436's build-time check,
recorded on the ticket). Five observations, 6.84 s to 13.84 s, and nothing
about the tail.

OpenRouter writes the generation record asynchronously. For seconds after a
response arrives — 6.84 to 13.84 in the five observations — **the data does
not exist**. For scale: DeepSeek V4
Flash, the fastest panelist, answers a real A2 prompt in about 7 seconds.

Since the socket now supplies the provider, the cost and the id directly, this
lag no longer gates anything the log needs to be useful. It gates only the
routing chain, the native finish reason and the upstream latency.

---

## The shape of the mechanism

### Two capture points, and no callback handler

**Decision — Bertan, 2026-08-26: capture at both levels.**

| what | where it is written | what it records |
|---|---|---|
| the **logical call** | a thin `llm_call()` wrapper at each call site | which case, which stage, which model and channel, what the caller ended up holding, how long it took |
| the **upstream attempts** | a patch on `httpx`'s send methods | every request that actually reached OpenRouter: generation id, served provider, cost, tokens, status |

A LangChain callback handler is **considered and rejected**, on the measurement
above: it sees no more than the call site does about attempts, so it would add a
third integration point and buy nothing. Recorded rather than omitted, because
without the measurement it is the obvious design and someone will propose it
again.

The two levels are not redundant. The wrapper knows *why* a call was made and
nothing about what it cost; the socket knows exactly what it cost and nothing
about why. Neither can be derived from the other.

### Context reaches the socket through a `contextvar`

The socket sees an HTTP request with no idea which case or stage produced it.
The wrapper sets a `contextvars.ContextVar` holding the run id, the call id, the
stage and the case id; the patch reads it when a request passes.

`contextvars` are the right primitive rather than a convenience: each asyncio
task gets its own copy of the context at creation, so eight panelists running
concurrently each see their own call id with no locking and no leakage between
them. The same mechanism works unchanged on the synchronous product path.

**An attempt row with a null call id is a feature, not a gap.** It means a
request was made outside any wrapper — which is exactly the bypass that trap 8
worries about — or inside one whose own set-up failed (#491, §*Failure policy*),
and this way the log reports it instead of missing it.

### The case is named by whoever iterates the inputs — `with_case`

Built in `src/call_log/capture/context.py` (#435), on the decisions of
[#21](https://github.com/bgunyel/clause-and-effect/issues/21). The stage
functions take a question and an answer, not a case id, so the case reaches
`llm_call()` through a contextvar that the caller sets and the wrapper reads.
Until #435 nothing outside the tests set it, and every judge row would have
had a null `case_id` — the same row a product call writes, because the product
path has no case.

**`with_case(case_id, coro)` wraps a coroutine, not a block, and it is the
only shape.** A coroutine does not snapshot the context when it is created; the
Task `asyncio.gather` wraps it in copies whatever is current *then*. Measured on
#21, two cases each: a `with` around the comprehension element sets nothing
(`[('c1', None), ('c2', None)]`), and one `with` around the gather stamps every
case with the first's id (`[('c1', 'c1'), ('c2', 'c1')]`) — silently wrong.
`with_case` sets the case inside the coroutine it returns, so it lands in
whichever Task runs it (`[('c1', 'c1'), ('c2', 'c2')]`). It is used at all
fifteen in-scope sites, including `judge.probe_case`'s three, where a per-case
Task already exists; nesting sets the same value, and one shape keeps the
static test one clause. `tests/test_db_socket.py` gathers eight wrapped calls
through the installed socket and finds eight `case_id`s, eight `call_id`s, and
each call's attempts at `seq` 1 and 2.

**An input that is not a golden case is `synthetic:<name>`.** The four probes
that call a stage on hand-written inputs name them `synthetic:a1_adversarial_3`
and the like — the probe's name and the 1-based index its own `PROBE n` /
`EXAMPLE n` label uses. Golden ids mint as `gdpr_art{n}_case{i}`
(`src/eval/dataset.py`), so whether a `case_id` resolves in the golden set is
decidable from the string, and the rule has no exception: whoever iterates
inputs names them.

**The static net is `tests/test_case_attribution.py`, scoped to `src/eval/`
and `scripts/`.** It derives the stage entry points — the module-level
functions whose own body calls `stage_call` — rather than listing them, and the
derivation is non-transitive, so `stage_a_twocall.decompose` and
`judge.probe_case` are callers, not entry points. Every call to an entry point
must be the coroutine argument of a `with_case` call — the second positional,
or `coro=`. Names are resolved to their defining module through imports,
aliases, relative imports, module-level aliases and star imports, and then
*transitively* through any module that re-exports them, reading every module
under `src/` and `scripts/` rather than only the rule's scope; so
`stage_a.decompose` and `stage_a_twocall.decompose` are told apart, and a probe
that takes `adjudicate` through `judge.py` or `llm_call` through the judge's
adapter is seen (#435 review round 1). The scope is read from disk, not the git
index, so a probe not yet staged is governed. A third clause — nothing in scope calls `llm_call` or
`llm_call_sync` except `src/eval/sufficiency/llm.py` — is the premise under
which the derivation, which keys on `stage_call`, is exhaustive. Because
the derivation reads all of `src/` and `scripts/`, what it cannot name is
refused across all of them, not only the scope: a `stage_call` call outside
a module-level function's own body, and `stage_call` named other than as a
callee, such as `stage_call.__call__(...)` or `partial(stage_call, ...)`.
Outside the scope, a stage that reaches `stage_call` by a computed name,
such as `getattr(llm, "stage_call")`, stays open: the lookup rules of clause
4 would refuse benign uses there. The scope
names the directories the rule governs; it is not an exemption list, and the
stage tests under `tests/`, which call stages against fakes, are outside it.
Mutation-checked by unwrapping one site, which turns it red.

**The backstop is in `stage_call`.** Every judge stage reaches the log through
it and the product path never does, so `current_case() is None` there means
exactly *a case was judged without being named*. Every judge call is
counted in `UNATTRIBUTED`, a register beside the contextvar, and so is every
call made with no case, by stage. The first unnamed call of a stage is also
logged as a WARNING. The entry-point seam prints the register's line at exit:
how many of how many judge calls named no case, or that every one did, or
that no judge call was made, so that a product run does not read as checked.
The outer deadline has the same backstop beside it, `UNDECLARED_DEADLINES`
(*The deadline in force on `llm_call`*). `with_case` is a plain function that
returns a coroutine, and it refuses anything that is not a coroutine with
`TypeError` *at the call*: a Task copied its context when it was created, so a
case set afterwards would not reach it, and a refusal raised only on await
would become a list element under `gather(..., return_exceptions=True)` while
the Task ran on. A coroutine already handed to `create_task` is still a
coroutine and cannot be told apart; its Task's rows read a null `case_id`,
which the register counts. It is not a
widened `WriteLedger`: the ledger says whether the rows landed, this says
whether they say what they claim. Keying on stage collapses sites — seven in
scope call `tag_claims` — which is accepted, because the static test names the site.

### One wrapper, at every call site

`src/call_log/call.py`. The five judge stages used to repeat the same two lines —
`build_judge_llm(...)` followed by
`require_response(await llm.ainvoke(prompt), stage=...)`. The wrapper replaces
both: it sets the context, invokes, times the invocation, writes the row, and
returns the response.

**Scope is every LLM call, not only the judge's** — Bertan, 2026-08-26. That is
why the wrapper does not live in `src/eval/sufficiency/`, which is where it was
first built. On 2026-08-26 it moved to `src/llm/`, a tier beside `config.py`
that both halves of the project can reach, together with everything else in that
module that encoded a fact about LangChain and OpenRouter rather than about the
judge: `build_structured_llm` (renamed — nothing about it judges),
`StructuredPayload`, `payload_from_tool_call`, `sum_costs`, `CallRecord`,
`LlmResponse`, and the classification of the three statuses.
`src/eval/sufficiency/llm.py` is now an adapter holding the judge's vocabulary:
`JudgeResponseError`, `StageResponse`, and the `stage=` labels.

On 2026-12-23 the wrapper moved once more, into the log itself (#588): what
invokes, times, logs and unwraps a call is `src/call_log/call.py`, with
`StructuredPayload`, the shape it unwraps. What builds a model stayed in
`src/llm/`.

**Sequencing, and it is not the obvious one** — Bertan, 2026-08-26. Promoting
code after it works is usually cheaper than promoting it during, but the socket
patch reads the contextvar and imports from wherever the wrapper lands, so
lifting afterwards would mean touching the patch too. The lift went first.

The product path is **synchronous**: `generator.py` calls `.invoke()`, and
`ComplianceAgent.ask()` is a sync method. So the wrapper has two entry points,
`llm_call()` and `llm_call_sync()` (`src/call_log/call.py`, #434), sharing one
recording path — `recorder.build_call_row` for the row, and
`recorder.record_call_sync` for the sync one's write. The two bodies differ only
by `await` and the names it forces — `ainvoke` against `invoke`, `record_call`
against `record_call_sync`, an `async def` against a `def` — and are written
out twice as the repositories are: a shared body
would need a generator driven by two trampolines, or the sync path running the
async one under `asyncio.run`, which a caller already inside a loop cannot do
and which would hide the socket's sync-client branch behind an async wrapper it
never sees in production. `llm_call_sync()` returns what the call returned and
raises what it raised — the same objects, which its tests check by identity —
and its row's `seam_matched`, `outer_deadline_declared` and `request_timeouts`
are written by the same builder as the async path's.

Its one call site was blocked on a decision until 2026-09-05. Before #434
`generator.py` made **two** billed model calls per product answer — a plain
`invoke` and a structured one — and discarded the second one's result, so wiring
the wrapper there would have logged a call that should not exist. **Decision —
Bertan, 2026-09-05** ([#8](https://github.com/bgunyel/clause-and-effect/issues/8)):
finish the migration rather than revert it. Since #434 `generator.py` holds
**one** invocation, the structured one, built with `build_structured_llm` so
that `include_raw=True` survives, and that is the call `llm_call_sync()` wraps,
with `stage='generate'` and a null `case_id`. The free-text call, the regex
citation extractor and the `content_blocks[-1]` read went with it, and the
prompt's `"Citations:"` instruction was dropped in favour of the schema's
`citations` field. `tests/test_generator.py` asserts the one wrapped call and
nothing else about the generator, per the asymmetry of standards.

`main_dev.py` is **not** a call site the wrapper should reach. Its
`llm.invoke("Give me information about Ankara.")` is a scratch smoke call in a
living development file and is deliberately left unwrapped, so once the socket
patch exists **every development run is expected to write an `llm_attempt` row
with a null `call_id`**. That is the nullable `call_id` doing its job, not a
bypass to close.

The socket patch needs no such split — it wraps both `httpx.AsyncClient.send`
and `httpx.Client.send`.

**Failure paths are logged too, and that is most of the point.** A call that
raised `JudgeResponseError` was still made, still billed, and still exists at the
provider under an id — and on the evidence of 2026-08-25 it is disproportionately
likely to be the interesting one. The exception already carries a `CallRecord`
for exactly this reason.

### The timed region excludes the write

The measurement the eval cares about is the model's latency, so the timer
brackets the bare invocation and stops before the call row is written; the
socket's attempt writes, which fall inside it, are taken back out (below). A run's wall
clock does include the writes; the per-call latency column does not. This was
Bertan's correction on 2025-08-25 and it survives the redesign unchanged.

**The socket's attempt writes are inside the timer, and are taken back out**
([#432](https://github.com/bgunyel/clause-and-effect/issues/432)). The socket
writes each attempt row inline, inside the caller's `ainvoke`, so the time
from a response (or a raise) to the end of its row — the row built, the run
opened, the row written — elapses while `llm_call()`'s timer runs. The socket
adds that time to the call's `CallTally.write_seconds`, and the recorder
subtracts it from `call_seconds`. Attempts within a call are sequential, so the
sum does not overlap. What stays inside is the socket's work *before* each send,
which parses the request body: 0.02 ms median for a 615-byte body and 0.10 ms
with a 60 KB prompt (measured 2026-11-30).

The write is also inside any **outer deadline**, and that is not taken back out.
The trade has two cases. A deadline that fires *during an attempt write*
cancels it: the row is counted as lost, and the caller sees `TimeoutError` for
a request that was answered and billed. A deadline that fires *during the
request* reaches the socket as `CancelledError`, and the socket awaits the row
(the run opened, the row written) before it re-raises. Nothing in the socket
bounds that wait. What ends a stalled write is the engine's own connect,
statement and pool timeouts (decision 20), so the caller's `TimeoutError`
arrives a whole write after its deadline. `llm_call()` already does the same
for the call row, awaiting its record before its bare `raise`, so the socket
adds a second write to a trade decision 9 took. Bounding the write would cancel
it and lose the row. The alternative, moving the write off the request's path,
is the queue the next paragraph rejects. The trade is put to Bertan on #432's
pull request.

**Writes are awaited inline, on both paths** — Bertan, 2026-08-26. A remote
insert of tens of milliseconds against a call that takes seconds is noise, it is
outside the timer, and the alternative — a background queue — has a failure mode
of losing rows at exit, which is the one thing an audit log may not do.

For reference, **measured 2026-08-25**, 300 single-row commits against a *local*
SQLite file with a realistic 19-column row:

| mode | median | p95 | max |
|---|---|---|---|
| default journal, `synchronous=FULL` | 3.226 ms | 6.128 ms | 19.167 ms |
| WAL, `synchronous=NORMAL` | **0.012 ms** | 0.022 ms | 0.050 ms |

**That measurement does not describe the chosen storage.** It is kept as the
shape of the argument.

**The remote figure, measured 2026-08-26** once the engine existed, from this
machine against `aws-0-eu-central-2`. It is four orders of magnitude larger than
the SQLite row, and **how the time is spent turns out to matter more than the
network**:

| | | |
|---|---|---|
| one statement, connection already open | 47 ms | 1 round trip |
| checkout + statement, implicit `BEGIN`/`ROLLBACK` | 141 ms | 3 round trips |
| checkout + statement, `AUTOCOMMIT` | 48 ms | 1 round trip |
| checkout + statement, `AUTOCOMMIT` + pre-ping | 202 ms | ~4 round trips |

The conclusion for *this* section is unchanged — tens of milliseconds against a
call that takes seconds, outside the timer, awaited inline. The consequence for
the repositories is that **a single-row write wrapped in an implicit transaction
costs three round trips for one statement**, so a repository writing one row runs
in `AUTOCOMMIT`.

Those figures are `SELECT 1` and a two-column `UPDATE`. **Repeated once the
repositories existed**, against the real 23-column `llm_call` row with its JSONB
and its NUMERIC — 20 samples, median:

| | |
|---|---|
| connection already open, no checkout | 46.8 ms |
| checkout + insert, `pool_pre_ping=False` | 47.7 ms |
| checkout + insert, `pool_pre_ping=True` | 91.1 ms |

Two things follow, and the second corrects a number this document previously
carried. **The row shape costs nothing** — the real insert takes the same 47 ms
as `SELECT 1`, so this is round trips and not payload, and no amount of trimming
what is stored will make it faster. **The checkout costs nothing either;
`pool_pre_ping` is the whole of it**, at 43.4 ms per write, about 6.5 seconds
over a 150-call run. That is a quarter of the 23 seconds estimated from the
`SELECT 1` figure, and it is the number the open `pool_pre_ping` decision should
be taken on.

**The pool under eight concurrent panelists is still unmeasured.** Every figure
here is single-threaded.

### The socket patch, and what it costs

**Decision — Bertan, 2026-08-26: patch `httpx` in this repository.** Extending
`ai_common.get_llm` to accept a pre-built `http_client` with an event hook is the
cleaner integration and remains open for later; it is not a prerequisite.

The cost is stated rather than glossed. A process-wide patch of
`httpx.AsyncClient.send` / `httpx.Client.send` is a monkey-patch: it is
sensitive to httpx's internals, it affects every HTTP client in the process
rather than only the model ones, and a library upgrade can break it silently.
Five things contain that:

1. It is installed only by an explicit call, `socket_patch.install()`, never on
   import, and at most once: the installer looks for its own mark on the method
   it would wrap, so two installs leave one wrapping. The one caller is to be
   the entry-point seam ([#433](https://github.com/bgunyel/clause-and-effect/issues/433),
   §*The entry-point seam*), and only when the log is enabled. It never
   uninstalls.
2. **It selects on exact host and path, and passes everything else on
   unchanged.** The table has one row, `openrouter.ai` +
   `/api/v1/chat/completions`, with the host matched by `url.host` equality and
   not by a substring or a path suffix
   ([#15](https://github.com/bgunyel/clause-and-effect/issues/15),
   [#14](https://github.com/bgunyel/clause-and-effect/issues/14)). An unmatched
   request is not altered, only counted. The table applies only to what reaches
   the patch, and that is decided first, by **distribution**: `openai` 3.8.0 and
   `anthropic` 1.3.0 import `httpx2` 2.12.0, while `openrouter` 0.11.46 and
   `groq` import plain `httpx` 0.28.1 (measured 2026-09-05, #15). Re-measured
   2026-11-30 at `openai` 3.27.0, `anthropic` 1.12.1, `httpx2` 2.13.1, `groq`
   0.37.1: the versions moved and the split did not. So a plain-`httpx` patch
   never sees the first two, whatever path they call. Patching both
   distributions was rejected: every request it would see there is unmatched,
   so it adds a second breakage surface to buy a counter. What would break the
   reach silently is a lock that moves `openrouter` onto `httpx2`, and
   `tests/test_db_socket.py`'s module-identity test goes red on the first
   `make test` against that lock. `make upgrade-safe` runs no tests, and no
   workflow under `.github/workflows/` runs pytest, so the red is only as early
   as someone runs the suite on the branch that moved the lock.
3. **A matched request is not passed on unchanged: it is mutated.** The socket
   adds `X-OpenRouter-Metadata: enabled` to an OpenRouter completion that carries
   neither that header nor the legacy `X-OpenRouter-Experimental-Metadata`, and
   it never overwrites one a caller set
   ([#14](https://github.com/bgunyel/clause-and-effect/issues/14),
   [#34](https://github.com/bgunyel/clause-and-effect/issues/34)). Mutation has a
   predicate of its own, `mutate(r) ⟺ capture(r) ∧ openrouter(r)`. It is kept
   apart from the capture predicate because the two fail in opposite
   directions: capture fails open, so under-capture is silent, and mutation
   fails closed, so a stray header would shape traffic. With today's one-row
   table the two select the same requests. **The patch is therefore not
   read-only**, but what it writes is bounded by what it captures, so a request
   it does not capture is never changed. Because the header is written into the
   caller's own `Request`, the patch also marks that it wrote it, in
   `request.extensions`: the `openrouter` SDK retries by sending the same
   `Request` object again, and without the mark the retry would find the header
   and record it as `caller_enabled` rather than `injected`.
4. `scripts/probe_wire_params.py` already establishes the same technique in this
   repository, for the same reason — *the socket is the last point the request is
   ours* — so this is an existing pattern rather than a new one.
5. **It is inert while the log is disabled.** Each request first asks
   `engine.is_enabled()`, the gate `llm_call()` asks, and when it is false the
   request goes to the original `send` exactly as the caller made it: nothing
   counted, no header added, no row, and no run built, since building one runs
   git. The seam installs the patch only when the log is enabled, too; this
   gate does not depend on it.

The socket's writers open the run before their first row, as the recorder does
before its first call row. A process whose every request bypasses the wrapper
therefore still has an `llm_run` row for the bypass read to join to, and so do
a call's attempts, which are written before the recorder runs.

The header condition is recorded per row — `llm_call.seam_matched`,
`llm_attempt.metadata_header` — and a comparison across conditions reads it
from those columns, never from a date. Judged runs before the socket shipped
have no attempt rows and are headerless by construction; that date bounds the
log, not the condition.

### The entry-point seam

**Built in `src/call_log/run.py`** (#433, decided on #12): `async with
call_log_run()` in an entry point that runs `asyncio.run`, `with
call_log_run_sync()` in one that does not. It owns the run's lifecycle — a
fresh run at entry, the finish at a normal exit — the patch install, the exit
sweep's hook and the exit report. It does **not** open the run *row*: that is
still written at the run's first write, a call row or an attempt row, so a
process that writes nothing leaves no row. So `llm_run.started_at` is when the
first row was built, not when the seam was entered, and
`finished_at - started_at` runs from the first model write to the normal exit;
whatever `main()` did before it — loading data, the warm-up — is outside it.
Stamping it at entry instead was considered and not done (#450 review round
2): it would give the column two meanings, one on each side of the change.
Every heavy import in it is deferred, so importing it costs the
standard library.

**Entry points import it through `src/call_log_run.py`** (#588), which calls
`setup_logging()` and then enters the log's seam. Logging is the exit report's
only channel, and configuring it is the application's to do, not the log's.

- **Enter.** When the depth goes from 0 to 1,
  `reset_run()` and `reset_ledger()`, so a second lifecycle in one process
  starts fresh, and the gate `is_enabled()` is read. That set-up is guarded
  (#451): if an import, a reset or the gate raises, the seam logs one warning,
  *Call log: setting up the run failed (…)*, yields `False`, warms up and
  installs nothing and does nothing at exit — and the body runs, so an entry
  point that never calls a model does not depend on the storage layer
  importing. One that does call a model runs too, unlogged while the fault
  lasts: `llm_call` and `llm_call_sync` import the same layer and ask the same
  gate behind the same guard (#491), so each call logs one warning, *Call log:
  setting up a model call's row failed (…)*, and is made as with the log off. If
  the fault clears mid-run, the calls after it are logged, under a run that no
  exit finishes or reports (#562). After a set-up that worked, the warm-up;
  then `socket_patch.install()` **if
  `is_enabled()`**, unless the entry point passed `capture_attempts=False`
  because its own wrapper of `send` measures the wire: the patch would sit
  inside that wrapper, writing the metadata header and awaiting the attempt
  row there (`src/call_log/run.py`'s module docstring has the measurement). An
  opt-out cannot take off a patch an earlier lifecycle in the same process
  installed, and warns instead. The install is never gated on the warm-up's result, which
  is false for *enabled but unreachable* too, so one transient failure at
  process start cannot leave a whole run uncaptured. With the log disabled the
  seam installs nothing and logs exactly one INFO line of its own, *Call log
  disabled (no DB_URL, or a test run) — capture not installed.*, and HTTP is
  left as the caller made it. The logging that `src/call_log_run.py` configured
  on entry is the process's, though: root at INFO on stdout, so on an entry point that
  configured none of its own and `print`s its report, library INFO records —
  `httpx`'s line per request — land beside that report, enabled or not
  (`src/logging_setup.py`; open question 1 of #450). The exit sweep's own
  fetches are the exception (#466, §*The enrichment sweep*).
- **Normal exit.** `finish_run` if, and only if, the run row was written. It
  stamps `finished_at` and writes `llm_run.seam_matched` and `seam_unmatched`
  from the socket's counters on `RUN` — or null for both when the patch never
  went on, because nobody counted and a 0 would say somebody had (#450 review
  round 2). Then one pass of the enrichment sweep (§*The enrichment sweep*,
  #436), after `finish_run` so that a Ctrl-C during it still leaves a
  finished run. An interrupt that lands in the finishing write, or in a read or
  a write pass of the sweep, propagates and is in the exit report, counted once
  (#526, §*Failure policy*, which says where that stops holding). Just before
  the pass, `_mark_sweep()` snapshots the ledger
  (`WriteLedger.snapshot()`) and the socket's passed-through count, so that
  the exit report can state the sweep's work apart from the run's. The
  sweep's fetches pass through the socket, but neither the stamped
  `seam_unmatched` nor the exit report's *passed through* counts them. The
  report gives them a clause of their own (below).
- **`finally`.** The exit report, written by `_report()` at INFO, in this
  order:
  1. **The run's ledger line**, *Call log: …*. On a normal exit it is printed
     from the snapshot taken before the exit sweep, so it holds the run's own
     writes and reads and none of the sweep's. When no snapshot was taken, as
     on an exit by exception, which does not sweep, the line is
     `LEDGER.report()`, which then holds only the run's.
  2. **The exit sweep's line**, the same report over what the ledger counted
     since that snapshot (`WriteLedger.since()`), labelled with
     `SWEEP_LEDGER_LABEL`: *Call log, the exit sweep: …*. It prints only when
     there was a snapshot and the sweep attempted a write or a read of it
     failed (#436's review round 5, C9; #440). A sweep whose reads all ran and
     that wrote nothing prints no line.
  3. **The seam counters' line**, *Call log seam: N requests matched, M passed
     through, K attempt rows written.* *J matched requests have no attempt
     row.* is appended when K is below N, and *The exit sweep's S fetches
     passed through besides.* is appended when S is above zero. M is the run's
     own passed-through count. On a normal exit it is the count at the
     snapshot, which is the value `seam_unmatched` was stamped with, if
     `finish_run` landed. A run row whose `finish_run` failed holds no stamped
     value: the repository counts the failure in the ledger, and the sweep
     runs all the same. With no snapshot it is the count at the report. S is
     what was passed through after the snapshot, the sweep's fetches among
     it. When the patch never went on, *Call log seam:
     the socket patch was not installed, so no request was counted and no
     attempt row written.* replaces the zeros.
  4. **The two forgotten-context registers' lines** (#435), case attribution
     first, then the outer deadline. Each takes one of three forms: *Call log:
     no judge call was made, so no case was checked.*, *Call log: every judge
     call named its case (12 of 12).*, or *Call log: 3 of 12 judge calls named
     no case (A2: 2, C: 1), written with a null case_id.* The outer deadline
     has the same three, and its last ends *written as undeclared.*

  Then dispose. Each step is guarded, so a failing report costs the report
  and not the dispose. The registers are reset on entry with the run and the
  ledger.
- **An exceptional exit is not finished.** The body's exception, `SystemExit`
  and `KeyboardInterrupt` included, skips `finish_run` and the sweep, still
  reports and disposes, and is re-raised. So an entry point calls `sys.exit`
  after the block, and the `sys.exit(main())` entry points were rewritten to
  do so. For the same reason an entry point parses and validates its
  arguments before the block and hands the namespace in (#462): argparse
  leaves by `SystemExit` on `--help`, a refused flag and `ap.error`, and inside
  the block that exit waits for the warm-up and prints the report. The
  adoption test refuses a parse reachable from a seam's body.
- **Re-entry** is a depth counter. A nested seam warns and does nothing else;
  the outer one owns the run.
- **The async seam disposes both engines** — the socket builds the sync one
  for a sync client inside an async run — and the sync seam only its own.
- **It never uninstalls the patch**, and disposes the engines: after the
  outermost block the patch is live with no engine. Nothing runs model calls
  after the seam in production; the test suite does, under `is_enabled()`
  false, where the patch writes nothing.

**The seam's patch is the innermost wrapper of `send`.** It is installed
before `main()`'s body, and the probes that patch `httpx` themselves —
`probe_wire_params`, `probe_retry_visibility`, `probe_header_ab`,
`probe_three_shape_pool` — do so inside it. So `probe_retry_visibility`'s
attempt rows record the true upstream status under the 500s its report shows;
its docstring says so.

**Adoption is universal, and checked twice.** Every tracked file under
`src/` and `scripts/` with a `__main__` block enters the seam — 26 at
2026-12-01, 17 async and 9 sync, not the 22 #12 counted, because four entry
points were added since — with no predicate and no exemption
list, since the seam costs a third of a second where it is unnecessary.
`tests/test_call_log_run_adoption.py` enumerates them with `git ls-files` and
`ast`, derives the flavour from whether the file calls `asyncio.run`, and
fails on any that does not enter the right one — and on any that may run a loop
some other way (an `asyncio` alias, a `from asyncio` import, `anyio`, `trio`,
`uvloop`, `run_until_complete`, `run_forever`, `Runner`, `import_module` or
`__import__` — by name or in a string — `sys.modules`, a dunder on `asyncio`,
`asyncio` or one of its submodules used as an object, or a `run` rooted at
`asyncio` that is not the call `asyncio.run(...)`), which it cannot classify.
Each name is read where the file spells it whole, in forms the test's
docstring states per kind of name — a loop name or importer also as a string,
`asyncio`, its submodules and `sys.modules` deliberately not, since
`logging.getLogger("asyncio")` is ordinary. That is the boundary, stated as a
rule rather than a list, and a loop reached outside those forms, by code in
`exec`, or by a library not named reads as sync by that rule (#494 review
rounds 3 and 4). A
failure to enumerate, an empty listing included, is a named failing test, not a
collection error (#453). At run time
`build_structured_llm` warns once per process when the log is enabled and
`entered()` is false — the seam's own flag, not the installer's.
`.github/scripts/check_hooks_ci.py` has a `__main__` and is outside that scope:
it is CI tooling for the hook suite and imports nothing from `src/`.

**Two consequences of universal adoption.** Every entry point now configures
logging, so a probe that used to `print` alone also shows `httpx`'s INFO
request lines and the seam's two report lines on stdout. And
`score_retrieval`, whose logger must be on stderr, calls `setup_logging`
before entering the seam, because the first call's stream is the one that
stays. `src/main_dev.py`'s bare `llm.invoke` smoke call bypasses `llm_call()`
and writes an attempt with a null `call_id`: expected, and the way a bypass
reports itself.

### When `send` raises, and the deadline it raised under

**The attempt half is built** in `src/call_log/capture/socket_patch.py`
([#432](https://github.com/bgunyel/clause-and-effect/issues/432)), to the
specification [#385](https://github.com/bgunyel/clause-and-effect/issues/385)
wrote from the decision taken in
[#371](https://github.com/bgunyel/clause-and-effect/issues/371); *The deadline in
force* below is built only in its socket half. Three points were found while
specifying and are marked as such. They are not decisions #371 took.

A `send` that raises still made an attempt. The cause can be a library timeout,
a cancellation from an outer deadline, or a connection reset. That attempt is
exactly the **no-response attempt** the pre-registration's R-g counts: it left
the client and got no HTTP response. So the socket writes its row and then
re-raises. A no-response attempt also exists only relative to a deadline, so the
deadline in force goes on the call.

#### The attempt row on a raised send

1. **The socket catches `BaseException`, not `Exception`.** The motivating case
   is a probe's `asyncio.wait_for`, which reaches the socket as
   `asyncio.CancelledError`, and that class is not an `Exception`. A handler on
   `Exception` would log the library's own timeouts and miss every outer-deadline
   one. `llm_call()` already draws the line at the same place.
2. **The original exception is re-raised unchanged.** That means a bare
   `raise`: never wrapped, never `raise … from`. The task's cancellation state is
   not touched either (no `uncancel()`), because `asyncio.timeout` turns a
   `CancelledError` back into a `TimeoutError` only if the exception arrives as
   it left. Nothing above the socket can tell that the row was written.
3. **A write failure never raises** (*Failure policy*). The repository catches,
   returns a bool, and counts itself in `LEDGER`. **Found while specifying:**
   `WriteLedger` counts a write only as written or failed, and the repositories'
   `_write` catches `Exception`. So if a *second* `BaseException` arrives during
   the roughly 47 ms insert, the repository does not count the write. That second
   exception could be a further cancellation or a Ctrl-C. The socket counts that case as a
   failed write and lets the interrupting exception propagate, because
   swallowing a cancellation is worse than losing the row. The original
   exception rides as its `__context__`. `llm_call()`'s own failure path does the
   same for the call row, in the recorder
   ([#393](https://github.com/bgunyel/clause-and-effect/issues/393)). §*Failure
   policy* says where each kind of statement is counted.
4. **What the row carries is every phase-1 column the request alone determines.**
   - `call_id` comes from the contextvar, null outside a call as for any
     attempt.
   - `seq`, `llm_server`, `started_at` and #26's `run_id` are recorded as on any
     attempt. `seq` is the call's own count of matched requests; outside a
     call it is the attempt's order among the run's unattributed attempts,
     the only order the socket can give a request it cannot attribute.
   - `request_seconds` runs from the call into `send` until it raised.
   - [#34](https://github.com/bgunyel/clause-and-effect/issues/34)'s
     `metadata_header` is read off the request as sent. It is `NOT NULL`, and a
     send that raised was still sent with whatever header it carried.
   - `seam_matched` is incremented on match, before `send`, so a raised send is
     counted like any other.
   - [#23](https://github.com/bgunyel/clause-and-effect/issues/23)'s
     `generation_id_header` is written if headers arrived. The next section says
     how the socket can see them at all.

   `http_status`, `served_provider`, `model_alias`, the body `generation_id`,
   cost, the token counts and `finish_reason` are null. The provider reported
   none of them, which is exactly what null means here. `http_status` stays null
   even when the status line arrived before the body read raised, so that such
   an attempt falls in R-g's *no response* bucket.
5. **`error_type` holds the exception's qualified class name, verbatim**, for
   example `httpx.ReadTimeout`, `asyncio.exceptions.CancelledError` or
   `httpx.RemoteProtocolError`: the class's `__module__` and `__qualname__`,
   and nothing shortened. *Corrected 2026-11-30 (#432):* this read
   `asyncio.CancelledError`, which is not what the verbatim name is. httpx sets
   its public exceptions' `__module__` to `httpx`; asyncio does not. It is null on every attempt that got a
   response. **Added while specifying; #371's list does not name it.** R-g has
   forced acquisition report a fourth number per cell, *timed out*, and
   `http_status IS NULL` cannot tell a timeout from a reset, because both are
   no-response attempts. Without the class name that split is unrecoverable once
   rows accumulate, which is the one kind of gap this effort cannot undo. It is
   stored as the name and never classified at write time, on `served_provider`'s
   directionality argument: a mapping applied in a read can be revised, and one
   applied in a write cannot.
   [#383](https://github.com/bgunyel/clause-and-effect/issues/383) showed how a
   write-time classification fails silently: until 2026-12-22 the wrapper wrote
   `llm_call.status` as `TIMEOUT` when the exception was a `TimeoutError`, and
   no client timeout that reaches the wrapper from a call that does not stream
   is one, so every real timeout was written as `TRANSPORT_PROBLEM`. The status
   was retired, `llm_call.error_type` now follows this same rule through the
   same function
   (`src/call_log/error_types.py`, `qualified_name`), and `failure_kind` beside it
   draws the distinction in a read. It keeps a library's timeout, a cancellation
   and anything else apart, and does not say whether a cancellation counts as a
   timeout. The column joins the `llm_attempt` table in
   [#24](https://github.com/bgunyel/clause-and-effect/issues/24)'s replacement,
   and rides the same migration.

#### Headers on a raised body read

**Found while specifying:** *if headers arrived* is not reachable by a plain
wrapper around `send`. In httpx 0.28.1 (`_client.py:1629-1643`), `send` receives
the headers in `_send_handling_auth` and then reads the body. If the read
raises, it closes the response and re-raises, so the `Response` never reaches
the caller. The patch therefore calls the original with `stream=True` and takes
the headers from the response that comes back. When the caller asked for
`stream=False`, the patch then reads the body itself, with the same
`aread()`, and the same `aclose()` on `BaseException`, that httpx's own lines
perform. So the caller sees the same response and the same exception. Only the
public API is used, and no private method is patched. `Client.send` is wrapped
the same way, with `read()` and `close()`. A caller that asked for
`stream=True` reads the body itself, so its attempt row carries what the
headers say (`http_status`, `generation_id_header`) and no body column. Those
nulls are *not read*, not *not reported*, and nothing on the row marks it as
streamed; its `request_seconds` is the time to the headers. The generation
record holds most of what the body carried, and the sweep asks for it by
`generation_id_header`: since
[#520](https://github.com/bgunyel/clause-and-effect/issues/520) it falls back
to the header id on a row with a 200, as on one with `http_status` null, and it
cannot tell a streamed 200 from a body that carried no `id` (§*The enrichment
sweep*). Whether the endpoint answers a header-only id is **unobserved**. No
caller streams today, and a streaming caller is the trigger for a marker column
([#449](https://github.com/bgunyel/clause-and-effect/issues/449)).

Whether OpenRouter sends the headers before the body on a non-streamed
completion is **unobserved**. The design is the same either way. The answer only
decides how many no-response attempts carry a `generation_id_header` that the
sweep looks up (#467, §*The enrichment sweep*).

There is one indirect reading, an **inference and not an observation**. The
effective read timeout below is 5 s between bytes, yet non-streamed calls of
about 7 s complete (*The generation record is not readable immediately*). So on
calls that complete, bytes arrive within 5 s of the request. The status line and
headers precede every body byte, so they arrive within that window too. A
timeout before the headers stays possible on a call that does not complete. The
observation that settles it is a non-streamed call whose `httpx` response event
hook timestamps the header arrival against the end of the body.

#### The deadline in force on `llm_call`

A timeout only exists relative to a deadline: the same provider reads 3/6 under
a 120 s `wait_for` and 0/6 under none (#371). So the deadline is part of the
condition, and it is recorded per `llm_call` row before the first acquisition
call. No deadline is added; the map's Out of scope rules that out. Two values
are recorded, from two different sources, because neither layer can see the
other's.

**The outer deadline is declared, because the wrapper cannot see it.**
`probe_a2_panel.run_cell` bounds `tag_claims` with a deadline, frames above
`llm_call()`, and asyncio offers no public way to read a task's enclosing
timeout. So the caller that imposes the deadline declares it, through a context
manager beside `call_context` in `src/call_log/capture/context.py`,
`deadline_in_force(seconds)`, which sets a contextvar that the wrapper reads;
and a bound is imposed and declared together through `with_deadline(seconds,
coro)`, which is built on it (*Where each declaration is entered*, below).
There are three states, and they have to stay three:

| state | the row says |
|---|---|
| declared, a number > 0 | an outer deadline of that many seconds was in force |
| declared none | the caller states that nothing above the wrapper bounds the call |
| undeclared | nobody said, and the row does not know |

*None* is spelled null and never 0. A declaration of 0 or less raises
`ValueError` at the declaration: that is a caller's bug, found on its first run
before any model call is made, and it is not a logging failure inside a judged
call. *Undeclared* must not be spelled like *none*. Otherwise an entry point that
forgot to declare would publish *no deadline* for calls that a deadline cut
short, which is the absent-reads-as-a-fact error the null doctrine exists to
prevent. The value is the declared bound, not the remaining budget: two calls
under one `wait_for` both record 120.

**The library timeout is observed at the socket, because the config does not
state it.** `ChatOpenRouter.request_timeout` is `None` for every panelist,
because `ai_common.get_llm` sets none. And `None` does **not** mean no timeout:

- It passes `httpx.USE_CLIENT_DEFAULT` (`openrouter/basesdk.py:236`).
- The SDK's client is `httpx.AsyncClient(follow_redirects=True)`
  (`openrouter/sdk.py:171`, or `langchain_openrouter/chat_models.py:452` when
  extra headers are set).
- That client's default is `Timeout(5.0)`, which is 5 s for each of connect,
  read, write and pool (`httpx/_config.py:246`, 0.28.1).

So a wrapper that copied the config would write *none* while 5 s was in force.
This was read from the installed source on 2026-11-17 and not observed on the
wire. The SDK also retries an `httpx.TimeoutException` inside its 300 s budget
(`openrouter/utils/retries.py:255`). So a library timeout makes a no-response
attempt *inside a call that can still end `OK`*, which is the case R-g counts
attempts rather than calls for.

httpx stamps the effective value on every request as
`request.extensions["timeout"]`, a `{connect, read, write, pool}` dict
(`_client.py:371` at build, `:585` at send). The socket reads it off each matched
request after the original `send` returns or raises, because `_set_timeout`
fills it inside `send` when the builder did not. It publishes the value into the
call's context, the way it increments `seam_matched` — both on the call's
`CallTally` (`src/call_log/capture/context.py`, #432). The wrapper's row writes the
**distinct values seen across the call's matched attempts**: a list, normally
holding one dict. An empty list means no matched request reached the socket,
which is not the same fact as *no limit*. A null inside the dict is httpx's own
spelling of *no limit for that phase*.

**The retry budget is not part of the deadline in force.** The SDK checks it
between attempts, so it decides how many attempts a call makes, not whether any
attempt gets a response, and the no-response share is over attempts.

**Stored as columns** — the builder's choice, which #371 left open, taken on
[#428](https://github.com/bgunyel/clause-and-effect/issues/428).
`outer_deadline_seconds` is `Float`, nullable, with `outer_deadline_declared`
`Boolean NOT NULL` beside it, and `request_timeouts` is JSONB `NOT NULL`. The
three states are then (`True`, a number), (`True`, null) and (`False`, null).

The other registered spelling, `metadata` keys owned by the wrapper, held the
same three states — undeclared as an absent key — and was not taken, for two
reasons. The acceptance reads filter on a declared deadline and print what they
exclude, so the declaration is a predicate, and `NOT NULL` makes *undeclared*
impossible to forget where an absent key would only mean it. And `metadata` is
the call site's: the keys would have needed a rule that the wrapper's value wins
over the caller's, and a test to say so.

The reads filter on a declared deadline and print what they exclude, as they
already do for the header condition.

**Built (#435).** `deadline_in_force` holds a frozen `Deadline(declared,
seconds)` on a contextvar whose default is *undeclared*; the wrapper reads it
as the call begins, onto the call's context, and the row builder writes its two
fields. A declaration that is not a positive finite number raises `ValueError`
at the declaration — NaN and infinity too, beyond #385's ≤ 0, because *no
bound* is spelled `None` and a second spelling of it would be a state the two
columns cannot hold. A `bool` and anything that is not a real number are
refused the same way, so `True` is not recorded as a one-second bound; so is
an `int` past the float range, which `float()` refuses with `OverflowError`
rather than a value the check could read.

**Where each declaration is entered.** Every declaration in `src/eval/` and
`scripts/` is made by one of two coroutine wrappers in
`src/call_log/capture/context.py`, built on `deadline_in_force`, which is named
nowhere there. Each wrapper declares inside the coroutine it returns, so the
declaration holds wherever that coroutine runs, however it was built and
passed around. A `with` block declares only for code written inside it, while
a contextvar is read where a coroutine runs. Why the blocks went, and the three
spellings measured green against them, is ADR 0007.

- **`without_deadline(coro)` at the root.** All eleven judged entry points
  await `without_deadline(main())` inside `call_log_run`. That is a true
  statement — none of them imposes a deadline above `main()` — and not an
  added deadline, and it is what lets an *undeclared* row mean *forgotten*.
  Without it, every judged run but the two that impose a deadline wrote
  *undeclared*. `reads.attempts_per_call` counts those rows as
  `n_undeclared_deadline` and the pin read's `deadline_uniform` refuses them.
- **`with_deadline(seconds, coro)` for a bound.** It returns a coroutine that
  enters `deadline_in_force(seconds)` and awaits `asyncio.wait_for(coro,
  seconds)` inside it, so the bound is imposed and declared in one act and
  overrides the root's *none* for the calls inside.
  `probe_a2_panel.run_cell` and `probe_reasoning_channel.run_cell` impose
  `CALL_TIMEOUT_SECONDS` through it. So do the three wire probes —
  `probe_three_shape_pool`, `probe_header_ab` and `probe_wire_params` —
  although theirs wraps a bare `ainvoke` that writes no call row: the
  declaration is true and costs nothing, and the rule that holds it then needs
  no reachability question.
- **Never `without_deadline` below the root.** In a reusable function such as
  `judge.probe_case`, it would claim *no deadline* inside a caller's bound.
- **A declaration never loosens a bound already in force.** Nested, the row
  records the tighter declared bound, the one that cuts the call off:
  `with_deadline(120, ...)` inside `with_deadline(30, ...)` records 30, and
  `without_deadline` inside a bound records the bound.

All three wrappers — these two and `with_case` — are plain functions that
refuse at the call. `with_deadline` refuses a bound that is not a positive
finite real number (`None` included), `with_case` a case id that is not a
non-empty `str`, and all three refuse anything that is not a coroutine. On a refusal, the coroutine passed in is closed, and so is
every unstarted coroutine passed to it as an argument, transitively, so
nothing is reported as never awaited. That includes one inside a tuple,
list, set or frozenset, or a dict's key or value, passed as an argument (those exact types: a
subclass may run code when iterated), so `with_deadline(0,
run_all(my_list))` closes the coroutines in `my_list`: they were handed to
the refused coroutine to run. Two things are left alone, because they are
still the caller's: what a closure captures, and a wrapper's own argument
that is not a coroutine, such as a list passed where a coroutine belongs. A
parameter's default cannot be told from a passed argument, so a default
that holds coroutines has them closed too.

`tests/test_case_attribution.py` holds the three as clauses 4–6 of the static
net:

- **Clause 4.** No outer-deadline primitive is named in scope, and neither
  is `deadline_in_force`. Primitives are matched by the object a name
  resolves to, so every module path and every alias counts:
  - `asyncio.wait_for`, `timeout`, `timeout_at` and `Timeout`;
  - anyio's `fail_after`, `move_on_after`, `fail_at` and `move_on_at`;
  - `asyncio.wait`, `asyncio.as_completed` and anyio's `CancelScope`, when
    given a timeout or a deadline, or called with a `**` splat, which may
    carry one.

  A module the net reads is reached by a dotted name, since nothing else
  says which attribute is read. That covers `asyncio`, `anyio` and their
  submodules, every module under `src/` and `scripts/` and the packages
  above one (`src` itself among them), `importlib`, `sys` and `builtins`,
  which hold the lookup tools, and `__main__` and `__mp_main__`. Those two
  are the running script's own namespace under the name it runs as, which
  no resolver can place, so importing either is refused outright. The
  clause refuses, by six rules rather than a list of tools. A rule that names
  an attribute reads it in every spelling: `x.a`, `from x import a`,
  `getattr`/`hasattr`/`setattr`/`delattr(x, "a")` through any spelling of the
  tool, and `vars(x)["a"]` or `x.__dict__["a"]`. The test file holds this as
  a matrix of each rule against each spelling:
  - such a module used as a value, such as an argument to `getattr`, `vars`
    or any other call, or stored; or written over, by assigning or deleting
    an attribute of it or of anything in it (`asyncio.wait_for = fake`),
    after which every use elsewhere is still read as the original. The
    exception is a plain `x = module`
    alias at module level or in a function that the resolver recorded as
    that module. The resolver reads aliases in one pass, so an alias of an
    alias bound deeper in the tree, such as `b = a` before the `if` that
    binds `a = asyncio`, is never recorded, and is refused. In a class body
    an alias is reached as `K.m`, which the resolver does not follow, so it
    is refused too, and so is any import in a class body.
  - a dunder attribute of such a module or of anything in one, such as
    `asyncio.__dict__` or `stage_call.__call__`; and an attribute of
    anything named at run time, a local's included, since a computed name
    may be a namespace attribute. A plain `getattr(obj, k)` is refused with
    it.
  - a str or bytes literal that begins with the name of such a module
    followed by a separator or nothing (`'asyncio'`, `'src.call_log.call'`,
    `'asyncio:wait_for'`, and the other spellings the resolvers accept, such
    as `'asyncio:'` or `'asyncio..wait_for'`), or a path to anything under
    `src/` or `scripts/`, whatever it is given to:
    `import_module`, `__import__`, `sys.modules`, `pkgutil.resolve_name`,
    `pydoc.locate`, `find_spec`, `eval`, or a namespace's key. The
    exceptions read nothing: the left side of `in sys.modules`, and a
    string compared with `__name__`, as in `if __name__ == "__main__"`.
  - a name computed at run time given to the lookups that take one:
    `import_module` or `__import__` on a computed or relative name, and
    `sys.modules` used other than by a literal key or an `in` test, a
    write such as `sys.modules |= {k: fake}` included.
  - a namespace of a file's names: `globals()`, `locals()`, a bare
    `vars()`, `__builtins__`, a function's `__globals__`, and a frame's
    `f_globals`, `f_locals` and `f_builtins`. A namespace attribute's name
    as a string is refused whatever tool takes it. Also `eval`, `exec` and
    `compile`, which run names out of a string. A bare one of these names is
    always read as the builtin, as is one under an alias imported from
    `builtins`, and binding one anywhere in the file is refused, since a
    file-wide table cannot say which scope binds it. Also `sys.path`,
    `sys.meta_path` and `sys.path_hooks`, whose change moves the import
    roots the resolver assumes.
  - `import_module`, `__import__`, `globals`, `locals`, `vars`, `getattr`,
    `hasattr`, `setattr` and `delattr` named other than as the callee of a
    call, or called with a `*` or `**` splat, whose arguments
    cannot be read.

  Left open, and measured permitted: a name computed at run time given to
  any other resolver, such as `pkgutil.resolve_name(name)` or
  `pydoc.locate(name)`, and a module returned by a call that takes no name,
  such as `inspect.getmodule(f)` or a search of `gc.get_objects()`, and a
  path built at run time given to a loader, such as
  `runpy.run_path(str(here / "llm.py"))`. Also open, filed as #500: a read
  module reached as an attribute of another module (`os.sys.modules`,
  `importlib.sys.modules`). A star import of one is refused, with every
  star import (below). And a dunder, a write or a computed attribute on a
  read member, given to a tool other than the four reflection builtins,
  such as `operator.attrgetter("__dict__")` or `object.__setattr__`; a
  dunder string is used benignly in scope, so only a namespace attribute is
  refused by its string. Code run from a string by anything but `eval`,
  `exec` and `compile`, such as `timeit.timeit(src)`, `cProfile.run(src)`
  or `code.InteractiveInterpreter().runsource(src)`: the net reads no code
  inside a string, and those three are refused by name, not because the
  list is whole. And an import root changed other than through `sys`, by a
  path computed at run time, such as `site.addsitedir(d)`.

  A deadline built by hand, such as `loop.call_later(t, task.cancel)`, has
  no name to match and is left to the runtime register. So is a deadline
  set on a `CancelScope` after it is built (#500).

  Every clause that reads a use of a name reads the inner part of a dotted
  name as one: `tag_claims.__call__(...)` is a use of `tag_claims` that is
  not a call.

  The name resolution behind every clause keeps one target per name per
  file. So a governed file may not bind one name to two different targets
  through the bindings the resolver reads: imports, module-level `def`s and
  `class`es, and `x = y` aliases. The resolver reads a fourth kind, the
  star import, whose names that check does not list, and whose names the
  resolver cannot know at all when the module is outside `src/` and
  `scripts/`. So a star import is refused in every file under `src/` and
  `scripts/`; there were none when this was written. A module-level
  `__getattr__` (PEP 562) answers names no table reads in the same way, and
  is refused in the same files, by any binding kind; a class's
  `__getattr__` is a method, and is not one. There were none. And a name the
  resolver binds may not be bound again in its governed file by a binding
  it does not read: a parameter, a type parameter, an assignment it cannot
  resolve, a loop target, a nested `def`, an `except ... as`. The table is one per file, so
  `def cell(c, with_case=fake)` read `with_case` as the wrapper. The same is
  held of every other module under `src/` and `scripts/` that a governed
  name is resolved through, for that name: its table is a premise of the
  resolution. There, a binding that does not change the module's attribute,
  such as a parameter of the same name, is not counted. Open: such a module
  binding the name only by a site no table reads, such as `timeout =
  getattr(asyncio, "timeout")`.
- **Clause 5.** Every path from a root to a stage site crosses a wrapper. A
  use counts as declared when its call reaches a wrapper's coroutine argument
  through nothing but calls that only create a coroutine: a module-level
  `async def` with no decorator, no other binding of its name of any kind in
  its file, and no write over it or over an attribute of it from any file,
  `with_case`, or the wrappers. A decorator, a later `f = wrap(f)`, a later
  `def`, `class` or decorated `async def` of the name, or a write from
  another file may put a function that runs code under the name. Writes are
  read in every spelling the attribute rules read: `module.f = ...`, `del`,
  `setattr` or `delattr`, `vars(module)["f"]` or `module.__dict__["f"]`, and
  `module.f.__code__ = ...`, matched by the defining name, so a write
  through a re-export counts. Outside the governed scope the rule is that a
  write is seen only in those spellings, with a literal attribute name and
  the tool under a name the resolver reads; any other spelling stays open,
  such as a computed attribute, `sa = setattr`, `globals()["f"] = ...` in
  the defining module, or `vars(m).update(f=...)`. In the governed scope
  the lookup rules refuse each of those. Anything else
  on the way may run code at once, outside the declaration. A helper `async def` that stores
  the coroutine it is given instead of awaiting it is still read as
  create-only. The stored coroutine then runs after the wrapper has finished,
  and its rows record *undeclared*. This is ADR 0007's accepted residual
  (#460).
- **Clause 6.** `without_deadline` appears only at module level, or in a
  function that nothing in the tree calls or names, from another function or
  from module-level code, except the `asyncio.run(f(...))` that starts the
  process. `without_deadline` named other than as a callee, which no call
  shows, is refused.

At run time `stage_call` counts every judge call in `UNDECLARED_DEADLINES`,
and each undeclared one by stage. It logs the first undeclared call of each
stage as a WARNING, and the seam prints the register's line after the case
register's. With every judged root declaring, an undeclared row means a
declaration was forgotten, and the run says so. Nothing adds a deadline that
was not there.

---

## Storage

**Decision: a remote Supabase PostgreSQL instance, reached through SQLAlchemy in
the repository pattern, with Alembic migrations from the first commit.**

### Why not a local SQLite file

**Gitignored local file.** Every record lives on one disk with no backup.
Rejected on that alone.

**Committed to the repository.** The repository is public. The file would
publish every prompt, every gold answer and every cost we have ever logged, as a
binary that produces a new blob on every run. Rejected.

### The connection

Supabase's **session** pooler, port 5432 — confirmed by Bertan, 2026-08-26. The
distinction matters and is not cosmetic: the *transaction* pooler on 6543 breaks
asyncpg's prepared-statement cache, and the resulting failures are intermittent
and read as flakiness rather than as a misconfiguration. Session mode supports
prepared statements, so **no `statement_cache_size` workaround is needed** and
asyncpg runs with its defaults.

Consequences for the engine, all following from session mode plus a serverless
host:

- `create_async_engine` with **asyncpg**.
- A **small pool** — `pool_size=5`, `max_overflow=5` — not `NullPool`. In session
  mode a pooler connection is held for the session's duration, so opening and
  closing one per write is the expensive option, which is the opposite of the
  transaction-mode advice.
- `pool_pre_ping=True` and `pool_recycle=300`, because a serverless instance
  drops idle connections and a stale one surfaces as a failed write.
- **Connect timeout 10s, statement timeout 10s.** Ten and not five for connect:
  a scale-to-zero instance takes seconds to wake.
- **One connection is opened at run start**, so the cold start is paid before the
  first judged call rather than inside it.

**Correction, 2026-08-26 — the statement timeout cannot be sent as a startup
parameter, and the first implementation that did was not in force.** Both
drivers document the startup-parameter route — asyncpg's `server_settings`,
psycopg's `options` — and Supabase's pooler consumes the startup packet without
forwarding what it carries. Measured against the live instance: with the timeout
set that way, `current_setting('statement_timeout')` read back `2min`, the
project default; `application_name` read back `Supavisor` rather than ours; and
`SELECT pg_sleep(30)` ran to completion. Setting the GUCs after connect is also
not enough on its own — both drivers leave the `SET` in an implicit transaction
they never end, so it reads back correctly once and reverts after a single pool
round trip. What works, and what `engine.py` does, is a `connect` event listener
that issues the `SET`s **and commits them**.

Two things follow that are worth carrying into any later work here. The connect
timeout is unaffected, because it is client-side and never reaches the pooler.
And **no test could have caught this**: the failure was visible only by asking
the server what it thought the setting was. `test_db_engine.py` now asserts the
GUCs do *not* travel as startup parameters, which pins the finding rather than
being capable of discovering it.

### The optional URL

`DB_URL` in `src/config.py`, a `SecretStr` defaulting to empty — the name is
Bertan's, already declared. The wrapper checks it after the model call: if there
is one, it writes; if not, it does not.

**Absent must remain the default**, so a fresh clone runs the whole pipeline
with no infrastructure and no entry point has to opt out of logging.

**Correction, 2026-08-26 — the empty default does not make the suite hermetic,
and trap 5 needed a different mechanism.** The draft argued that it did:
`DB_URL` defaults to empty, so a test run finds no URL and writes nothing. That
is true of a fresh clone and false of the machine this is developed on.
`Settings` reads the repository's `.env`, and on a developer's machine that file
holds the real URL — so under the default alone, a test that touched the log
would write to the production record it exists to verify, and nothing would say
so until someone read the table and found fixture rows in it.

The gate in `engine.py:is_enabled` is therefore **structural**: a test run
cannot enable the log, whatever the environment says. It checks whether `pytest`
is in `sys.modules` and refuses. Putting test-awareness in non-test code is a
smell and it is taken deliberately, because the alternative is hermeticity that
depends on every future test remembering to unset something — which is exactly
the arrangement this section originally proposed. The cost is that integration
tests against a scratch database now need that one line changed, deliberately
and with its own review.

### Where the code lives — `src/call_log/`

`src/` has two peers, `clause_and_effect/` (product) and `eval/` (instrument),
plus a shared tier sitting directly in `src/`: `config.py`, `llm_config.py`,
`logging_setup.py`. The log spans both peers, so it cannot live inside either.

```
src/call_log/
  settings.py        # what the application registers (#588); stdlib only
  run.py             # the entry-point seam (#433); stdlib only
  call.py            # llm_call() and llm_call_sync(), the wrapper
  engine.py          # async engine, session factory, the DB_URL gate
  counting.py        # the guard around counting a loss (#526); stdlib only
  error_types.py     # the name an exception is stored under, and what a stored
                     # name says about the failure (#383); stdlib only
  models/            # SQLAlchemy declarative models
  repos/             # the repository layer the rest of the code talks to
  capture/           # the write side: contexts, recorder, response readers, socket patch
  sweep.py           # the enrichment sweep (#436)
  quiet.py           # keeps httpx's line per fetch out of a sweep's output (#466)

src/call_log_run.py  # registers this repository's settings, and wraps the seam
                     # in its logging setup; what every entry point imports

src/log_analysis/    # what the log is read for; imports src/call_log/, never the reverse
  reads.py           # the descriptive acceptance reads (#429)
  pin_read.py        # the pin read and the reads beside it (#430)
  queries.py         # one method per read, through the log's public `read`
```

**The analysis is outside the log** (#587, 2026-12-23). The log is to move to
`ai-common`, where other projects use it, and what this repository asks of its
rows stays here (Bertan, 2026-12-22). Until #587 the ten reads
were methods of the two repositories, and the log imported the git check of the
pinned cases for one of them.

**The log knows nothing of the repository around it** (#588, 2026-12-23). It
imports nothing under `src/` but itself and counts no path from its own files,
which `tests/test_log_boundary.py` holds. What it needs, the application
registers once per process as a `CallLogSettings`:

| setting | here | used for |
|---|---|---|
| `project` | `clause-and-effect` | `application_name` on every connection |
| `db_url` | `Settings.DB_URL` | the gate, the engines, the redactor, the migrations |
| `openrouter_api_key` | `Settings.OPENROUTER_API_KEY` | the enrichment sweep |
| `code_version` | `chunk_store.git_state` on the repository's root | `llm_run`'s commit and dirty paths |

All but the name are functions, asked where the log is already guarded, so a
setting that cannot be read costs a warning and the rows and never the call, and
registering costs nothing. With nothing registered the log is off, and the seam
warns. **Registered rather than passed** (Bertan, 2026-12-23): `llm_call` and the
socket patch need them too, so passing them would have been an argument at every
model call. The commit is the case that made the last row necessary: `context.py`
found the repository by counting three folders up from itself, and from an
installed package that is the environment's folder, with no error raised.

**The dependency runs one way only.** `config.py` declares `DB_URL` and knows
nothing about `src/call_log/`; `src/call_log_run.py` stands between the two. That module's docstring carries
an explicit contract — no LLM dependency, 0.21s import, paid by all eight modules
that import it — and inverting the dependency would put SQLAlchemy on every one
of them.

### The repository layer — `src/call_log/repos/`

**Built 2026-08-26**, as three modules. One split is what makes the
layer checkable: `statements.py` builds SQLAlchemy Core constructs and never
executes them, `call_log.py` executes them and carries the failure policy,
`ledger.py` counts the writes that landed and did not, and the reads that ran
and did not. A repository that built and executed in one method could only be
checked against a database; this way the SQL the log is
about to write is compiled to a string and asserted against, with no connection
and no rows — which is the only way to see the two properties below at all.

`AsyncCallLog` serves the judge path and `SyncCallLog` the product path, written
out separately rather than sharing a base. The duplication is deliberate: the
bodies differ only by `await`, save two stated differences. The async `read`'s
`off_loop` shapes the pin read in a worker thread where the sync side has no
loop to keep it off (#443), and only the async class raises a cancellation that
was lost on its way out (#550, §*Failure policy*). Both alternatives — a base class with a hook per statement, or one
class branching on a flag — hide which path a reader is on, in the layer whose
whole purpose is that a failure on one path must not reach the other.

**Each class has one public `read`** (#587), for any caller that brings
statements and a shaping function. It runs them in one `REPEATABLE READ`
snapshot, counts the read in the ledger, and returns `None` for a read that
failed or did not run, so that neither can pass for an empty answer. The
analysis is its caller today.

**Three rules live here rather than in the callers.** A rule a caller has to
remember is a rule that holds until the next call site is written, and all three
fail invisibly.

- **Core `update()`, never `text()`** — the `updated_at` rule of departure 4.
- **Every value bound for a `NUMERIC` column goes through `Decimal(str(value))`**,
  since a caller reading a price off a JSON body has a float in hand. Note that
  `Float` subclasses `Numeric` in SQLAlchemy, so the check has to exclude it or
  a latency measured with a stopwatch acquires arbitrary precision.
- **A primary key is never defaulted.** The columns carry `default=uuid.uuid4`,
  so an insert without an id succeeds and the caller never learns what it got —
  fatal here, because `call_id` travels in a contextvar to the socket, which
  writes attempt rows against it *before* the call row exists.

**The transaction shape is not uniform**, and the difference is the measured one
from §The timed region: a single-row write runs in `AUTOCOMMIT`, because
SQLAlchemy otherwise wraps one statement in an implicit transaction and spends
three round trips delivering it — 141 ms against 48 ms. The one place a
transaction earns its extra round trips is the enrichment sweep, which writes
many rows and wants all or none of them: a sweep that half-lands leaves rows
stamped `enriched_at` whose findings were rolled back, and trap 4 makes that
permanent, since a stamped row is never swept again. That permanence has one
exception, though no stamped row is swept again: an `UNREACHABLE` stamp that an
answer replaces, from an overlapping sweep that selected the row before the
stamp committed (#463).

**There is no method that writes a call together with its attempts**, though the
latency argument would favour one. It is not possible under this design and is
stated here so nobody adds it: the rows are never in hand at the same moment,
which is departure 3's reasoning exactly.

**Measured against the live instance, 2026-08-26**, writing the real rows and
deleting them afterwards: `AUTOCOMMIT` commits (rows read back from a second
connection), `updated_at` moves on a real UPDATE while `created_at` holds, a
cost round-trips as exactly `Decimal('0.00123')` while `call_seconds` stays a
float, and the sweep's query uses the partial index — `Index Scan using
ix_llm_attempt_pending_enrichment`, from `EXPLAIN`.

### Alembic from the first commit

**Decision — Bertan, 2026-08-26**, overriding the draft's proposal of
`CREATE TABLE IF NOT EXISTS` plus additive columns. The reasoning the draft
offered against Alembic was that one table does not justify it; the reasoning for
it is stronger and the draft had already half-conceded it — **a remote database
means a schema change is no longer "delete the file"**. Three tables, a live
instance and no undo is precisely the situation migrations exist for, and
retrofitting Alembic onto a table with rows in it is worse than starting with it.

**Built 2026-08-26**: `alembic.ini`, `migrations/env.py`, and one revision,
`f5c1763874f3`, applied to the live instance. A second, `6c0e1d2a9b47`, brings
the tables to the map's column set (#428), and was applied on 2026-11-30 (#431).
A third, `9e4a467c0d21`, gives `ix_llm_attempt_pending_enrichment` the header
arm of the sweep's working set (#467). A fourth, `b7d3e1a5c942`, widens that
arm to a 200 (#520). Both are written by hand, because autogenerate does not
compare a partial index's predicate, and neither is yet applied to the live
instance.
Four properties of that setup are load-bearing rather than incidental.

**The constraint naming convention had to exist before the first migration**, and
it does — on `Base.metadata` in `src/call_log/models/base.py`. Without it Postgres
invents the names, the invented names land in the first migration, and every
later `op.drop_constraint` quotes a string nobody chose. Adding the convention
afterwards means a migration that renames every constraint in the database to
fix a problem caused only by lateness.

**Alembic is a dependency group, not a runtime dependency.** Nothing under
`src/` imports it; `migrations/env.py` imports our models rather than the
reverse. So the product environment does not carry a schema tool, while both
supply-chain gate tiers still cover it — `uv export --all-groups` flattens every
group into the file GuardDog reads.

**`env.py` restricts autogenerate to tables this project declares**, via
`include_object`. The instance is a Supabase project rather than a private
database: things arrive in `public` that this repository did not create. Without
the filter the failure is not a broken migration but a migration that applies
cleanly and deletes somebody else's table. **Measured, not assumed** — with a
foreign table present, autogenerate produced an empty migration with the filter
and `op.drop_table('zz_include_object_probe')` without it.

**The migration runs on its own engine, not the call log's.** The product engine
carries a 10-second `statement_timeout` chosen so a stalled write cannot stall a
judged run; a migration waiting on a lock may legitimately take longer than a
model call may. Migrations run under the server's own two-minute default, which
is intended and stated in `env.py` rather than left to be rediscovered.

**Verification is `upgrade head` followed by an autogenerate that must come back
empty**, because a migration that runs is not the same as a migration that
reproduces the models. That is a live check needing a network, so it is a thing
someone can forget; `tests/test_migrations.py` covers the part that is visible
in the text — every table, column and index in `Base.metadata` appears in the
migration chain and the reverse — without Alembic and without a connection. It
folds the chain over the six operations a column revision uses and **refuses any
other**, rather than skipping it. It compares every index between model and
migration on table, key columns, uniqueness, predicate and any other option,
not only the name, and pins the set standing at the head as literals, so the two
cannot agree on a unique one. For the second revision it also pins literals:
every added column as its whole `sa.Column(...)` call, so type
arguments, server default and nullability are all read, plus `routing_chain`'s
explicit `USING` cast in both directions and the partial index's predicate as
unchanged. What it cannot see is whether any of it was ever applied, and types
for any revision but the one it pins.

**`env.py` refuses an untrusted `DB_URL`**, as it refuses a missing one, in
both modes: an error that reaches the command's traceback can quote a part of
the password (§*Failure policy*,
[#566](https://github.com/bgunyel/clause-and-effect/issues/566)). The refusal is
`refuse_untrusted_url` in `src/call_log/engine.py`, so that a test can drive it
without Alembic.

---

## Failure policy

Two rules, in tension with each other on purpose.

**1. A logging failure must never fail a judged call.** The judgement is the
valuable output; the row is bookkeeping. An unreachable database must not turn a
completed panel run into a crashed one. So: catch, do not raise.

**2. A logging failure must never be silent.** An instrument that quietly drops
records is the same defect class as every other finding this project has made
this month. The run counts its misses and reports them — *"148 of 150 calls
logged; 2 writes failed"*.

The statement and connect timeouts above are what make the first rule
achievable: an unreachable database must cause skipped writes, not a stalled run.
Neither timeout bounds the lookup of the database's host, so a stalled resolver
can still stall one (#573: observed with a patched `getaddrinfo` only).

**Built in `src/call_log/repos/ledger.py`**, as a process-wide `WriteLedger` counting
attempted, written and failed, plus a count per exception type — and, apart
from those, the same for reads: attempted, ran and failed, with their own count
per exception type (#440). A read never moves a write count. One ledger and one
line, not a second ledger: a second would need its own reset and its own line at
the seam, and would be a second singleton open to the rebinding trap `reset()`
documents. The name stayed `WriteLedger` though it now counts reads, because the
rename would be churn the fix did not need. It is per process rather than per
run, because that is what a process can honestly claim:
`llm_run` is a database row, and a run whose writes all failed has no row to
attach a count to. The ledger's report opens the exit report the entry-point
seam logs at the end of every enabled run, as the run's line (on a normal exit,
printed from the ledger's snapshot taken before the exit sweep); §*The
entry-point seam* has the whole report, the sweep's own line included (#433,
#436). A run that attempted nothing says so rather than reporting *0 of 0*,
which reads as success to someone skimming.

**Departure 5 — the first write failure of each kind is logged, not every one.**
It holds for writes; reads left it in #546, below. The draft said each failure
goes through `logging` at warning level, and that is
wrong at the scale this operates on: an unreachable database fails every write
in the run, and 150 identical warnings bury the output the run exists to
produce, including the findings themselves. So the first of each exception type
is a warning naming `safe_target()` and the redacted exception; the rest are
counted and appear in the report. Redacted means without the DSN, the
statement's parameters
([#464](https://github.com/bgunyel/clause-and-effect/issues/464)) and what the
driver's text holds after its main line, which is where Postgres's detail
fields are
([#509](https://github.com/bgunyel/clause-and-effect/issues/509)).
SQLAlchemy's statement line and background link stay. The main error line is
kept too, and any value it quotes with it, which *Known gaps* records. A
value that spells SQLAlchemy's own lines passes too, only where `redact` is
given a string, which no caller in `src` does
([#508](https://github.com/bgunyel/clause-and-effect/issues/508)). Which row
failed is no longer said. Settings that cannot be read give a
placeholder target and a withheld message rather than raising, since a settings
defect is also what makes the gate raise, and its count asked for both
([#449](https://github.com/bgunyel/clause-and-effect/issues/449)). A message
that cannot be rendered, from an exception whose `__str__` raises, is withheld
too: `redact` does not raise on it, so neither does the repository's failure
path or the warm-up
([#493](https://github.com/bgunyel/clause-and-effect/issues/493)). The total is
the number that matters, and it is never suppressed. Bertan's call,
2026-08-26.

**What `redact` strips as a password**
([#565](https://github.com/bgunyel/clause-and-effect/issues/565)) is the
userinfo one and every value of a `password` query parameter, in every
spelling: each character as itself or as its percent-encoded UTF-8 bytes (an
environment variable's undecodable byte as that byte), hex in either case, in
any mixture, and a space also as `+`. A byte the URL itself percent-encodes and
that is not UTF-8 is the exception: it is matched as written only inside the URL
as configured. No driver error has been captured quoting the password, in any
spelling `[NEEDS OBSERVATION]`. It over-matches, by a few characters of a line:
a password with a space also strips the same text with `+`, one that itself
looks encoded is stripped as it reads and as it encodes, and a userinfo password
the drivers are not handed is stripped too. Letter case is not relaxed.

**An untrusted `DB_URL` is not described and not quoted around**
([#566](https://github.com/bgunyel/clause-and-effect/issues/566)). A non-empty
one is untrusted when `make_url` rejects it, when it holds more than one literal
`@`, or when a userinfo was read and either of two signs says there may be
none: the text reads as a host, perhaps with a port in digits, and a `/` or a
`?` behind it; or a query had already begun at the `@`, a `?` with a `=` between
it and the `@`, or with a `&` behind the `@` and no new `?` before that.
`safe_target()` then returns
`<unparseable DB_URL>`, `redact()` withholds the whole message as `<message
withheld: DB_URL may not be read as written, so it cannot be redacted; a
literal @ in it must be written %40, and a / or ? in its username or password
%2F or %3F>`, and the migration environment refuses to run, online and `--sql`.
One helper, `_trusted_url` in `src/call_log/engine.py`, holds the rule for all three.
Whether the call log connects is not changed: the engines still try the URL.

The conditions are there because each misses what the others catch. A
rejected URL's parse error quotes a part of the password
(`postgresql://user:hunter2`, the host missing). An unescaped `@` in the
password can parse, with the password's tail read as the host, and that host
need not hold an `@`: of `user:hun@ter2/x@host` it is `ter2`. And one `@` is
enough where there is no userinfo: `make_url` lets a password run on over a `/`
and a `?`, so it takes the host and the port for a username and a password, and
what follows the `@` for the host. Of
`h:5432/db?application_name=a@b&password=secret` the host read is
`b&password=secret`. The two signs ask about that misreading and not about what
the query names: asking for a `password` named there, as the rule first did,
logs the tail of an `sslpassword` and lets a migration use the wrong host.
**Neither sign does without the other.** `h:5432/d@b` has no query to have
begun. `h:${PORT}/db?password=p@ss`, the port never substituted, has no netloc
that reads well, and the sign of the netloc alone logged `ss` there, and the
whole password with an `@` in an earlier parameter (both from the review of
[#586](https://github.com/bgunyel/clause-and-effect/pull/586)). The `&` is for
an `@` typed for a `=`: of `h:${PORT}/db?sslmode@require&password=secret` the
host read is `require&password=secret`.

**What that gives up**, each a URL that parses as meant and is untrusted all the
same, and each trusted once that character is percent-encoded:

- more than one literal `@`, as with one in the username,
  `user@server:pw@host`, or one after the host of a URL with a userinfo,
  `…/db?application_name=a@b`;
- a password that opens with digits and then a `/` or a `?`:
  `usr:12/secret@h/db` is also how a host `usr`, a port `12` and a database
  `secret@h/db` are written;
- a username holding a `?`, which is also how a query starts;
- a password holding a `?` with a `=` after it, `usr:a?x=b@h/db`, or with a `&`
  behind the `@` and no `?` before it, `usr:a?b@h/p&q`, which is how a query
  goes on.

The call log still connects with these and loses the target and the message from
its lines. **Alembic refuses them, so there the rule stops a URL that works.**

**What it does not see**, accepted because nothing in the text tells these from
a URL that means what it reads as:

- with the host missing, a password with no `@` whose part before its first `/`
  or `?` is a number as `int` reads one, so digits, and also `+12` or `1_2`:
  `postgresql://user:12345` reads as host `user`, port `12345`, and
  `postgresql://user:12/secret` as port `12`, database `secret`, so
  `safe_target()` logs it;
- with the host missing, a password holding one `@` and neither sign:
  `postgresql://user:hun@ter2` reads as password `hun`, host `ter2`, so the
  password's tail is logged as the target;
- with no userinfo and one `@`, a URL that shows neither sign: it does not read
  as a host, perhaps with a port in digits, and a `/` or a `?` (an empty port, a
  `${PORT}` never substituted, a list of hosts, an IPv6 address with no
  brackets), and no `=` or `&` stands where the second sign looks for one. What
  follows the `@` is read as the host, so it is logged as the target and Alembic
  goes on with it. Of `h:/d@b` that is `b`, no password. It is password text
  where a second slip puts some behind the `@`: `h:/db&password=p@ss`, a `&`
  typed for the `?`, logs `ss`, and `h:/db?password@secret`, an `@` typed for
  the `=` of the last parameter, logs `secret`;
- an unescaped `&` ends a query's password early, and what follows is read as
  another parameter. Of `?password=ab&cd` the password read is `ab`; `cd`,
  having no `=`, is dropped, so no driver is handed it, and it stays where a
  message quotes the URL rewritten. Of `?password=ab&cd=1` the driver is handed
  `cd`, and both warm-ups log an error that names it, the sync one where the
  host resolves. Written `%26` the whole of it is stripped.

**One more is open, and the rule does not cover it**
([#585](https://github.com/bgunyel/clause-and-effect/issues/585)): an unescaped
`/` in the username ends the netloc early, so of `postgresql://corp/usr:pw@h/db`
the database read holds the password, and `safe_target()` logs it. Reported
there too, and with no `@` at all: a `&` typed for the `?`,
`usr:pw@h/db&password=secret`, leaves the parameter in the database name.

The model call's own failure path withholds an unrenderable message the same
way; its `error_message` is otherwise unredacted. See §*Schema*
([#563](https://github.com/bgunyel/clause-and-effect/issues/563)).

**Every failed read is a warning with its own message**
([#546](https://github.com/bgunyel/clause-and-effect/issues/546)). One exception
type covers unlike causes. A pin read whose git does not know a commit and one
whose git timed out both raise `ValueError`: the first says the clone lacks a
commit, the second that the machine or the filesystem is stuck. Once per type,
only whichever came first was explained, and the report's *2× ValueError* could
not say which happened, or that both did. So each failed read logs one warning,
`Call log read failed (<what>) at <target> — <type>: <message>.`, redacted as
above and without the sentence about further failures. An interrupted read is
one failed read (#526) and is warned of each time too; its message is usually
empty. Writes, interrupted writes included, are as above, and a failed read does
not use up a write's first warning. Counting and the report line did not change.
Bertan's call, 2026-12-23. **What it gives up:**

- With the database down, a script that runs all ten acceptance reads logs ten
  similar warnings where it logged one. A warning is not one line: the message
  `redact` returns keeps SQLAlchemy's statement and background link. Over the
  seven descriptive reads and the sweep's two, a statement refused over a fake
  engine logged 5 to 8 lines each; the identity floor's refused connection, on a
  closed port, logged 3 (2026-12-23).
- Whatever the line lets through, every failed read lets through, not only
  the first of a type. That is the password text of the accepted gaps above
  ([#566](https://github.com/bgunyel/clause-and-effect/issues/566)), the open
  one ([#585](https://github.com/bgunyel/clause-and-effect/issues/585)), and a
  value the main error line quotes (*Known gaps*).
- The exit report still says only the type and its count. The warnings above it
  tell two causes apart only where what `redact` keeps differs: two errors that
  differ after the driver's main line read the same, and an interrupted read's
  message is usually empty.
- The sweep can repeat itself. A failed `pending_enrichment` ends the sweep, so
  that is one line. A failed `newest_pending` is read again at the next need.
  Measured over a fake log in which that read always fails and an endpoint that
  fails every fetch, sync and async, 2026-12-23: a pass of 100 rows with ids
  read it once, and a pass whose rows after the first two have blank generation
  ids read it 99 times. Since #469 no new row carries a blank id.

Two other choices were on the table and were not taken: keying *first of its
kind* on the act as well as the type, which does not separate two causes inside
the pin read, and a `ValueError` subclass for the timeout, which fixes only that
pair.

**A model call whose own set-up failed is logged every time too**
([#491](https://github.com/bgunyel/clause-and-effect/issues/491)). When the
storage layer does not import, or the gate raises, `llm_call` and
`llm_call_sync` warn once per call and make the call unlogged. The ledger may be
the module that did not import, so nothing counts these calls, and the lines are
the total. No call row is written. If only the recorder failed to import, the
seam's set-up succeeds, and the socket patch, unless the entry point opted out of
it, still writes the call's attempt rows, with a null `call_id`, so the bypass
count includes them. **The exit report then reads as
complete.** Its ledger line counts the writes that were attempted, and these
call rows never were: three model calls that lost all three rows reported *5 of
5 writes landed* (measured over a faked engine, on both seams). The
forgotten-context registers count judge calls and not rows, so their lines say
*written* of these calls too. The warnings are the only thing in the run's
output that says otherwise.

**An interrupt that lands in a statement is counted once, and propagates**
([#526](https://github.com/bgunyel/clause-and-effect/issues/526)). A
cancellation or a Ctrl-C is a `BaseException` and not an `Exception`, so the
nets of rule 1 do not take it, and must not: swallowing a cancellation is worse
than losing the row. One that reaches a net is re-raised as it arrived, with a
bare `raise`; one that was lost on the way there is the subject of the last
paragraphs of this section. Rule 2
still holds of what it interrupted, and until #526 it did not for reads, the
sweep's passes and the run's finish: the report said that no read or write had
been attempted. Where the count is made depends on the statement, so that no
two layers both count an interrupted one:

| interrupted | counted | where |
|---|---|---|
| a read, its shaping included | one failed read | the repository |
| an enrichment pass, before its commit or in its retry | one failed write, never retried | the repository |
| an enrichment pass, at its first commit | the same, after the line saying it *may have landed* (#465) | the repository |
| the attempt row, or the run row opened before it | one failed write | the socket |
| the run's finish | one failed write | the entry-point seam |
| the call row, or the run row opened before it | one failed write | the recorder ([#393](https://github.com/bgunyel/clause-and-effect/issues/393)) |

**Decision — Bertan, 2026-12-15.** Counting every write in the repository's
`_write` was rejected: every interrupted attempt would be counted twice unless
the socket's handlers were removed, and every test that fakes at the repository
boundary would bypass it. The price is that a new caller of a single-row write
has to bring its own count. An interrupted write is counted as failed whether or
not the server applied it, since nobody can confirm it. And the counting is
guarded (`src/call_log/counting.py`): if it raises, the loss is logged by exception
type and frames, and the interrupt still propagates.

**A Ctrl-C can still be miscounted, because the nets cover the statements and
not the bookkeeping around them**
([#550](https://github.com/bgunyel/clause-and-effect/issues/550)). Measured on
2026-12-21, by raising one at every line of the sync repository, the ledger, and
the seam and the socket where they count a write (the last row is #550's own
measurement), and on 2026-12-22 the same way through `llm_call_sync` and the
recorder:

| where it lands | what the report says |
|---|---|
| after a pass or a read has ended, well or not, and before the ledger has it, or between a pass's two tries | nothing of it, or part of the pass; no other fault is needed |
| after a model call has ended, and before the recorder has its row | nothing of the call, which was made and has no row |
| while the ledger is counting the outcome of the run's finish, of an attempt row or a call row, or of the run row opened before either | two writes for the one made |
| on the sync path, between two statements or while SQLAlchemy compiles one inside an `execute`, when the `ROLLBACK` that follows raises | the interrupt is swallowed, and a sweep pass is tried again; in the retry, a healthy row can be set aside as refused |

The first window is a few lines wide. The log writes that stood in it, before
the retry and before a failed commit's count, are now inside a net or a
`finally`, and a pass's landed writes are counted before its refused rows, whose
count logs. The second is the building of the call's row, which touches no
database. A cancellation reaches none of the first three, since there is no
`await` in them. Under `asyncio.run` the first Ctrl-C is a cancellation, and
only a second one is raised where it lands.

**The last row is accepted on the sync path** (Bertan, 2026-12-23). It takes a
Ctrl-C there and a failing `ROLLBACK` at once, and the remedy is to press Ctrl-C
again. The interrupt inside an `execute` and the row set aside were reproduced
on 2026-12-23, with the real `SyncCallLog` over SQLAlchemy and a wrapped
`sqlite3` connection. An interrupt while the driver runs a statement or a commit
is not lost: SQLAlchemy invalidates the connection and sends no `ROLLBACK`.

**A cancellation lost the same way is raised again, on the async path**
([#550](https://github.com/bgunyel/clause-and-effect/issues/550)). Over
`asyncpg`, SQLAlchemy loses one in two places: the pool's pre-ping, which rolls
back in a `finally` and reconnects when that fails, so that the method would
return success with nothing raised; and the `ROLLBACK` that closes a read, whose
failure replaces the cancel. `asyncio.timeout` and `wait_for` cancel once, so
the deadline was then spent and the judged call ran on without one. Every method
of `AsyncCallLog` reads the task's `cancelling()` on entry and raises
`CancelledError` if it has grown, whether the database work ended normally or
with an `Exception`. A cancel requested
before the method does not count, so the recorder still writes the row of a
cancelled call, and `uncancel()` is never called, so an outer deadline still
raises `TimeoutError`. The counts are those of the table of #526 above: one
failed read, and not also the error that replaced the cancel; one failed pass,
never retried, said as *may have landed* if it is noticed only after every write
of the first try executed; and nothing for a single-row write, whose caller
counts it.

**A count that grew does not say the cancel was lost.** `cancelling()` grows
when a cancel is asked for, not when it arrives. One asked for from synchronous
code with no `await` left, as `asyncio.run`'s SIGINT handler can, is still
pending at the check, and raising by hand then delivered it twice: once from the
method and again at the caller's next `await`, which may be in its cleanup. The
first version of #550's fix did that in all five methods, after the `await` that
closes the connection, and while a read shapes on the loop (found by #578's review,
2026-12-23). So the check now gives a pending cancel an `await` to arrive at,
`asyncio.sleep(0)`, and raises by hand only if nothing came. One asked for after
the check, while the method counts its outcome, is not raised by the method: it
is not lost, and arrives at the caller's next `await`.

The deadline's error then arrives late rather than never. Nothing here shortens
the wait inside the log's own database operation, and a cancel request the
server never answers still blocks. The two places were found on 2026-12-23
(SQLAlchemy 2.1.10, asyncpg 0.32.0, Python 3.13), with fake connections and a
toy wire-protocol server on loopback, neither of them Postgres or the Supabase
pooler and with no TLS, so **there is no figure for how often this happens**.

Two things about the boundary are worth stating, because both were wrong in the
first implementation and neither is visible from the outside. **The statement is
built inside the `try`** — the builders refuse a missing primary key by raising,
so with construction outside, a caller's bug was the one exception the policy let
through. And **the gate is checked before anything else**, so a process with no
`DB_URL` attempts nothing and reports nothing rather than counting misses it
never intended to make.

---

## Schema

Three tables. The draft proposed two; the retry finding added the third, and it
is the one that makes cost totals true.

**`llm_run`** — one row per **process**, not per script. `ComplianceAgent` inside
a long-lived server is not a script invocation.

| column | source |
|---|---|
| `run_id` | generated uuid; the join key |
| `entry_point` | caller, e.g. `probe_a2_stability.py` |
| `commit_sha` | the registered `code_version`: here `chunk_store.git_state` |
| `git_dirty_paths` | the registered `code_version`; JSONB, **departure 1** — the paths, not a boolean |
| `started_at` | the first row's build: the first call or attempt row of the run, not the seam's entry (§*The entry-point seam*) |
| `finished_at` | the entry-point seam, at a normal exit |
| `hostname` | for when runs come from more than one machine |
| `seam_matched` | the socket, written at `finish_run` by the seam — requests the patch matched over the whole process ([#15](https://github.com/bgunyel/clause-and-effect/issues/15)); null, like `finished_at`, on a run that did not finish, and null on a finished run whose patch never went on (opted out, or the install failed), where a 0 would be a count nobody took |
| `seam_unmatched` | the socket, written at `finish_run` by the seam — requests the patch saw and passed through uncaptured; null where `seam_matched` is |
| `created_at`, `updated_at` | **departure 4** — row lifecycle, on every table |

Created lazily by the first call or attempt row that needs it (`ON CONFLICT DO
NOTHING`), so no entry point has to remember to open one.

**`llm_call`** — one row per logical call, written by the wrapper.

| column | source | notes |
|---|---|---|
| `call_id` | generated uuid | what the contextvar carries |
| `run_id` | the run | |
| `stage` | call site | **nullable** — which call site made the call; not an eval concept (see below) |
| `case_id` | `with_case` | **nullable** — an eval concept, and the product path has none. **Namespaced** (#21, #435): a golden case's id, or `synthetic:<name>` for a probe's hand-written input, so a query must not join it against the golden set expecting every id to resolve |
| `model`, `channel` | the config entry | `channel` is the `structured_output` mode |
| `llm_server` | the config entry | `LlmServers.value` — who we bought the call from, **not** who ran it |
| `requested_provider` | the config entry | the routing constraint we sent, as JSON |
| `status` | wrapper | `OK` / `STRUCTURE_PROBLEM` / `TRANSPORT_PROBLEM`, the last for every invocation that raised, a timeout included. A row written before 2026-12-22 can hold `TIMEOUT`, which is no longer in the vocabulary ([#383](https://github.com/bgunyel/clause-and-effect/issues/383)) |
| `call_seconds` | wrapper | the bare invocation, timer stopped before the write, less the socket's attempt-write seconds (#432), floored at 0 with a warning ([#449](https://github.com/bgunyel/clause-and-effect/issues/449)) |
| `started_at` | wrapper | **departure 2** — places the call against the clock, not merely inside its run |
| `generation_id`, `cost`, `finish_reason` | `response_metadata` | **what the caller believed** — the last attempt only |
| `prompt_tokens`, `completion_tokens`, `reasoning_tokens` | `usage_metadata` | |
| `prompt_sha256` | wrapper | see *what is not stored* |
| `raw_output` | wrapper | failures only, **in full** |
| `error_type` | wrapper | the raised exception's qualified class name, verbatim, by `llm_attempt.error_type`'s rule; null on an `OK` call. A row written before 2026-12-22 holds the bare class name ([#383](https://github.com/bgunyel/clause-and-effect/issues/383)). `failure_kind` reads either |
| `error_message` | wrapper | on a failed call, `str()` of the raised exception, unredacted; `<message withheld: it could not be rendered as text>` where that raises; null on an `OK` call ([#563](https://github.com/bgunyel/clause-and-effect/issues/563)) |
| `metadata` | call site | JSONB, for whatever a site knows that has no column |
| `seam_matched` | the socket, through the call's context | `NOT NULL` — requests matched while this call was active; 0 is a real zero, and `llm_server = 'openrouter' AND seam_matched = 0` is headerless ([#34](https://github.com/bgunyel/clause-and-effect/issues/34)) |
| `outer_deadline_seconds` | `deadline_in_force` | the declared outer bound; null when declared none or undeclared, never 0 ([#385](https://github.com/bgunyel/clause-and-effect/issues/385)) |
| `outer_deadline_declared` | `deadline_in_force` | `NOT NULL` — `False` is *undeclared*, so a forgotten declaration never reads as *no deadline* |
| `request_timeouts` | the socket, through the call's context | JSONB `NOT NULL` — the distinct `request.extensions["timeout"]` values across the call's matched attempts; `[]` means no matched request |
| `created_at`, `updated_at` | the database | **departure 4** |

**Rendering a failure cannot replace it**
([#563](https://github.com/bgunyel/clause-and-effect/issues/563)). An
exception's `__str__` and `__repr__` are its own code, run here in a failure
path. `llm_call` and `llm_call_sync` render `error_message` inside a guard and
only when the log is on, so the exception that comes out is the one that was
raised and the failed call still has its row. That exception's message may not
render, so a caller that does a bare `str(exc)` on it raises in its own handler
([#581](https://github.com/bgunyel/clause-and-effect/issues/581)). The text for
a message that cannot be rendered is `redact`'s, restated in `src/call_log/call.py` because the wrappers
have to work when the storage layer does not import (#491): null would read as
an `OK` row and an empty string as an exception with no message.
`require_payload` quotes `parsing_error` in the message of the
`LlmResponseError` it is about to raise, so that rendering is not conditional on
the log; where its `repr` raises, the placeholder stands in its place and the
error is raised with the call's cost, generation id and reasoning tokens. The
two failure lines that name a module out of an `ImportError`, `_failed` and the
seam check in `src/llm/structured.py`, leave the module out where its name
cannot be read, truth-tested or formatted. All these guards catch `Exception`,
so an interrupt still propagates.

**Decision — Bertan, 2026-09-05: `stage` names the call site, not a position in
the judge's protocol** ([#8](https://github.com/bgunyel/clause-and-effect/issues/8)).
It always did. The protocol has three stages, A→B→C, and the judge's call sites
already pass **five** labels, because `A1` and `A2` are call sites inside one logical
stage rather than stages of their own: `stage_a.py` passes `"A"`, `stage_a1.py`
`"A1"`, `stage_a2.py` `"A2"`, `stage_b.py` `"B"` and `stage_c.py` `"C"`. The
product path's one call passes `stage='generate'` through `llm_call_sync()`
(#434). `call_site` would be the more accurate name; it was not bought, because
`llm_call` is wired at all five judge stages and the rename is an Alembic
migration bought for a naming improvement. The name is kept and paid
for with this definition instead. Nullability is unchanged — what was wrong was
the reason the table gave for it, not the word — so `stage` stays nullable for a
call site that names nothing, and no migration follows from the correction.

**`llm_attempt`** — one row per upstream HTTP request, written by the socket
patch. **This is the table that says what a call actually cost.**

| column | phase | source |
|---|---|---|
| `attempt_id` | 1 | generated |
| `call_id` | 1 | the contextvar; **nullable**, and **departure 3a** — no foreign key |
| `run_id` | 1 | the contextvar; **departure 6** — 3a makes `call_id` nullable, so this is the only path to the run |
| `seq` | 1 | order within the call |
| `llm_server` | 1 | **departure 3b** — the request URL; what the sweep filters on |
| `started_at` | 1 | **departure 2** — `seq` orders attempts within a call, this places them against the clock |
| `generation_id` | 1 | `id` in the response body, and nothing else — the id that resolves at `/api/v1/generation` |
| `generation_id_header` | 1 | the `x-generation-id` response header, **written always**, not only when the body has none |
| `served_provider` | 1 | resolved by the precedence below; who ran the machine |
| `served_provider_source` | 1 | `both_agree` / `both_differ` / `endpoints_only` / `body_only` — the observation state, not the source written |
| `served_provider_alt` | 1 | the reading that lost; populated **only** for `both_differ` |
| `model_alias` | 1 | `model` in the response body — the wire id, e.g. `minimax/minimax-m3` |
| `requested_slug` | 1 | `model` in the **request** body, read by the socket before the send; written on every attempt, no-response and raised ones included. The slug `ai_common` resolved the `ModelNames` value to (#387) |
| `system_fingerprint` | 1 | `system_fingerprint` in the response body; null on 15 of 16 captured bodies, and null means not reported. Printed by the acceptance read, never a gate (#387) |
| `endpoints` | 1 | `openrouter_metadata.endpoints` — `total` and `available`; JSONB, **header on** |
| `openrouter_attempt` | 1 | `openrouter_metadata.attempt` — `SMALLINT`, **header on**; OpenRouter's counter over upstream tries, never ours. A value past `SMALLINT` is written null with a warning rather than losing the row ([#449](https://github.com/bgunyel/clause-and-effect/issues/449)) |
| `metadata_header` | 1 | the request **as sent**, read after the socket's mutation step — `injected` / `caller_enabled` / `caller_other` / `absent`; `NOT NULL`, and *unknown* is unwritable (#34) |
| `http_status` | 1 | the socket |
| `error_type` | 1 | the raised exception's qualified class name, verbatim — `httpx.ReadTimeout`; null on an attempt that got a response, never classified at write time (#385) |
| `cost`, token counts, `finish_reason` | 1 | the response body |
| `native_finish_reason` | 1 | `choices[0]` of the response body, **with or without the header** |
| `generation_time` | 1 | `openrouter_metadata.generation_time`, **header on**; equal to the generation record's own value |
| `request_seconds` | 1 | measured at the socket |
| `routing_chain` | 2 | generation endpoint — JSONB, one object per **upstream try**, `provider_responses[]` verbatim |
| `latency` | 2 | generation endpoint; **not** `generation_time` — 718 ms against 780 ms on the same generation |
| `generation_record` | 2 | the generation endpoint body, archived whole — JSONB, 45 fields, not a cost source |
| `enriched_at` | 2 | null until a pass **stamps**; the terminal marker, and what the partial index is built on. Terminal except in one case: an overlapping sweep's answer may re-stamp an `UNREACHABLE` row, which rewrites this time to that answer's `now()` (#463) |
| `enrichment_outcome` | 2 | `FOUND` / `ABSENT` / `UNREACHABLE`; null exactly when `enriched_at` is null |
| `enrich_attempts` | 2 | int, not null, default 0 — how many passes' looks were written to this row. A look is counted only when its write matches the row, so a write that an overlapping sweep's stamp made a no-op adds none, and the count can fall short of the fetches made (#463). In no predicate |
| `last_enrich_attempt_at` | 2 | what the sweep's 60 s rate floor reads |
| `created_at`, `updated_at` | — | **departure 4** |

**Phase 1 is not the same as free.** Six of the phase-1 columns are written from
`openrouter_metadata`, which is present only when the request carried
`X-OpenRouter-Metadata: enabled` — measured absent from all three baseline bodies
and present in all three header bodies. *Phase 1* means the socket can write it
without waiting for the sweep; *header on* means there is something to write.
`native_finish_reason` is the one column this distinction was worth measuring
for: it is in `choices[0]` of every success, baselines included, so it is phase 1
with or without the header.

**`served_provider`'s precedence is a documented constant, not per-row data.**
`endpoints.available[].selected: true` → the top-level `provider` → and, as a
phase-2 **cross-check only**, the successful entry's `provider_name` inside
`routing_chain`. `openrouter_metadata.summary` is never parsed; it is a derived
string. The third reading is never written into `served_provider` — it arrives
after the column is already set, and reading it out of `routing_chain` costs no
column and structurally cannot overwrite `served_provider_alt`.

**Resolved is not tidied.** `served_provider` is stored *resolved* — the winning
reading of two — and still **verbatim**: resolution chooses which raw string is
written, and §*The LLM server is not the provider* forbids changing that string
once chosen. No case-folding, no alias table, on either reading. The two rules
meet without contradicting.

**`generation_id`'s precedence is also a constant, and has no `_source` column.**
Body first, header as fallback, and the two columns make provenance structural:
the column a value sits in *is* where it came from. The apparatus `served_provider`
carries was bought by an observed disagreement; here the disagreement rate is
**0 in 7** — one model, one provider, one region, one day — and a wrong id is
self-detecting at the join in a way a wrong provider name never is. A disagreement
shows up as two columns differing, which is queryable without new vocabulary.

**The `endpoints` column's shape is not fixed, and that is deliberate.** The
permaslug is hoisted to a sibling key **only when every entry carries the same
string**; when they do not — two spellings, or an entry whose `model` is
absent, `null` or not a string — the entries keep their own `model` key and the
sibling is absent. A reader tells the two apart by whether the sibling is
there, so the anomaly is carried in the data. One shape defeats that reading:
a pool that carries a `model` key of its own keeps it, nothing is hoisted over
it, and it reads exactly like a hoisted permaslug. Never observed; the socket
warns when it writes one, and the trade is stated in `socket_patch.pool_of`
([#449](https://github.com/bgunyel/clause-and-effect/issues/449)). It is not an `assert` — nothing in the call log
raises — and not a `WriteLedger` counter, which counts the writes that landed
and did not and the reads that ran and did not (#440), how the log itself fared,
and would acquire a second meaning with an opposite remedy. The socket names the model, the
row (`attempt_id` and `generation_id`, #449) and the distinct spellings in a `logger.warning`
(`socket_patch.pool_of`, #432). Measured cost of the degraded form:
**1,998 bytes against 988**.

**Order in `available` is preserved and is not a ranking.** Positions 0-4 were
stable across #13's three dumps and everything from position 5 moved. Reading
position as routing preference is reading noise.

**The column is named `endpoints`, not `candidate_pool`** — Bertan, 2026-11-30,
on [#427](https://github.com/bgunyel/clause-and-effect/issues/427). The name is
the wire key's, which three closed artefacts already spelled; the prose word for
it stays *pool*.

**`served_provider_source` is not derivable from `endpoints`, and it is not
redundant with it.** Two of its four values are unrecoverable from the stored
pool:

- **`body_only` is not the same fact as a null pool.** A null pool conflates
  three things — the attempt was not an OpenRouter completion, the header was
  off, or the header was on and `endpoints` was absent anyway. The third is not
  hypothetical: cache hits, 5xx and rate-limit failures are exactly where it
  lands, and those are the attempts #14 calls the interesting ones. The second
  is now readable from `metadata_header` (#34); the other two are not.
- **`endpoints_only` and `both_agree` are indistinguishable from the pool
  alone**, because `served_provider` is stored **resolved** rather than as the
  raw top-level `provider`. Nothing in the row says whether the body reading
  existed and agreed, or never existed.

Deriving the enum would make two unrelated columns load-bearing for a third's
meaning — *"both work by accident"*, in #14's words, which pre-refuted the
derivation before the pool was stored. **The pool is evidence, the enum is the
observation state, and provenance stays stored rather than inferred.**

The three vocabularies are plain Python `Enum`s beside the models —
`ServedProviderSource`, `MetadataHeader`, `EnrichmentOutcome` — written as
`.value` into text columns, for the reason §*No enum types in the database*
gives.

**The true cost of a call is `SUM(llm_attempt.cost)`, not `llm_call.cost`.** The
two are stored separately and deliberately: the gap between them is the
undercount this project has been publishing, and keeping both makes it a
measurable quantity per run rather than a suspicion. On the probe's first
scenario that gap was 67% of the call.

**Enrichment now attaches to the attempt, not the call**, since generation ids
are per attempt. That is a strict improvement: the routing chain of a *failed*
attempt becomes recoverable, and those are the interesting ones.

Nullability follows the existing `CallRecord` doctrine, which should be restated
in the tables' own comments: **every column is null for one reason only — the
provider did not report it — and null is never zero.** A call reporting
`reasoning: 0` did not reason; a call reporting nothing may have reasoned freely
and not said so, and the two must not average together.

**On a JSONB column that null has to be SQL NULL and not the JSON value
`null`**, and SQLAlchemy defaults to the second. Bare `JSONB()` binds Python
`None` as `'null'::jsonb`, which is a present value, so `IS NULL` does not find
it. Every JSONB column in `src/call_log/models/llm_log.py` is therefore built by
`_jsonb()`, which is `JSONB(none_as_null=True)`. On the two `NOT NULL` columns
the flag makes a stray `None` get refused rather than stored as `null`. Found in
review of #428: `enrich_attempt`'s absent `routing_chain` was processed to
`Jsonb(None)` (SQLAlchemy 2.1.4, psycopg). `test_db_models.py` pins the flag
per column and `test_db_repos.py` pins the processed bind value.

### No enum types in the database

**Decision — Bertan, 2026-08-26.** `status`, `llm_server` and `channel` are
text columns. The enumerations are defined in Python and enforced by the
repository classes, which are the only code that writes to these tables.

The flexibility this buys is specific rather than general. A Postgres enum type
is the wrong shape for values that change with the roster: adding one means
`ALTER TYPE … ADD VALUE`, which historically could not run inside a transaction
and therefore does not sit comfortably in a migration, and **removing** one is
not supported at all. A panelist gains a channel, a provider is added, a new
status is distinguished — each of those becomes a migration against a live
instance, in exchange for a constraint the repository layer already applies at
the only point rows enter.

Two conditions make it safe, and both must hold. Every write goes through a
repository — no ad-hoc inserts from a script, no ORM session handed out. And the
Python enums are the single definition, so a value cannot be spelled two ways in
two places.

#### The enums are `ai_common`'s, and the column stores `.value`

**Decision — Bertan, 2026-08-26.** `llm_server` takes its values from
`ai_common.enums.LlmServers` and `model` from `ai_common.enums.ModelNames`.
Both columns are `String`, and **the repository writes `.value`** —
`'openrouter'`, `'deepseek-v4-flash-0731'` — reconstructing the member on read
with `LlmServers(value)` / `ModelNames(value)`, which raises `ValueError` on an
unknown string. That is the right failure: a row written by a newer roster and
read by older code should stop, not silently degrade.

**`.value` has to be spelled out because every convenient alternative is wrong,
and two of them are wrong quietly.** Measured 2026-08-26 — neither enum carries a
`str` mixin:

```
ModelNames | mro: ['ModelNames', 'Enum', 'object']
  .value = 'deepseek-v4-flash-0731'
  str()  = 'ModelNames.DEEPSEEK_V_4_FLASH_0731'
  == its own value -> False
```

So:

- **`str(member)` and f-strings yield `ModelNames.DEEPSEEK_V_4_FLASH_0731`**, not
  the model id. A column filled that way looks populated and joins to nothing.
- **`member == 'deepseek-v4-flash-0731'` is `False`.** Any query or test that
  compares a read-back column against a member rather than against `.value`
  fails without saying why.
- **`sqlalchemy.Enum(ModelNames)` stores the member's `.name`**, not its value —
  and its native form would create the database enum type the decision above
  forbids.
  It is the obvious-looking choice and it is doubly wrong here.

Passing a member straight into a `String` column is the one failure mode that is
loud: the driver cannot adapt it and raises. The three above are the ones to
guard with a test.

#### The LLM server is not the provider

**This is the distinction the whole log turns on, and it is easy to lose because
the same company appears on both sides of it.** Stated by Bertan, 2026-08-26.

- **The LLM server** is who we buy the call from — whose API key we hold, whose
  endpoint we hit. `LlmServers`: OpenAI, OpenRouter, Groq, Ollama, Anthropic,
  Google. It is a commercial and configuration fact, known before the call is
  made, and it is ours.
- **The provider** is who runs the machines the model executed on. Venice,
  Parasail, CoreWeave, Azure, Together. It is a runtime fact, decided by the
  server after we asked, and until 2026-08-25 nothing recorded it.

The same entity occupies both roles, which is exactly why one word cannot serve
for both. GPT-5.6 Luna Pro through our OpenRouter key today lists **OpenAI,
Azure and Azure (EU)** as its providers — so `llm_server = 'openrouter'` with
`served_provider = 'OpenAI'` is a normal row. The same model through our OpenAI
key is `llm_server = 'openai'`. Both rows say "OpenAI" somewhere and they are
not saying the same thing: one names our supplier, the other names the machine.

**The original column name here was `provider_api`, and it was wrong** — it used
*provider* for the server concept, which is the confusion it most needed to
avoid. Renamed to `llm_server` on 2026-08-26.

Three consequences follow:

**The two columns have different vocabularies, and only one is ours.**
`llm_server` is `LlmServers.value` — a closed set we control. `served_provider`
is whatever string OpenRouter puts in the response body, from a catalogue we
neither own nor can enumerate, and new providers appear in it without notice. So
`served_provider` is **not** enum-backed, and no validation should pretend
otherwise; an unrecognised provider name is a fact about the world, not a bad
row.

**`served_provider` is stored verbatim — free text, and never reconciled with
`LlmServers`.** Bertan, 2026-08-26, and it is a rule with no exceptions rather
than a default with sensible ones.

The temptation arrives precisely when the string looks familiar. OpenRouter
returns `OpenAI`; `LlmServers.OPENAI` exists; mapping one to the other looks like
tidying up. **It is not, and there is no special case for providers that happen
to appear in our enum.** The resemblance is a coincidence of company naming, not
a relationship between the two columns — one names a machine operator chosen at
runtime, the other names a supplier we hold a key with, and a string collision
does not make them the same fact.

So: no case-folding, no trimming, no whitespace normalisation, no alias table, no
`CHECK`, no foreign key. If OpenRouter sends `OpenAI` on one call, `Open AI` on
the next and `Open Ai` on a third, **all three are written as they arrived** and
none is corrected. That inconsistency is itself data about their catalogue, and
it is the kind of thing this log exists to be able to notice.

**The argument that settles it is directionality.** Normalising at write time is
lossy and irreversible — once `Open AI` has been rewritten to `OpenAI`, no query
can recover what the provider actually said, and the row stops being a record of
the call and becomes a record of our opinion about it. Normalising at read time
costs nothing and can be revised: a view, or a mapping applied in a report, with
the raw column still underneath it.

The visible consequence is that `GROUP BY served_provider` can return several
rows for what a person would call one company. **That is the correct behaviour**,
not a bug to be fixed at the write path.

**`served_provider` is null when the server does not report one**, which is
every server except OpenRouter. That is the null doctrine applied unchanged —
null means not reported — and it is not a gap to be filled. Writing `'openai'`
into `served_provider` for a direct OpenAI call would be inventing a
measurement: we would be asserting which machines ran it, which the response
never told us. `llm_server` already answers that question as far as it can
honestly be answered.

**A single-provider row and a routed row are distinguishable, and must stay so.**
`llm_server='openai'`+`served_provider=NULL` and
`llm_server='openrouter'`+`served_provider='OpenAI'` describe genuinely
different situations — the second went through a router that could have chosen
Azure instead, and on the next call might. Collapsing them would erase precisely
the variance this log was built to expose.

#### The reports and the log spell model names differently

**Noted, not resolved**, and there are four spellings rather than two.

| spelling | where |
|---|---|
| `DEEPSEEK_V_4_FLASH_0731` | every committed report — `probe_a2_panel.short_name` writes `str(model).split(".", 1)[-1]`, the member **name** |
| `deepseek-v4-flash-0731` | `llm_call.model` — `ModelNames.value` |
| `deepseek/deepseek-v4-flash-0731` | `llm_attempt.model_alias` — the wire id, and what `openrouter_metadata.requested` echoes back |
| `deepseek/deepseek-v4-flash-20260731` | the **permaslug**: `endpoints.available[].model`, `routing_chain[].model_permaslug`, and `generation_record`'s `data.model` |

The first two differ by case and separator, the second and third by the author
prefix, and the third and fourth by the date form — `0731` against `20260731`.
Only the first pair is recoverable in code: `ModelNames(value).name` returns the
report's spelling. The permaslug is OpenRouter's and is recoverable from nothing
we hold; it is stored because it arrives inside three JSONB columns, not because
a column was added for it. The hoisting rule keeps it **once per attempt** in
`endpoints` rather than once per pool entry.

`model_alias`'s source in the `llm_attempt` table stays correct and is not the
thing being corrected here. What is new is that the log itself now holds two of
the four, so *the reports and the log* understates it: **anything that reads the
pool, the chain or the archived record gets a different string for the same
model than the column beside it does.**

No column is being added and no mapping is being written. It is recorded because
the failure it causes is a human one: someone greps a report's model name against
the log, gets nothing, and concludes the run was never logged. That failure now
has four doors instead of two.

The second row was read off the installed enum on 2026-11-30 —
`ModelNames.DEEPSEEK_V_4_FLASH_0731.value` is `deepseek-v4-flash-0731` — rather
than inherited from the two code comments that said so. It was not read off an
`llm_call` row: none had been written when this was recorded.

### Cost is read, never computed

**Decision — Bertan, 2026-08-26.** Every `cost` in these tables comes from the
provider's own metadata. It is never derived from token counts and a price
table, even though `ai_common.calculate_token_cost` exists and the non-OpenRouter
providers all report input and output tokens.

**For OpenRouter that utility is structurally unable to be right.**
`price.py:47` reads `PRICE_USD_PER_MILLION_TOKENS[model_provider][model]` — one
price per model id, keyed on *our* provider, which is `openrouter`. But the price
of `minimax/minimax-m3` is whatever Venice, CoreWeave or Parasail charged for
that particular call, and which of them answered is the entire subject of this
document. A single static number cannot represent a quantity that varies per
call. Provider prices also change over time, so even a table that distinguished
upstream providers would be right only until it wasn't, and silently wrong
afterwards.

The consequence is stated rather than discovered later: **a provider that does
not report a cost yields a null cost, and that null stands.** It is the same
doctrine as everywhere else here — null means the provider did not say — and
back-filling it by multiplication would replace an honest gap with a number that
looks like a measurement and is not one. If a computed estimate is ever wanted,
it belongs in a separate column that says so in its name.

Nothing in the repository computes a cost with `calculate_token_cost` today.
`gdpr_test_data_generation.py` imports it and never calls it. Should anything
start reporting a computed cost, whether that figure is trustworthy is a
different question and belongs in `todo.md`.

### Not every call is an OpenRouter call

The product path can run Groq, OpenAI or Ollama through `ai_common`, and those
return no `gen-…` id and, per the section above, often no cost either.
`llm_server` exists so the enrichment sweep can filter on it. Without that
filter the sweep would query `/api/v1/generation` forever for ids that were never
OpenRouter's, and trap 4 would then mark them swept-and-empty — true, and
useless.

What those bodies do carry, column by column, was read out of each provider's
own documentation in
[`docs/research/non-openrouter-response-bodies.md`](../research/non-openrouter-response-bodies.md)
(issue #10). Its first finding bears on the path filter described above:
`ai_common.llm.get_llm` builds a different client per server, and three of the
five it charts — OpenAI, Ollama and Anthropic, leaving Groq and vLLM — do not
use `/chat/completions` at all, so a filter on that path would see almost none
of this project's non-OpenRouter traffic as it is wired today. Five, not the
enum's seven: `OPENROUTER` is the baseline the others are measured against, and
`GOOGLE` was outside that ticket's scope and is uncharted. That
is a reading of the installed package and of published documentation, not an
observation of the wire — the research document marks which claims are which,
and nothing in this design is revised on the strength of it until the
observations it lists have been made.

### The enrichment sweep

A row is written immediately with everything the socket saw, and completed
later — at the end of the script, or the next day, or never — by a sweep that
fetches `GET /api/v1/generation?id=<generation_id>` for attempts whose
enrichment is still null. **Built (#436)**: `src/call_log/sweep.py`, over the
statement builders in `src/call_log/repos/statements.py` and the repositories'
`pending_enrichment` and `enrich_attempts`. The query form is the one that
resolves: the path form `/generation/{id}` answered 404, live on 2026-12-01,
for an id the query form found — so the observations README's
*`GET /api/v1/generation/{id}`* is wrong, and stands as history.

```
SELECT attempt_id,
       COALESCE(generation_id, generation_id_header) AS generation_id,
       started_at < now() - interval '24 hours' AS past_bound
  FROM llm_attempt
 WHERE enriched_at IS NULL
   AND (generation_id IS NOT NULL
        OR generation_id IS NULL AND generation_id_header IS NOT NULL
           AND (http_status IS NULL OR http_status = 200))
   AND llm_server = 'openrouter'
   AND (last_enrich_attempt_at IS NULL
        OR last_enrich_attempt_at < now() - interval '60 seconds')
 ORDER BY last_enrich_attempt_at ASC NULLS FIRST, started_at LIMIT 100
```

**Body first, header as fallback** (#467, #520). A row is pending when it
carries a body id, or when it carries only the `x-generation-id` header's and
either got no response or got a 200. *No response*: the status line and headers
arrived and the body read raised, so the socket wrote `http_status` null
(§*Headers on a raised body read*). Such an attempt may have been billed, and
until #467 it was never fetched, stamped or counted. *A 200 with no usable
body id*: a non-streamed body with no `id`, or with an empty or blank one, which
#469 reads as absent. Until #520 its header id was never asked. The id
fetched is the body's when both are present. Writes are keyed
by `attempt_id`, so stamping and deferring are unchanged, and so are the floor,
the order and the give-up bound. The control (`newest_pending`) uses the same
rule and the same id.

**Whether a header-only id resolves at the endpoint is unobserved**, and the
rule does not depend on it. If it does not, the endpoint should answer
*Generation <id> not found*, as an unknown well-formed id did live on
2026-12-01, where only a malformed id drew a 400; and a header id has the body
id's format, the two having agreed on all 7 attempts carrying both on #23 §7's
evidence (`reads.IdAgreement`). The row is then deferred inside the give-up
bound and stamped `ABSENT` past it, a true record where there was none. Were
it answered in some other shape, a pass whose control of last resort
(`newest_pending`) was a header-only row, a 200 among them since #520, would
stop as if at an outage, deferring and stamping nothing: a trade taken with
#467's brief, on the loud side. Observing it needs a paid call whose row carries
the header id alone, which is a probe of its own.

**A header-only row is taken when it got no response or a 200**, and
`http_status IS NULL OR http_status = 200` is the term that decides it. 200
exactly, not the 2xx range. Two decisions are recorded, the trades taken
knowingly:

1. **A 400 stays out.** It carries a header id, but #23's paired control
   measured that the endpoint holds nothing for a 400'd generation. Taking it
   in would re-fetch a measured negative every sweep for 24 h.
2. **A 200 is taken, streamed or not** (#520). A future `stream=True` caller's
   200 has a status, the header id and no body id, the shape a non-streamed
   body with no `id` leaves, and nothing on the row marks it as streamed
   ([#449](https://github.com/bgunyel/clause-and-effect/issues/449)). So a
   rule keyed on 200 takes both. A streamed 200 has the header id as its only
   id too. No caller under `src/` streams today.

Every other header-only row that kept a status stays out — a 429, a 502, any
status that is not 200 — with no reason recorded for any of them; taking one in
would be a decision of its own.

**Why the 200 is taken** (#520, decided at triage, 2026-12-15). #467 took the
raised-body row in because it may have been billed and was never fetched,
stamped or counted, and a completion answered 200 has the stronger claim. The
one exclusion with a recorded reason, the 400, rests on a measured negative,
and nothing comparable has been measured for a 200. If the header id does not
resolve, the row is stamped `ABSENT` past the give-up bound. **Before #520** a
200 with no body `id` was never fetched or stamped, and only
`reads.generation_id_agreement`'s `n_header_only` counted it. One whose body
`id` was `''` was the same from #469; before that it was pending by the `''`,
took `NO_ID` and was stamped `UNREACHABLE` past the bound. No 200 with a
missing or blank body `id` has been seen on the wire.

**A 400 whose body read raised is taken in.** The socket writes `http_status`
null whenever the body read raised, status line or not, so that row is the
shape a raised 200 is, and taking the 200 takes it. It is fetched every sweep
for 24 h and then stamped `ABSENT`: a true record, at the cost trade 1 avoids
for a 400 that got its body. None has been seen live.

The query's `WHERE` **implies** `ix_llm_attempt_pending_enrichment`'s rather
than equalling it: the floor is query-only, because `now() - interval` is not
immutable and Postgres refuses it in an index predicate, so the index keeps the
predicate it was created with. The id disjunction is in both since revision
`9e4a467c0d21` (#467), and its 200 since `b7d3e1a5c942` (#520), equivalent
rather than spelled alike: the compiled query renders the outer `OR` without
inner parentheses, and the index text wraps the `AND` arm in them. That
implication holds once both revisions are applied; until then, the *Applied*
row says what the live index does. The floor's and the bound's constants are
spelled inline, so a compiled-SQL test reads them and a 60 s → 60 h or
24 h → 24 s mutation goes red. The status 200 is inline for that reason and for
a second one: a partial index is used only where the planner can prove the
query implies its predicate, and in a generic plan it cannot from a bind
parameter (footer, 2026-12-23).

**Least recently looked at first** — never-looked rows ahead of every looked
one, then by the last look, then oldest — so that every row a pass writes goes
behind every row looked at before it. Until #436's review round 2 the order
was `started_at` alone, and a row with a lasting condition of its own — a
status about that generation, a record the database refuses — came first in
every pass and ended every pass: one row stopping the sweep for good, measured
by the review as 0 of 3 younger rows ever found. `NULLS FIRST` is spelled
because Postgres sorts nulls last ascending. One pass's looks share one
`now()`, the transaction's, so rows looked at together keep their age order.

**Both**, per decision 18: every entry point's seam runs **one pass** at a
normal exit (§*The entry-point seam*), and `python -m src.scripts.enrichment_sweep
[--passes N]`, which enters the seam itself, mops up rows still inside the lag
and any backlog one pass did not reach. The working set is **global**, not per
run, so any exit sweeps any process's pending rows. The sweep is idempotent
and interruptible: a pass interrupted before its commit never commits, so it
degrades to *run it again*; one interrupted at its commit may have landed, and
is counted as failed (#526, as #465 counts a commit that failed). And a row that
is never enriched is still a true record of what was
known at call time — which, since 2026-08-26, includes the served provider.

**The exit pass runs under a wall-clock budget, the command under none**
(#468). `FETCH_TIMEOUT` (10 s) bounds each phase of a fetch, not the fetch, and
nothing bounded a pass, so an endpoint answering each phase just inside the
limit could hold any entry point's exit, the product CLI's and
`index_documents`'s included, for minutes after its work was done. The seam now
passes `sweep.EXIT_BUDGET`, 45 s on a monotonic clock from the sweep's start,
derived from a timing (`docs/eval-reports/2026-12-07-generation-fetch-timing`).
An exit pass fetches up to 100 rows, each once, and they are costed as first
lookups: a record asked again is cached at about 0.04 s. An id asked a second
time in the pass — by a control, or by a row a control asked first — costs less
if it is a record. A row an earlier sweep asked minutes before may be cached,
which makes it cheaper, not dearer. A client's first cold fetch was slower than
the rest, 0.52 s to 2.13 s, median 0.61 s (n=7) against 0.32 s after it, and
not for the connect: two runs' first fetches, of cached records on a new
client, took 0.08 s and 0.14 s, connect included. The 42 cold record fetches
after the first averaged 0.3915 s, the slower of the two answers (the 404s
averaged 0.26 s, n=150). A pass of 100 cold records, one first fetch at the
slowest seen and 99 at that mean, comes to 2.13 s + 99 × 0.3915 s = 40.89 s,
rounded up to 45 s, which leaves about 4.1 s. The clock starts at the sweep's
start, so resolving the key, building the client, the read of the pending rows
and, when a control needs it, the read of the newest pending row run on it too;
none of them was timed. **Controls are knowingly left out of it.** A control is
asked only while a failure waits for one: mid-pass after two failures in a row,
one per such pair, and at the end of a pass for a lone last failure that is
past the bound, when an id has been answered. So a healthy pass asks none, and
a pass asks at most 50. A control is either a row not yet asked in the pass,
the newest pending row or a later one, which is a first ask like any row's; or
the last id the pass answered, asked again, which the cache serves if it was a
record and not if it was a 404, since the 404s show no cache. So a pass with
failures is cut sooner, which leaves rows pending and stamps none. The budget
is checked in each fetch before its request, and before the read of the newest
pending row that a control may need; only a request made is counted as fetched,
and the budget bounds the one in flight — `asyncio.timeout` on the async path,
each phase's timeout shrunk to what is left on the sync one — and **a fetch it
cuts is neither an answer nor a failure**: its row is written nothing, and a
failure waiting for it as a control stays deferred, so the budget never stamps
a row `UNREACHABLE`. The pass commits what it had, no pass follows, and the
exit's *Enrichment sweep* line says *Stopped: the sweep's budget of 45 s was
spent*. Only the budget's own expiry is a cut; a Ctrl-C still propagates. **The
trade, taken knowingly:** the sync path caps each phase, not how many reads a
fetch takes, because `httpx`'s sync client has no total deadline, so a server
that trickles bytes holds a sync exit past the budget. The judge's entry points
are async and do not have that gap.

**The second trade, taken knowingly: a name lookup is bounded on neither path**
(#518). The endpoint's host is resolved while connecting, and neither the phase
timeout nor the budget reaches the `getaddrinfo` doing it, so what bounds it is
the resolver. On the sync path it blocks the connect, and the sweep returns
late. On the async path it runs on the loop's default executor: the await is
abandoned, by the connect timeout or by the budget, and the sweep returns, but
a lookup still running then runs on until the process joins it. `asyncio.run`
waits up to 300 s for it, and `concurrent.futures` then joins it again as the
interpreter shuts down, with **no timeout**, so the judge's exit is held for
the lookup's whole duration and 300 s is no cap. A Ctrl-C does not free either
path at once: the sync path acts on it when the lookup ends, however many are
sent, and stops the sweep there; the async path takes three to leave during the
sweep, and two once it has returned. Measured on 2026-12-23
(`docs/eval-reports/2026-12-23-sweep-name-resolution`) against a real resolver
asking one nameserver that never answered. All of `resolv.conf` sets how long a
lookup takes, the search list too: at glibc's default `timeout:5 attempts:2`,
10 s with no search domain and 20 s with one; at `timeout:30 attempts:2` with
none, 60 s. A patched `getaddrinfo` held an async exit 330 s. It is narrow
because the client is one per sweep with keep-alive, so a healthy sweep looks
up once and once more per reconnect, and a resolver that caches should answer
an exit that follows the run's own calls to the host — expected, not measured.
No stall at a real exit has been observed. A lookup that *fails* is paid again
by every fetch, three in an outage: a sync exit pays 30 s for three 10 s
lookups, inside the budget, and 60 s for three 20 s ones, past it. Fixing it is
not decided; #518's measurement is what a decision would start from.

**Its fetches log no `httpx` line below WARNING** (#466). `httpx` logs one
`HTTP Request:` line at INFO per request, so under `setup_logging()` a pass
over 100 pending rows printed 101 lines — measured at #466's triage, with a
fake log and `httpx.MockTransport` — between the entry point's output and the
exit report. Both the exit pass and the standalone command run the sweep
inside `quiet_httpx()` (`src/call_log/quiet.py`), which holds the module-global
`httpx` logger at WARNING or above and puts its level back afterwards, raised
or not; `httpx` has no logger per client to configure instead. `httpcore` is
left alone: it is its own logger, not a child of `httpx`, and it logs at DEBUG
only, so it is silent at the INFO every entry point runs at — but under a root
at DEBUG, which `setup_logging(level=…)` accepts and no caller passes, a fetch
in the block still prints its connection events, 12 for one request against a
local server (measured in #513's review round 2, and again by its fixer). The
sweep's own report line and warnings come from its own logger and are
unchanged.
Requests made outside a sweep still log their line — an entry point's body's,
made and waited for before the exit pass — but not one made during the block
by a task or thread the body left running, since the logger is the process's;
and in the standalone command the sweep is the body, so its requests are the
ones quieted.

The sweep is **exhaustive** — no sampling draw, because a draw makes
`enriched_at IS NULL` mean *unswept or never drawn* and needs a third state to
separate them, which is the corruption the outcome column exists to remove.

A pass either **stamps** or **defers**, and they are different statements
(#23). `enrich_attempt` stamps: `enriched_at` and `enrichment_outcome`
together, always. `defer_enrichment` is the second builder, not a relaxed
first one, because the first's stamp is trap 4's guarantee. Both increment
`enrich_attempts` in the database and set `last_enrich_attempt_at`. A deferral
and an `UNREACHABLE` match only a row no pass has stamped. An answer, `FOUND` or
`ABSENT`, also matches a row stamped `UNREACHABLE` (#463, §*The enrichment
sweep*). So of two concurrent stamps the second is a no-op, unless it is an
answer landing on an `UNREACHABLE`. What each answer becomes:

| answer | inside the bound | past it | the pass |
|---|---|---|---|
| 200, the record of the generation asked for (`data.id`) | `FOUND` | `FOUND` | goes on |
| 404, exactly the endpoint's *Generation <id> not found* for the id asked | deferred | `ABSENT` | goes on |
| refused — 401, 402, 429 | deferred | deferred | **ends** |
| failed — any other status (a 5xx, a 400, a 403), any other 404, a 200 that is not a record or is another generation's, an empty id (never asked; only a row written before #469 holds one), or no answer (any `httpx.RequestError`) | deferred | `UNREACHABLE` if the endpoint answered a fetch after it, else deferred | goes on; **ends** when the endpoint fails the control too |

- **`FOUND`**, at any age, writes `routing_chain` (`provider_responses[]`
  verbatim), `latency` and `generation_record` (the whole body). A promoted
  column is written only when the value has the column's type — a string
  bound to `latency` would have the row's write refused and set aside, and
  the finding lost — and the whole record is archived either way and wins any
  dispute.
- **A deferral** writes no stamp. A success swept inside the availability lag
  would otherwise lose its routing chain permanently, and the row would then
  read *swept, nothing there* — indistinguishable from the truthful version of
  itself.
- **Past the bound**, a stamp records what the pass actually saw. Never
  `ABSENT` for a row the sweep did not reach — that would assert the endpoint
  answered when it did not — and so a row a pass did not fetch, because the
  pass ended before it, is written nothing.
- **A refusal is about the key, never the row**: 401, 402 and 429 say so by
  definition — no key, no credit, too fast. It never stamps, even past the
  bound, where `UNREACHABLE` would turn a key we can fix into a permanent
  verdict; and every later fetch would be refused alike, so the pass ends.
  Only those three: until review round 2 every status but 200, 404 and 5xx
  was a refusal, so a 400, 403 or 410 about one generation — a key since
  rotated is one plausible source — ended every pass on its row (F2).
- **A 404 is an answer only when it is exactly the endpoint's** (rounds 4 and
  5, C2): `{"error": {"message": "Generation <id> not found", "code": 404}}`
  for the id asked. Every 404 of the endpoint observed is — three inside the
  lag on 2026-09-05 and an unknown id on 2026-12-01 — while the path form and
  an unknown route answer `"Not Found"`. Any 404 stamped `ABSENT` past the
  bound until round 4, so a route, proxy or CDN answering 404 to everything
  would have stamped a backlog *permanently gone*. Round 4's check — the id
  anywhere in the message — still stamped a 404 echoing the URL `ABSENT`, and
  any 404 for a row with an empty id; both measured in round 5. **A 200 is a
  record only when its `data.id` is the id asked**, for the same reason: one
  archived record shows it, and a record that is not this generation's would
  be stamped `FOUND` for good. A row with an empty id is never asked; since
  #469 the socket writes a blank id as null, so only a row written before it
  holds one. **The trade:** a rewording of the 404, or records
  named otherwise, turns every such answer into a failure — young rows are
  deferred as before, a past-bound row is stamped `UNREACHABLE` rather than
  `ABSENT` or `FOUND`, and passes stop on failed controls — loudly, each row
  and stop saying why at every exit, with the 24 h bound as the time to notice
  before anything is stamped. Where an answer can be misread either way, it
  is misread toward the loud one.
- **A failure is judged by the fetch after it**, because one fetch cannot say
  whether it is the row's or the endpoint's. Answered — a record or a 404 —
  the failure was the row's, and past the bound it is stamped `UNREACHABLE`.
  After a second failure in a row the pass asks again for the id it last saw
  answered: answered, both failures were their rows' own; failed, the fault
  is the endpoint's, both rows are deferred and the pass ends, so an exit
  during an outage waits out three timed-out fetches and not a hundred — each
  timed out per phase by httpx, not by a deadline on the whole fetch. With
  no answered id yet in the pass, the control is the newest pending row, read
  once a sweep, and failing that the pass's last row (round 4, C1): until then
  two such failures ended the sweep, and the review measured three sweeps lost
  behind a never-looked block of six 403s. The newest row was written after
  any block old enough to come first, so it reaches past a block of any
  length; if that row fails on its own account, every sweep that meets a head
  pair stops until a newer row is written. A failure with no row
  after it gets one control fetch too, only when it is past the bound. Until
  review round 3 (F8) the second failure ended the pass with no control, so
  two rows failing for good side by side — or a block of them, as a rotated
  key would leave — kept one look time, stayed adjacent in every later order,
  and were never stamped: measured live by the review, six sweeps, both rows
  49 h old, six looks each, no outcome. Before round
  2 a 5xx past the bound was stamped on sight and the pass went on, so one
  outage stamped every past-bound row of a pass `UNREACHABLE` — five of five,
  as the review measured it — and *no answer* ended the pass but stamped its
  row, one more per exit for as long as the outage lasted (F1).
- **The trade, taken knowingly.** The control separates the row from the
  endpoint, not a blip from a lasting fault: a transient failure of one
  past-bound row while the next fetch is answered is stamped `UNREACHABLE`
  from that one observation. Telling them apart would mean looking at the row
  again later, which is a try count, and a try count was rejected for the
  give-up bound (next paragraph). It is bounded to rows already 24 h old and
  failing at the very fetch that looks at them. The other side of it: a
  failure alone in its pass is never stamped, and is asked again once a
  sweep, behind every other row, until a pass that also holds an answered row
  judges it. A *200 that is not a record* is a failure
  like the rest; until round 2 it had its own row and was deferred for ever.

**One transaction per pass, all or nothing** — the one place the repositories
leave `AUTOCOMMIT`. A pass that half-landed would leave rows stamped whose
siblings' findings were lost, and trap 4 makes a stamp permanent (except an
`UNREACHABLE`, which an overlapping sweep's answer may replace: #463). **A pass
that failed before its commit is tried once more, each write in a savepoint**
(review round 2, F4): a write refused there is rolled back to its savepoint
and **set aside** — its row is written a deferral instead, the look and no
stamp — and the rest of the pass commits, still in one transaction, all or
none. Before, one row the database could not take rolled back every pass it
was in, for good. A deferral binds only the row's id, so a refused deferral is
the database's fault, not the row's, and loses the pass; a pass that did not
land ends the sweep, since the next would fail alike. So does one whose commit
was not confirmed, below, though its next pass may well land. Both report
`written` 0; the repository marks the unconfirmed one, and the sweep's
*Stopped:* line says which of the two it was (#511). The standalone command
takes the failure behind either as accounted for, and does not warn of it a
second time. The savepoints cost two round trips a write, paid only after a
failure.

**A pass whose commit fails is not tried again** (#465). The retry above starts
only on a failure before every write has executed — a write's execute, or its
builder refusing — never on one at the `COMMIT`. A commit can fail at the client
after the server applied it, its acknowledgement lost on the wire, and a retry
then ran every write a second time: the stamps matched nothing, but each
deferral incremented `enrich_attempts` again, a look that never happened, in a
record that cannot be rebuilt (#23). F4 loses nothing by it, since a JSONB
refusal fails at the execute. Such a pass is counted as **one failure** with
nothing written and ends the sweep, **whether or not it landed**: when the
commit did apply, the ledger reports a failure for a pass that landed, on
purpose, because an outcome nobody can confirm must not read clean. When it
truly failed, nothing was stamped, and its rows are left pending for a later
sweep — unless an overlapping sweep stamped them first (#463).

Two limits of that, both taken knowingly (#511). **A `COMMIT` the server itself
refused is reported the same way**, *may have landed*, though its refusal may
have proved that nothing applied: it costs one stopped sweep, with the rows
left pending. Routing on SQLSTATE was not taken. The case is practically
unreachable here (default isolation level, no deferred constraints; read from
the code, not measured), nothing under `src/` classifies an exception by
SQLSTATE, and an error that carries one can still leave the outcome unknown — a
class-08 connection exception, or `57P01` in answer to the `COMMIT`; that last
point is reasoned and **not measured**. **And the retry's own failed commit is
not marked unconfirmed**: it is counted as a lost pass, and its *Stopped:* line
says the pass failed on both tries. That claims no rollback, and does not say it
may have landed, though it may have.

**The bound is the age of the attempt, not a try count.** A count makes the
terminal state a function of how often someone runs the sweep: once at exit gives
up after one look, an hourly cron after twenty-four. Age is a property of
provider availability. **The 24 h constant (`statements.GIVE_UP_AGE`) is
deliberately generous and explicitly unmeasured** — five observations of the
lag, 6.84 s to 13.84 s, bound nothing — and is registered as unmeasured so that
it is not later cited as a measured window. The database judges it, as
`past_bound` beside each row, so the sweep reads no clock of its own for it.
The one clock the sweep reads is a monotonic one, for the exit pass's budget
(#468, above), which says when to stop fetching and never what a row is.

`enrichment_outcome` is a plain `String` per decision 12: a Python `Enum` whose
`.value` is written, never `sqlalchemy.Enum` — the native form creates the
database type decision 12 forbids and the non-native form stores `.name`, which
is the wrong string. The repository enforces the invariant at the only point
rows enter: **`enrichment_outcome IS NULL` exactly when `enriched_at IS NULL`**,
because `enrich_attempt` is the one statement that writes `enriched_at`, it
requires an outcome, and it refuses a `FOUND` without a record and an `ABSENT`
or `UNREACHABLE` with a finding.

**A 60 s floor bounds the re-fetch rate**, and it is a different kind of bound
from the give-up: *a bound on state must be a property of the subject; a bound on
rate is legitimately a property of the operator.* *This generation is permanently
gone* is a claim about OpenRouter and cannot be derived from how often a command
was run; *do not re-ask more than once a minute* claims nothing about the row.
**It bounds sequential re-fetching, and only that**: a sweep that starts after
another's pass committed does not re-ask the rows that pass looked at. It does
not bound concurrent sweeps. The working set is **global** and every entry
point sweeps at exit, so two **processes** sweeping at once can fetch the same
pending rows: two entry points exiting together (scripts run side by side, or
parallel agent sessions), or the standalone `python -m src.scripts.enrichment_sweep`
running while an entry point exits. A panel run is not one of these cases. The
judge harness and `scripts/probe_a2_panel.py` gather every panelist inside one
`call_log_run()`, so a panel run is one process with one exit sweep (#463's
triage; this paragraph said "the panel's case by default" until then). A pass
writes its looks in one transaction *after* all of its fetches, so a second
process that selects while the first is still fetching sees the same rows. The
review measured it: three rows fetched by both of two overlapping sweeps
(#436's review round 2, F3; this paragraph said the floor closed it until
then).

**What overlap cannot do is lose an answer** (#463). Until then the stamps were
consistent but not necessarily right. `enrich_attempt` and `defer_enrichment`
matched only an unstamped row, so the first committed stamp won whatever it
said. A transient `UNREACHABLE` from one sweep (one failed fetch past the
bound, while the endpoint answered the next) therefore beat the `FOUND` an
overlapping sweep fetched, and the record was lost for good. Now the guard
depends on the stamp. A deferral and an `UNREACHABLE` still match only an
unstamped row (`_unstamped`). An answer, `FOUND` or `ABSENT`, also matches a row
stamped `UNREACHABLE` (`_answerable`). In either commit order the row ends with
the answer, and two answers never replace each other. **The trade:** a row is
no longer stamped exactly once. An `UNREACHABLE` row can be re-stamped, and its
`enriched_at` is rewritten to the answer's `now()`. In Postgres that is the
start of the answer's transaction, not its commit. That transaction may have
begun before the `UNREACHABLE`'s, so the time can move backwards. This follows
from Postgres's documented `now()` and is not measured. It happens only while
sweeps overlap, because a stamped row leaves the working set. The lost-record
case was found by reading and never measured. One way the record can still be
lost is left open. If the database refuses the answer's write,
`enrich_attempts` sets it aside as a deferral, which only an unstamped row
matches, and the row ends `UNREACHABLE` in either commit order. After an
`UNREACHABLE`, the deferral matches nothing. Before one, it leaves the row
unstamped, and the `UNREACHABLE` then stamps it. Without an overlap the row
would stay pending, set aside on every sweep. `tests/test_db_sweep.py` pins
both orders.

**Duplicate fetches are accepted, not closed** (Bertan's decision on #463). What
they cost is a second fetch. Nobody has measured it. A look is counted only when
its write matches the row. A deferral of a row still pending counts, so overlap
counts it twice. An `UNREACHABLE` after an answer, a second answer, or a
deferral after any stamp matches nothing and adds no look. So `enrich_attempts`
can fall short of the fetches made. A measurement would have to overlap
two processes, since one panel run cannot show it. Claiming rows at selection
is not built. `FOR UPDATE SKIP LOCKED` would hold a transaction open across up
to a hundred HTTP fetches, so it was rejected. Writing the look before the
fetch costs a second transaction per pass, which departs from #23's one. Written
to `last_enrich_attempt_at`, the column the floor reads, the claim would also
lapse after 60 s, and the rows a longer pass had not yet fetched would be
visible to another sweep again. That follows from reading the code. How long a
pass's fetches take was estimated from fetches timed on 2026-12-07: about 41 s
for 100 rows at the cold mean, and about 74 s at the slowest round's rate,
0.74 s a fetch, which is past the 60 s. The database's reads were not timed. An
exit pass is cut at 45 s (#468); a standalone pass has no budget, so a pass at
that rate outlasts the floor.
**Both sides of the floor are the database's clock**: the stamps are `now()` in the
SQL, never a bound Python `datetime`, because a sweep host two minutes behind
the database would otherwise re-fetch on every pass (#436, from #437's
review).

**The phase-2 provider reading** — the successful entry's `provider_name`
inside the chain — is archived in `routing_chain` and `generation_record` and
nowhere else. It is never used as a cross-check and never written over
`served_provider_alt`; the stamp's SET list, pinned whole, is the test.

**What the record holds, checked live on 2026-12-01** (#436's build-time check,
one completion and its record, recorded on the ticket):

- **No prompt or completion text.** No string in the record held the prompt's
  marker or the completion. So archiving the record whole keeps *the prompt is
  deliberately not stored* true — at n=1, on a short prompt.
- **No `user_id`.** The record carries `workspace_id`, which identifies the
  account: harmless in the database, and a leak if a record is pasted into a
  public document. The observations README places a `user_id` *inside the
  `/generation` record*; in its own files the one `user_id` is in
  `errors.json`, the body of the 400, and the record carries `workspace_id`,
  as it did live. The README is append-only and stands as history; this is the
  correction.

### What is deliberately not stored

**The prompt.** It is reproducible: a pure function of the case id, the stage and
the template at a given commit, and `commit_sha` is on the run. Storing it would
multiply the table's size and duplicate what is already in `data/tier-1/` and in
git.

This makes `commit_sha` load-bearing rather than decorative, and **that is why
`prompt_sha256` is stored** — decided 2026-08-26. If the templates change and the
recorded commit does not explain it, the hash makes the mismatch detectable
instead of leaving the reconstruction quietly wrong.

**The successful output.** It is in the eval report and in the parsed value.

**The failed output is stored in full** — Bertan, 2026-08-26.
`JudgeResponseError` truncates at 300 characters (`llm.py:_EXCERPT_CHARS`), and
on 2026-08-25 that was exactly the gap: MiniMax's failure read
`Invalid json output: ` with nothing before the newline, and whether the content
was genuinely empty or merely unparseable is *still* unknown, because the excerpt
did not reach far enough and the message was gone. Failures are rare; the storage
cost is small; the artefact is otherwise irrecoverable.

**Nothing is ever deleted** — decided 2026-08-26. At current volumes that is fine
for years. It is recorded as a decision rather than left as an oversight.

### The descriptive acceptance reads

Built in `src/log_analysis/reads.py` (#429), with one method each on
`AsyncLogAnalysis` and `SyncLogAnalysis` (`queries.py`). There are seven: attempts per logical call, the bypass count by
`(entry_point, model)`, true cost per run on both levels, joint refusal per
candidate set, provider variance within a run, generation-id agreement and the
identity floor. They were written against revision `6c0e1d2a9b47` before any row
existed, and have not yet been run against real data. The pin read and failure
rate against difficulty are #430's (§*The pin read*). The criteria every read is
judged against are pre-registered in
[`docs/eval-reports/2026-09-05-provider-acceptance-pre-registration.md`](../eval-reports/2026-09-05-provider-acceptance-pre-registration.md),
and the module cites them rather than restating them.

Four rules hold across all seven:

- **No filter is silent.** A read that depends on a predicate, such as *header
  carried*, *deadline declared*, *regime known* or *swept*, groups by the raw
  column, or by a parameter-free expression such as `cost IS NULL`, instead of
  filtering in `WHERE`. The shaping function sorts each group
  into the read or into a named exclusion count. A row excluded on two grounds
  is counted once, under the first ground in the order its result documents.
  So what was read plus what was excluded is always what was there.
- **No bind parameter in a `GROUP BY`.** An expression such as `seam_matched > 0`
  or `requested_provider -> 'only'` puts a parameter in both the select list and
  the grouping. A positional driver can number those as two parameters, and
  Postgres would then refuse the query. So such expressions are evaluated in
  the shaping, over the raw column. *Not measured against a live instance:* the
  reads avoid the shape rather than test it.
- **A failed read is `None`**, not an empty result. That differs from
  `pending_enrichment`, whose empty list is harmless when it is wrong. An empty
  bypass count is a clean bill of health, and a read that did not run must not
  be able to issue one. Every read is counted in `LEDGER` **as a read**, apart
  from the writes: once as attempted, and as ran or failed, with every failure
  a warning that says *read* (§*Failure policy*, #546). `pending_enrichment` and
  `newest_pending` count the same way. The run's line reports the two apart —
  for example *no writes were attempted; 6 of 7 reads ran; 1 failed (1×
  OSError)* — and a process that wrote and did not read gets the write-only
  line unchanged. A read skipped because the log is disabled, or refused
  before any query, counts nothing. The exit sweep's line prints when the
  sweep attempted a write or a read of it failed, and the standalone command
  counts a failed read among the failures that set its exit code, since a
  working set it could not read answers `[]`, as nothing pending does. Before
  #440 a failed read was booked as a failed write, so a process that only read
  reported *0 of 1 writes landed; 1 failed*. The read counting is tested over
  fakes and has not been observed on a live run (*Known gaps*). The two reads
  that take a parameter raise `ValueError` on a malformed one, before any
  query, since that is the caller's bug. An enum member is read as its `.value`, as the recorder
  writes it. A repeated candidate set, which would double its n, is refused.
- **One snapshot per read.** Every statement of a read runs in one
  `REPEATABLE READ` transaction. True cost runs two statements, and under
  `READ COMMITTED` rows landing between them would make its two levels
  disagree by construction.

The reads return their exclusion counts and print nothing. Printing them in a
run's report belongs to whoever calls them.

**`only` and `served_provider` are not known to share a namespace.**
`served_provider` is OpenRouter's display name, verbatim (`Baidu`). A pin's
`only` holds whatever the pin sent, and OpenRouter documents `only` as provider
slugs. So provider variance's *subset of `only`* compares verbatim and can fail
on spelling alone. #430's first attribution invariant compares the same pair.
Reported on #429. Whether `only` accepts display names is **not observed**.

### The pin read

Built in `src/log_analysis/pin_read.py` (#430), beside the descriptive reads and in
their shape: a statement builder, a pure shaping function, and one method on
each of the two analysis classes. Four reads live there. The **pin read** judges one acceptance
cell. The **positive control** is the pre-registration's §7 reproduction. The
**acceptable set** is R-d's read over a family's pin reads, one read per
cell: two reads of one cell are refused, since which is current is the
caller's to say. **Failure rate
against difficulty** is #7's read 7. Each implements the provider-acceptance
pre-registration **as amended through its latest dated append, 2026-12-18**
(#477), and cites it. None restates its numerals.

- **Every numeral is declared.** α, the tolerance in force, R1's m, the
  reserve slot j, R2's n, the case list and its registered sha256 arrive in a
  `PinDeclaration`, built by whoever runs acquisition. The level α/(m·2ʲ),
  the binding n, k\* and the rule-out run are computed from them. A declared
  n that is not the binding rule's n, a float tolerance, a case list that does
  not name exactly the pinned tree's cases or does not reproduce its declared
  digest, and an n beyond the list (the stop rule) are all refused with
  `ValueError` before any query. So is a declared n at the binding rule's
  equality, where (1 − t)ⁿ equals the level and zero failures at n cannot rule
  in (#442); at those numerals no n is admissible, since every other n is off
  the rule. So is a cause's reach that is not a non-empty set of
  `(channel, provider)` pairs, each name canonicalised as the cell's is,
  because a reach that missed its cell on spelling would leave a pass standing
  that the cause should lapse. Behind the equality refusal, the shaping
  refuses a k\* below 1 in either regime before it builds a row, as a second
  check. Through the repository that is after the query, so it would come
  back as a failed read and not as a `ValueError`.
- **Every decision is exact.** A Clopper-Pearson upper bound is below t exactly
  when the binomial CDF at t is below the level, so rule-in, the share and
  k\* compare `Fraction`s. The pre-registration records 782 false exceptions
  from `beta.ppf` at the reserve's levels. This needs no scipy, which
  `call_log.py` would otherwise import on the judge path. The bound itself is
  printed, by bisection, and no decision reads it.
- **`regime` has no default**, on the shaping and on both repository methods.
  It is read off the call's `llm_server` and its **whole** `requested_provider`
  by one classifier, `reads._routing`, through which every regime read
  classifies: the pin read, the positive control, the difficulty read,
  provider variance and joint refusal (#473, ADR 0009). *Forced* is, on
  OpenRouter, an `only` of one provider with `allow_fallbacks` false, as §6
  plants it, read by `only`'s contents and not by the key's presence.
  *Organic* is, on OpenRouter, exactly `{"require_parameters": true}`, the
  request every config sends: without `require_parameters` OpenRouter may route
  to a provider that ignores `response_format`, and its prose reply is the
  `STRUCTURE_PROBLEM` these reads measure. It is a closed shape, because the
  `provider` object has other keys that narrow the pool (`quantizations`,
  `data_collection`, `max_price`, `zdr`) and an open rule would pool each into
  organic. Anything else is another routing, counted and never pooled: a call
  on any other server, whatever its request holds, since no other server
  applies the `provider` object; a null `requested_provider`, which the
  recorder, the column's only writer, writes for a call that sent no
  `provider` object (observed on the wire by `scripts/probe_wire_params.py`
  and its control, dev-log 2026-08-25 session 1, item 2); a request without
  `require_parameters` true, or with `order`, `ignore` or any other key beside
  it; a config pin; and an `only` of one provider that allows fallbacks. #439
  and #471 read a null request as organic, and ADR 0009 reverses that. It is
  counted as another routing, not refused as an unknown regime, so it blocks
  only what it touches: served, the cell of the provider that served it; not
  served and with no `only` in force, every pin read of its family, forced
  or organic, since nothing places it (#536 round 1). An `only` in force
  places an unserved call on the assumption, unobserved where fallbacks are
  allowed, that `only` is a hard allowlist (#539). No recorded row should be null or another shape today,
  since every config is OpenRouter and sends the organic request and the
  recorder is the column's only writer; that is derived, not counted. An empty `only` is not another routing but an unknown regime,
  alongside a request that cannot be read, because what OpenRouter does with
  `only: []` has not been observed; an observed probe could relax that (#439).
  The pin read counts an unknown regime family-wide, so one such call makes
  every pin read of its family inadmissible. A null is the recorder's only
  where the attempt reached a call row: an attempt whose call row never landed
  reads null from the join. Provider variance, joint refusal and the
  difficulty read count it as unattributed before they read the regime (#471
  round 1). The pin read's join to the call is inner, so its attempt rows
  never hold one, and it counts the orphans in its scope by a statement of
  their own, under `orphan_clean` (#474). The positive control shares that
  inner join and has no such statement, so an orphan in its scope is still
  counted nowhere, and so is a bypass (#540). `only` is read by
  one reader, `reads._only_of`, which the classifier calls. Provider variance
  and joint refusal key their groups on the classifier's class as well as on
  `only`, so a forced pin and a one-provider `only` that allows fallbacks are
  two groups, and so are organic and another routing with no `only`. The
  positive control counts the channel's other routings in `n_other_routing`,
  and decides nothing on it. Its `n_unknown_regime` does decide: above zero, it
  withholds the verdict (#477, ADR 0010).
- **The read is sequential**, one row per attempt in time order. The rule-in
  point is the attempt that brings the cell to n. Rule-out is a run of
  consecutive failures whose uncorrected lower bound is above t (R5), which is
  2 at both tolerances, derived and not restated. Under a pin, the non-served
  attempt that brings A to k\* is the early stop.
- **Attribution** follows #7. A served attempt is clean only if it is its
  call's last attempt, the call ended `OK`, and the attempt got a 2xx and
  raised nothing. Every other served attempt is a failure of the provider that
  served it. A non-served attempt is in no rate. It goes into the share's A,
  in R-g's buckets plus `other` for a response that named no provider.
- **The outcomes are distinct labels**: member, organic rule-in (not a
  member), failed, ruled out, mixed, *passed, lapsed by cause `<sha>`* (or by
  a detected permaslug), no-response unresolved and *rule-in, no-response
  unresolved* (a forced run after an organic rule-in), ended by cause (two
  permaslugs with a recorded cause between them land here, not under mixed),
  incomplete,
  `NOT_IN_POOL` and `OFFERED_NOT_SERVED`. One label is not the
  pre-registration's: *served nothing, pool unread*, for an organic cell that
  served nothing at exposure 0 while some of the regime's pools were never
  written, where R-b's table cannot say which of its two zero states holds.
  *No alternative observed* (R-d) is a
  qualifier on the label and not an outcome, because the rate stays. R-d reads
  only the pools the router chose from, never a pool under a measurement pin,
  which our own `only` shaped. The control's *not run* is its own outcome,
  beside *attribution broken*, *attribution not checked* and *regime unknown*,
  and the control
  counts structure failures only, §7's quantity, per **call** on both sides
  of its rate: a call counts under the provider that served its last attempt,
  so a provider's transport retries cannot dilute its rate.
- **Nothing is reported only on a pass.** R-g's non-served count, by bucket, and
  R-b's served total are on every read, whatever its outcome.
- **The pass is `PinRead.passed`**: a member, with every admissibility
  predicate holding. Those are #430's five, regime uniform and no unknown
  regime, bypass clean, n exactly the declared n (and under a pin, no further),
  cases matching the case list, and both invariants passed. Two more come from
  R-g and #34: one declared deadline, and the header carried. The last two
  are failed writes the read does not guess past: `commits_known`, every row
  the read had to place against a cause has a commit to place it by, and
  `orphan_clean`, no attempt in scope names a call with no row (#474), which
  blocks on a call still in flight as well, by the trade below.
- **Scope is the caller's runs, and ancestry is git's.** Each read takes
  `run_ids`, the acquisition window, whose bound is still open on map #6. R-i,
  and a cause's place against the rows, are read by
  `src.eval.pinned.git_is_ancestor`, which raises rather than read *cannot
  tell* as *does not descend*. A git that cannot answer about a full hash
  costs the read, and so does one that hangs: each call is killed after
  `src.eval.pinned.GIT_TIMEOUT_SECONDS` and raises (#482), except in the two
  hangs `src.eval.pinned._git` names, which no timeout reaches. Within one
  shaping git is asked once per distinct cause and commit, and never again for
  the same pair. Nothing is kept between reads.
  A raise from git ends the shaping, and the cache ends with it, so a pair git
  cannot place is never answered. The async repository shapes this read, and
  no other, in a worker thread, so git's subprocesses do not block the event
  loop (#443). A cancel while it shapes there ends the await and not the
  thread, and the read is counted as failed (#526). A row whose run names no
  full hash has nothing to ask git
  of. That is a null `commit_sha`, which a failed `llm_run` write leaves, or
  the `"unknown"` that `git_state` writes into the `NOT NULL` column when git
  is unavailable. Such a row is counted in `n_no_commit` and, where a cause
  had to be placed, in `n_descent_unknown`. It is placed neither before nor
  after the cause, and it fails `commits_known`.
- **Case text comes from a tree, by hash.** `src.eval.pinned.load_pinned_cases`
  reads `data/tier-1`'s blobs at a full tree hash, with no path to the working
  copy, and builds case ids exactly as `load_tier1` does. It is stricter than
  `load_tier1`: a question, answer or quote that is missing, null or not text
  is refused, and so is an article number that is not a string or an integer,
  so that no missing value is ever measured as a quote of 0 tokens. Two files
  whose article numbers build one case id (`5` and `"5"`) are refused rather
  than letting the later overwrite the earlier (#444). `load_tier1` refuses
  that repeat in the working copy too (#470), but it does not check the
  number itself, so any number that is neither a string nor an integer,
  refused here, is read there as text, through `str()` (#523).
  `load_pinned_cases` is the only constructor of `PinnedCases`: the direct
  constructor, `dataclasses.replace` and defining a subclass raise, so a
  `tree` the reads accept attests the text it carries (#444). The class
  docstring names the deliberate routes past it that are not stopped (the
  private sentinel by hand, `object.__setattr__`, `object.__new__`), because
  the standard is a mistake, not an adversary.

Decided here, and flagged on the pull request rather than settled silently:

- **§6's first check runs over the family's pinned rows**, not the cell's
  alone, because it checks the recorder-to-socket seam. So an organic read with
  no planted pin in scope has it *not run*, and its pass, which licenses
  nothing anyway, is declined.
- **The hoisted permaslug's key is `model`**, the key the pool entries carry
  it under. It is defined once, as `response.HOISTED_PERMASLUG`, which the
  socket writes with and the pin read imports (#432). A pool-level key of the
  same name reads as a hoisted permaslug; the socket warns when it writes one
  ([#449](https://github.com/bgunyel/clause-and-effect/issues/449)).
- **Which tokenizer measures *quote token count*** is not named by the
  pre-registration. The difficulty read takes a `count_tokens` callable and
  chooses none.
- **An unread pool is not an exposure of 0.** R-b's table separates its two
  zero states by exposure, and says nothing of a pool never written. The read
  reports *served nothing, pool unread* there rather than choose one of them,
  the one outcome the pre-registration does not name.
- **A run with no commit blocks only where a cause had to be placed.**
  `commits_known` fails when the read asked a row's descent and the row had
  no commit. With no cause and no re-test, nothing is asked, and the row is
  counted in `n_no_commit` and blocks nothing.
- **An orphan is its own count, and any orphan blocks a pass** (#474). An
  orphan is an attempt whose `call_id` matches no `llm_call` row, which
  departure 3a allows and a failed call write leaves. It is not a bypass: it
  names a call. The pin read's inner join to the call used to drop it uncounted;
  `scope_orphans` now counts it by run and slug, scope-wide like the bypass
  statement, and `orphan_clean` fails on any. The bypass read reports it as
  `Bypass.n_orphaned`, in no group and not in `n_attributed`. The trade: an
  attempt in a run still in flight, whose call row has not landed *yet*,
  blocks too, because the read cannot tell it from one that never will.
  Read after the run finishes. There is no `finished_at` gate. The bypass
  read shares the cause and takes no run scope, so `n_orphaned` counts the
  attempts of a call in flight in any process; it gates nothing, and is read
  when nothing is running.
- **The positive control is not run when no organic call ended on one of the
  named providers**, not only the reference. A comparison that never appeared did not
  create the condition either.
- **An unknown regime withholds the positive control's verdict** (#477, ADR
  0010). Unlike its neighbours here, this one is Bertan's decision and is
  registered, as the pre-registration's amendment of 2026-12-18. Where the
  control would agree or disagree, one unknown-regime attempt anywhere in its
  `(model, channel)` family makes the outcome *regime unknown*. The control
  leaves such a row out of its rates, and the row may have been an organic call
  that would have turned the verdict. It is read last, so broken attribution,
  attribution not checked and *not run* are reported as before. The rates and
  both counts are returned all the same. The trade: an unknown-regime call that
  did not end on a named provider, because another provider or none served its
  last attempt, withholds the verdict too, though it could not have changed the
  rates.
- **Handoff is not bounded.** The lapsed-pass amendment lapses a pass on a cause
  recorded *before the acceptance read is handed off*, and where handoff falls is
  open on map #6. Until it is decided, every declared cause after the pass
  lapses it, which is the direction that blocks a pin.

---

## What LangSmith does and does not cover

LangSmith is currently enabled in exactly one place — `src/main_dev.py:27-29`,
three environment variables set inside `main()`. **No probe and not `judge.py`
enables it**, so every panel run, both stability samples and the
reasoning-channel probe were untraced.

Enabling it everywhere was proposed on 2026-08-25 and **withdrawn**, on two
grounds:

1. Bertan's own experiment found its performance unsatisfactory. The cause is
   undiagnosed — it may be the OpenRouter client, it may be free-tier ingest
   limits.
2. More importantly, our workload is close to its worst case for structural
   reasons. Every run serialises inputs and outputs, and our payloads are large;
   one judge call is not one run, because
   `with_structured_output(include_raw=True).with_retry(stop_after_attempt=3)` is
   a nested tree, so a 150-call stability sample sends several hundred runs with
   payloads attached; and it is an in-process network round trip on every one.

**Demoting it costs less than it appears**, because our prompts are reproducible
and the one irrecoverable artefact — the raw text of a failed call — is now
stored directly. A further point arrived on 2026-08-26: LangSmith sits at the
callback layer, and the callback layer has been measured unable to see the
retried attempts. It could not have closed this gap even if it had been on.

**Division of labour.** The database is the system of record — what happened,
what it cost, who served it, how long it took, and what a failure said.
LangSmith becomes opt-in behind one entry-point setup function, turned on where a
trace earns its keep: `ComplianceAgent` is a genuine multi-step tree and is worth
looking at interactively. Eval probes run with it off.

A side effect worth stating: with tracing off by default, prompts and gold
answers stop leaving the machine on every eval run.

The separate `clause-and-effect-eval` project is kept, for the runs that do get
traced.

---

## Traps the implementation must actively avoid

Each of these would be silent.

**1. A synchronous insert inside an async stage serialises the panel.** The
stages are `async` and the probes run panelists concurrently. A blocking database
call inside the event loop makes eight concurrent panelists take turns on the
network, degrading concurrency with no error and no symptom beyond a run that
feels slow. This is the trap most likely to be discovered from a latency table
weeks later.

**2. ~~Retries produce generations that are never seen.~~ Measured, and now the
reason the `llm_attempt` table exists.** Kept in place rather than deleted
because the *residual* risk is real: the attempt rows are only as complete as the
socket patch's coverage, and any model client that does not go through `httpx`
bypasses it entirely.

**3. The generation endpoint's lag is not a constant.** It was measured
three times on one model at one time of day at 8.0–9.7 s, and has since been
observed at 6.84 s and 13.84 s — past the ten seconds a sweep might have
assumed. A sweep that assumes a fixed wait is enough will silently leave rows
unenriched under load. The sweep is
therefore re-runnable and records its failures rather than assuming success.

**4. `enriched_at` must be set even when enrichment finds nothing**, or every
sweep re-fetches the same permanently-missing generations forever. *Not yet
swept* and *swept, nothing there* must be distinguishable.

**5. Tests must never write to the real database.** ~~Covered by the
empty-`DB_URL` default~~ — it is not, on any machine whose `.env` holds a real
URL, which is every machine this is developed on. `engine.py:is_enabled` refuses
structurally when `pytest` is in `sys.modules`, and `test_db_engine.py` asserts
it. See [the correction](#the-optional-url). The failure is invisible until
someone inspects the table and finds fixture data in it, which is why the
argument that it was already covered was worth checking rather than accepting.

**6. `DB_URL` is a secret** and contains a password. It is a `SecretStr`, and it
must not reach a log line, an exception message or a committed report. A
connection error may quote the URL; log host and database name only.

**7. `llm_server`, `requested_provider` and `served_provider` are three columns
for a reason, and two of them can hold the same word.** Once providers are pinned
it will be tempting to treat the pin as the answer; the whole finding of
2026-08-25 is that what we asked for and what answered are not the same thing,
and a row recording only the request could not have shown it. The subtler trap is
the first column: `llm_server='openai'` and `served_provider='OpenAI'` are both
true of different calls and mean different things — our supplier versus the
machine. Any aggregation that groups on "OpenAI" without saying which column it
means is producing a number nobody can interpret.

**8. A bypassed wrapper now shows up instead of vanishing.** Five judge call
sites and the product path use it; a sixth stage written next month that calls
`ainvoke` directly still produces `llm_attempt` rows, with a null `call_id`.
Querying for those is how the bypass gets found.

**9. Nothing on the write path may tidy `served_provider`.** The trap is that
normalising it looks like quality work — a `.strip()`, a `.title()`, a lookup
against `LlmServers` for the names that match. Each is irreversible once the row
is written, and each destroys the evidence the column exists to hold. Guard it
with a test that writes an odd spelling and reads back exactly that spelling.

**10. The socket patch is process-wide.** It must be installed once, from an
entry point, never on import — and it must forward non-completions traffic
untouched. Two installations would double every attempt row.

**11. The 300-second inner retry budget has no deadline above it.** Until a
per-call timeout exists, a single stalled panelist can spend fifteen minutes and
an unbounded amount of money while the log faithfully records all of it. The log
makes this visible; it does not fix it, and the fix belongs in `todo.md`.

---

## Decisions, and who made them

| # | decision | decided |
|---|---|---|
| 1 | Remote Supabase Postgres, **session** pooler on 5432 | Bertan, 26th |
| 2 | SQLAlchemy + asyncpg, **repository pattern**, `models/` and `repos/` | Bertan, 26th |
| 3 | **Alembic from the first commit** | Bertan, 26th |
| 4 | Code lives in `src/call_log/`, config dependency one-way | assistant, 26th |
| 5 | Scope is **every LLM call**, product path included | Bertan, 26th |
| 6 | **Both capture levels**: call-site wrapper + socket patch | Bertan, 26th |
| 7 | Patch `httpx` **here**; extending `ai_common` stays open | Bertan, 26th |
| 8 | Callback handler **rejected**, on measurement | assistant, 26th |
| 9 | Writes **awaited inline** on both paths | Bertan, 26th |
| 10 | Failed raw output stored **in full** | Bertan, 26th |
| 11 | `prompt_sha256` stored; prompt itself not | assistant, 26th |
| 12 | **No enum types in the database**; enums live in code, repositories enforce | Bertan, 26th |
| 13 | **Cost is read from metadata, never computed** from tokens × a price table | Bertan, 26th |
| 14 | `llm_server` from `LlmServers`, `model` from `ModelNames`; **repo writes `.value`** | Bertan, 26th |
| 15 | **`llm_server` ≠ `served_provider`**; the column was renamed off `provider_api` | Bertan, 26th |
| 16 | **`served_provider` is verbatim free text**, never reconciled with `LlmServers` | Bertan, 26th |
| 17 | `llm_attempt.model_alias` records the wire id from the response body | assistant, 26th |
| 18 | Sweep runs **at exit and as a command** | assistant, 26th |
| 19 | Nothing is ever deleted | assistant, 26th |
| 20 | Connect 10s, statement 10s, pool 5+5, pre-ping | assistant, 26th |
| 21 | LangSmith opt-in; `clause-and-effect-eval` project kept | Bertan, 25th |
| 22 | The model call stays bare; the timer excludes the write | Bertan, 25th |
| 23 | Reports keep carrying their own numbers | Bertan, 25th |

---

## What the build changed

Collected here so that a reader who knows the original design can find every
difference in one place. The corrections are marked at the sections they
correct; the departures are marked at the columns they affect and argued in
`src/call_log/models/llm_log.py`, which is where someone reversing one would be.

**Two corrections. Both are cases where a decision was recorded and then
silently not in force**, which is this project's recurring defect class rather
than a coincidence.

| | what the design said | what is true |
|---|---|---|
| 1 | statement timeout 10s | sent as a startup parameter it never reached the server; the pooler ate it, and `pg_sleep(30)` ran to completion |
| 2 | the empty `DB_URL` default makes the suite hermetic | it does not on a machine whose `.env` has a real URL; the gate is structural instead |

**Six departures**, all deliberate, none of which changes what the log is for.
The fifth is in §Failure policy — a write's failures are logged once per kind
rather than each one, though every failed read is logged — and is argued there.
The rest are column departures, argued in `src/call_log/models/llm_log.py`.

1. **`llm_run.git_dirty_paths` rather than a `git_dirty` boolean.**
   `chunk_store.git_state` argues against the boolean in its own docstring: it
   is repo-wide, so an unrelated draft in `docs/` marks a run dirty even when
   everything that produced it is committed, and only the paths let a reader
   three months later tell those apart. The same docstring warns against keeping
   a flag beside the list, because the two drift. So the boolean is a query —
   `jsonb_array_length(git_dirty_paths) > 0`.

2. **`started_at` on both `llm_call` and `llm_attempt`.** Without it a call can
   be placed no more precisely than its run, two runs interleaved on one machine
   cannot be untangled, and no query can ask what the panel was doing at a given
   moment. Eight bytes, and not reconstructable later.

3. **`llm_attempt.call_id` carries no foreign key, and `llm_attempt` gains
   `llm_server`.** The missing key is forced by write ordering: the socket
   writes the attempt while the request is in flight, and the wrapper writes the
   call only after it returns, because the row needs the status and the
   duration. **An attempt therefore always exists before the call it belongs
   to**, and a foreign key would reject it — turning the log's failure policy
   into a constraint on when rows may be written. The reference is real and
   indexed, simply not enforced by the database, which is the same trade
   decision 12 already makes for the enumerations. `llm_server` is on the
   attempt because the sweep's own filter needs it (`WHERE enriched_at IS NULL
   AND generation_id IS NOT NULL AND llm_server = 'openrouter'` as #436 wrote
   it; since #467 the id term is a disjunction, a body id or a header id with
   `http_status` null or, since #520, 200 — §*The enrichment sweep*; plus a
   60 s floor on
   `last_enrich_attempt_at`) and it cannot come from a join: the rows
   that most need filtering are exactly the ones with a null `call_id`.

4. **Every table carries `created_at` and `updated_at`** — Bertan, 2026-08-26.
   On the declarative base rather than in a mixin tables opt into, so a table
   added next year cannot be the one that forgot. They are **not** duplicates of
   the domain timestamps beside them: `llm_call.started_at` is when the call
   began, `created_at` is when the row reached the database, and the gap is the
   call's duration plus the write. When a record and its subject disagree about
   time, having only one of them makes the disagreement invisible.

   `updated_at` is maintained by SQLAlchemy's `onupdate`, which is a property of
   the *statement* rather than of the table — so a literal `text("UPDATE …")`
   does not get it and the column would keep the insert's value while the row
   changed underneath it. **The rule that closes this is that repositories write
   with Core `update()`, never with `text()`.** A `BEFORE UPDATE` trigger was
   proposed and rejected on measurement, 300 rows against the live instance:

   | | | |
   |---|---|---|
   | raw `text()` executemany | 59.9 ms | `updated_at` moved: 0/300 |
   | Core `update()` executemany | 67.5 ms | 300/300 |
   | ORM load + mutate + flush | 125.5 ms | 300/300 |

   7.6 ms per 300 rows against a 47 ms round trip, and the sweep runs once per
   run rather than once per call. The trigger would also be schema Alembic has
   to carry and invisible from the model file, and it would enforce in the
   database a guarantee that decision 12 declines to enforce there for `status`.

6. **`llm_attempt` gains `run_id`.** Its cause is departure 3a rather than join
   convenience: with `call_id` nullable, an attempt written outside any call has
   no path to its run at all — and those are exactly the rows the socket will
   write when the wrapper never gets to run, the ones a cost total most needs to
   reach.
   Eight bytes on a table whose parent reference is deliberately unenforced.

Every other column the second revision added is an **amendment**, not a
departure ([#26](https://github.com/bgunyel/clause-and-effect/issues/26)'s rule):
an observation falsified the design, the design text above was rewritten to
match, and no number was spent.

---

## Known gaps

- **No seamed run has been observed live.** Every entry point now enters the
  seam (§*The entry-point seam*, #433), so a run with `DB_URL` set should
  install the socket, write an `llm_run` row, `llm_call` rows from the five
  judge stages and `llm_attempt` rows from every OpenRouter completion, stamp
  `finished_at` and `llm_run.seam_*` on a normal exit, and log the exit report
  (§*The entry-point seam*). That is **reasoned** from the code and tested over
  fakes and `httpx.MockTransport`, not observed: a wrapper-built `llm_call` row
  has landed at head only on the throwaway Postgres 17 (#428), the live
  repository writes were observed on 2026-08-26 at the first revision's column
  set, and the socket has never seen live OpenRouter traffic. The first seamed
  run with `DB_URL` set is the observation, and its exit report, the writes on
  its `Call log:` line set against a row count, is what to read; the line's
  reads have no row to be set against (#440). The report's `Call log:` line
  and *passed through* are the run's own; the exit sweep's writes, reads and
  fetches are stated apart (#436's review round 5), so none has to be
  subtracted. The product path's `llm_call_sync()` (#434) is
  tested over `httpx.MockTransport` on the sync client and has written no live
  row. The enrichment sweep (#436) has run only against a throwaway Postgres
  17 over `httpx.MockTransport`, so no live attempt row has been enriched.
  Rows written before the seam existed keep `finished_at` and `llm_run.seam_*`
  null, and read as runs that did not finish.
- **The repository layer is unexercised under concurrency.** Every latency
  figure here is single-threaded, and eight panelists contending for a pool of
  five have not been measured. The `enrich_attempts` transaction in particular
  has only ever held three rows.
- **The reads have never been run against real data.** Beside
  `pending_enrichment`, which the sweep reads, the layer now offers the
  seven descriptive acceptance reads, true cost per run among them (§*The
  descriptive acceptance reads*). They are tested as compiled SQL and over
  literal rows, and none has been executed against a database. Cost per case
  and per provider is still written nowhere.
- **The sweep's index is proven eligible, not chosen at scale.** The live
  `EXPLAIN` of `pending_enrichment` (2026-11-30, #431) ran on an empty
  `llm_attempt`. It shows that the query's `WHERE` implies the partial index's
  predicate — the body-id query of that date; the widened query of #467 and
  #520 does not imply the live index until `9e4a467c0d21` and `b7d3e1a5c942`
  are applied (*Applied* row).
  That `EXPLAIN` does not show what the planner picks once the table holds
  rows and statistics. Nor does it bound the `Sort`: the index is keyed on
  `llm_server` alone, so every pending row for that server is read and sorted
  — on `last_enrich_attempt_at NULLS FIRST, started_at` since #436's review
  round 2 — before the `LIMIT` applies, and a backlog makes each sweep
  pass cost its size. That wants re-reading once the socket has written a
  working set. The sweep (#436) was built without changing it: re-read on a
  throwaway Postgres 17 at the sweep's query, the plan is the same shape, and
  nothing yet measures a backlog.
- **Autogenerate does not compare server defaults.** `compare_server_default`
  is off — Alembic's default, and left there because turning it on produces
  spurious diffs from Postgres rewriting default expressions. A change to
  `created_at`/`updated_at`'s `server_default=func.now()` will pass the
  empty-diff check silently, and its migration has to be written by hand.
- **`seam_matched` and `request_timeouts` are the call's tally since #432**, so
  a row with `seam_matched = 0` beside attempt children means the socket wrote
  attempts its call's tally did not see — a defect, not the old constant —
  with one known exception: a sync `invoke` left running in an executor
  thread after its outer task was cancelled keeps counting into a tally whose
  row is already built (`CallTally`,
  [#449](https://github.com/bgunyel/clause-and-effect/issues/449)). The
  deadline columns are the caller's declaration since #435; every judged
  entry point declares at its root, so a judged row reads *undeclared* only
  when a declaration was forgotten, which `UNDECLARED_DEADLINES` reports. A
  product-path row (`stage='generate'`) still reads *undeclared*: nothing on
  that path imposes or declares a deadline, and the registers, which only
  `stage_call` feeds, do not count it.
- **The sweep has never swept a live row.** Its fetch was observed live once,
  in the build-time check's script (one completion, its record); the sweep's
  own code has run over `httpx.MockTransport`, and its statements against a
  throwaway Postgres 17. The first seamed run with `DB_URL` set is its first
  live pass, and the line *Enrichment sweep: N fetched in P passes — …* is what
  to read.
- **The exit budget rests on one afternoon's timing.** 45 s, from 49 cold
  record fetches and 150 404s on 2026-12-07 (§*The enrichment sweep*), from one
  machine, against seven archived generation ids asked in rounds ten minutes
  apart, past the endpoint's cache, and unknown ones. A record fetched seconds
  after its generation, which is what an exit mostly asks for, was not timed,
  and neither was the endpoint under load. A budget too tight costs
  nothing but rows left pending for the next exit or the standalone command;
  the *Stopped:* reason on the exit line is how to notice it. A judged panel
  run leaves far more than one pass, which is the standalone command's to
  clear, and the command runs with no budget. A sync exit's fetch that
  trickles bytes is still unbounded, and so is a stalled name lookup on either
  path (§*The enrichment sweep*).
- **A row whose write the database refuses is never enriched.** It no longer
  blocks the sweep — the write is set aside as a deferral (§*The enrichment
  sweep*) — but nothing about the row changes, so it is fetched once a sweep,
  refused once a sweep, and never stamped. Its refusal is a ledger failure on
  every run, by the rule that every write that did not land is counted, and
  the standalone command subtracts it from the failures that fail its exit
  code, because a code that is 1 on every run is one an operator learns to
  ignore (review round 3, C9). The one known shape is a record
  holding a `\u0000`, which JSONB refuses; none has been seen live. The
  set-aside path was run once on a throwaway Postgres 17 (footer), not on the
  live instance.
- **A header-only id is swept only on a row with no response or a 200** (#467,
  #520). The working set falls back to `generation_id_header` when
  `http_status` is null, a raised body read, or 200, a body that gave no usable
  `id` or a streamed one, which the row cannot tell apart (§*The enrichment
  sweep*). Every header-only row with any other status stays out; a 400 has the
  recorded reason, that the endpoint was measured to hold nothing for its
  generation (#23). A 400 whose body read raised has a null status and is taken
  in, then stamped `ABSENT` past the bound. Whether a header-only id resolves
  at the endpoint is **unobserved**; one that does not is stamped `ABSENT` past
  the give-up bound. No header-only row has been seen in a live table.
- **Concurrent sweeps fetch the same rows.** The floor bounds sequential
  re-fetching only (§*The enrichment sweep*). Overlap needs two processes; one
  panel run is one process and cannot show it. Since #463, `FOUND` or `ABSENT`
  replaces an overlapping sweep's `UNREACHABLE`, so the race loses no answer.
  The exception is an answer whose write the database refuses: it is set aside
  as a deferral, and the row ends `UNREACHABLE` in either commit order. The cost is duplicate
  fetches at exit, with a pending row's deferral counted twice. It is accepted
  and unmeasured.
- **A value the main error line quotes reaches the log.** `redact` withholds
  a statement's bound parameters and what the driver's text holds after its
  main line, and both engines hide parameters (#464, #509), but it keeps
  that main line, because that line is the error. Postgres's
  `invalid input syntax for type integer: "abc"` quotes the value it refused
  there, and so does asyncpg's client-side `invalid input for query argument
  $1: 'abc'`. A test pins that it survives, so this is a recorded trade and
  not a silent gap. A value holding a newline is kept up to it. The
  enrichment sweep logs its write failures by type only, so its
  `workspace_id` is not exposed to it.
- **The cut after the main line withholds text that names no value.** It asks
  no line what it says, because libpq translates its field labels on the
  client: one built with NLS under a non-English `LC_MESSAGES` writes
  `DÉTAIL :`, `CONTEXTE :` and the like, and a cut that matched the English
  ones withheld nothing there
  ([#509](https://github.com/bgunyel/clause-and-effect/issues/509)). The
  labels in the tests are SYNTHETIC, read from libpq's French and Turkish
  catalogs: no live error through an NLS libpq has been captured. The cost is
  diagnostic. psycopg's refused connection loses its second line, the hint
  that asks whether the server is running. Where psycopg made more than one
  attempt, one for each address a host name resolves to, only the last
  attempt's main line is left, and an earlier address that failed for another
  reason is not logged. Given a string, a `StatementError`
  under `hide_parameters=True` loses its statement, and an error a
  Query-invoked autoflush raised loses the driver's main line, which stands
  behind SQLAlchemy's `detail` line; the exception, the form every caller
  passes, keeps both. A password or URL holding a newline would be split by
  the cut and match neither replacement, so the cut moves back to where it
  starts, and the rest of the main line goes too.
- **A string that spells SQLAlchemy's own lines can pass for them.** Postgres
  quotes a value raw, newlines included. Given an exception, `redact` asks it
  where the server's text ends: a `StatementError`'s own lines stand around
  its `args[0]`, its detail lines in front and the rest after, and any other
  exception has none of its own
  ([#508](https://github.com/bgunyel/clause-and-effect/issues/508)). Given a
  string it still reads the text, and three shapes were captured in which a
  value's forged `[SQL:` line or background link is kept, and what it carries
  with it: a wrapped error with no statement (one at connect, COMMIT or
  rollback, such as a deferred constraint, of which the schema has none), and
  two driver errors SQLAlchemy did not wrap. `_withhold_from_text` names
  them and a test pins each. Every caller in `src` passes the exception.
- **How often retries actually fire in a real run is unknown.** The probe forced
  them. Whether the published cost totals are 1% low or 60% low is exactly what
  the first logged panel run will answer.
- **The pin read has never judged a cell**, and the criteria it judges against
  are fixed. #7's reads 1 to 7, which are not the seven built here,
  the rule-in/rule-out bars and the gate are pre-registered in
  [`docs/eval-reports/2026-09-05-provider-acceptance-pre-registration.md`](../eval-reports/2026-09-05-provider-acceptance-pre-registration.md).
  The descriptive reads are built (§*The descriptive acceptance reads*), and so
  are the pin read and failure rate against difficulty (§*The pin read*); none
  has been run against real data. Two
  of that entry's clauses are conditionals the build settles, not open questions:
  the tolerance depends on the judge runner's failure types, and the sampled chain
  cross-check applies only if `routing_chain` is taken from the completions body
  rather than the sweep.
- **Provider pinning is a separate, related decision** and is not part of this
  document. The log makes routing *visible*; it does not make it *stable*.
- **The confounded `structured_output` table in `llm_config.py` is not fixed by
  this document**, and one of its comments — that MiniMax's endpoint accepts no
  tools at all — is known to be false. Venice served it 6/6 on tool calls.

---

**The second revision, `6c0e1d2a9b47`, was verified first against a throwaway
local Postgres 17, and only then applied live** (next paragraph) — 2026-11-30, on
[#428](https://github.com/bgunyel/clause-and-effect/issues/428): `upgrade head`
from `f5c1763874f3`, an autogenerate that came back empty, `downgrade` and
`upgrade` again, the partial index's predicate read back from `pg_indexes`
unchanged, `EXPLAIN` of `pending_enrichment` with the floor showing `Index Scan
using ix_llm_attempt_pending_enrichment` (empty table, `enable_seqscan` off), and
a wrapper-built `llm_call` row and an `llm_attempt` row landing at head and the
call row refused at `f5c1763874f3`. The unedited autogenerate output was also
applied once, and refused: `routing_chain` cannot be cast to JSONB without a
`USING` clause.

**The live apply, 2026-11-30, on
[#431](https://github.com/bgunyel/clause-and-effect/issues/431).**

Between the models reaching the map's column set (#428) and this apply, the
code and the live tables disagreed. Reasoned from the code, and not observed: a
judged run with `DB_URL` set in that window would have had each `llm_call`
insert refused, because the insert names `seam_matched` and the live table
lacked it, and counted in `LEDGER`; its `llm_run` row, whose insert names none
of the new columns, would have landed. Such a run leaves an `llm_run` row with
no `llm_call` children, which is why those were counted below.

What was checked on the live instance:

- **Row counts.** All three tables, and the `llm_run` rows with no `llm_call`,
  were counted at 0 immediately before `upgrade head`. The window left nothing
  behind, and the `NOT NULL` columns without a default needed no back-fill.
  The same count, run again after the apply, `alembic check` and the read-only
  `EXPLAIN` re-run, read 0 in all four, with `alembic_version` at
  `6c0e1d2a9b47`. The count prints no time; that it ran within 6½ minutes of
  `upgrade head` is a bound from when #431's correction comment was posted.
- **The apply.** `upgrade head` ran from `f5c1763874f3`. `alembic check`, which
  is autogenerate's comparison writing no file, then reported *No new upgrade
  operations detected.*
- **The index.** `EXPLAIN` of `pending_enrichment('openrouter', limit=100)`
  read:

  ```
  Limit  (cost=2.38..2.38 rows=1 width=56)
    ->  Sort  (cost=2.38..2.38 rows=1 width=56)
          Sort Key: started_at
          ->  Index Scan using ix_llm_attempt_pending_enrichment on llm_attempt  (cost=0.14..2.37 rows=1 width=56)
                Index Cond: ((llm_server)::text = 'openrouter'::text)
                Filter: ((last_enrich_attempt_at IS NULL) OR (last_enrich_attempt_at < (now() - '00:01:00'::interval)))
  ```

  It read the same under the planner's defaults and with `enable_seqscan` off.
  The partial index is chosen, and the 60 s floor is applied as a filter on it.
  *Known gaps* records what this plan does not show.

The full commands and their output are on the ticket.

**Verified against:** `dev-04` at the commit that added `src/call_log/repos/` — the
storage half only, covered by 183 tests (`src/call_log/engine.py` 37, the models 104,
the migration environment 9, the repositories 33), each file mutation-swept with
no survivors. At that commit the capture half did not exist. Its logical-call
half — the wrapper, the contexts and the recorder — has been built since, and is
tested over fakes; the statements about it here were checked against the code at
`dev-06` `10b8430`; a wrapper-built `llm_call` row has been written at head on a
throwaway Postgres 17 (#428) and not yet on the live instance (*Known gaps*).
The socket patch's statements were checked against the code at the commit
that added it (#432), by `tests/test_db_socket.py`, which replays the committed
OpenRouter bodies, and none against live OpenRouter. It was mutation-swept in
review on #432's pull request, and the mutants that survived there were filed
as [#449](https://github.com/bgunyel/clause-and-effect/issues/449). Each is
now pinned by a test in `tests/test_db_socket.py` or `tests/test_db_capture.py`,
mutation-checked against the mutant it names. The entry-point seam's
statements were checked against the code at the commit that added it (#433), by `tests/test_call_log_run.py` over recorders at
the repository and engine boundary, and by the static
`tests/test_call_log_run_adoption.py`; no seamed run has been observed live.
`llm_call_sync()` and the generator's one call were checked against the code
at the commit that added them (#434), by `tests/test_db_socket.py`'s sync wire
test — the wrapper, the contextvar, the socket's sync branch and the row builder
real, the two writers lists — by `tests/test_db_capture.py`'s wrapper tests,
every one of which runs against both `llm_call()` and `llm_call_sync()`, and
by `tests/test_generator.py`; none against live OpenRouter. Case attribution,
the two forgotten-context registers and the deadline declaration were
checked against the code at the commit that added them (#435), by
`tests/test_case_attribution.py` over the wrapper with a list for a writer and
by its static scan of `src/eval/` and `scripts/` (six clauses, names followed
through re-exports across all of `src/` and `scripts/`), by `tests/test_db_socket.py`'s
eight-call concurrency wire test, and by `tests/test_call_log_run.py`'s report
lines; each test was mutation-checked on the pull request, and none was run
against live OpenRouter. The enrichment sweep's statements were checked
against the code at the commit that added it (#436): by
`tests/test_db_sweep.py`, over `httpx.MockTransport` serving the generation
endpoint and a repository that records; by `tests/test_db_repos.py`'s
compiled-SQL literals and its fake transaction, committed or rolled back; by
`tests/test_call_log_run.py`'s exit-hook test; and by the adoption test, which
enumerates the standalone command. 52 mutations of the five files were each
caught on the pull request. Its statements were also run once against a
throwaway local Postgres 17 at `6c0e1d2a9b47` through `SyncCallLog`: a stamp,
an `ABSENT` and a deferral landed as written, a second sweep fetched nothing
and left every row unchanged, `updated_at` included, a pass whose second write
the database refused rolled back its first, the 60 s floor held a row looked
at 30 s before and released one looked at 61 s before, and `EXPLAIN` read
`Index Scan using ix_llm_attempt_pending_enrichment`. Review round 2 changed
the order, the failure rule and the set-aside path, and they were checked the
same ways: 31 single-edit mutations, each caught, and a second throwaway
Postgres 17.4 at the same revision. There the working set came back least
recently looked at first, with a row looked at 30 s before held back by the
floor. A pass holding a record with a `\u0000` committed its other two writes
and set that row aside as a deferral, on psycopg and on asyncpg alike. A sweep
whose oldest row drew a 400 at every look found the three rows behind it in
one pass. `EXPLAIN` still read the partial index, now sorted on
`last_enrich_attempt_at NULLS FIRST, started_at`. Review round 3 changed the
control and the ledger's count of a retried pass: 23 more mutations, each
caught. On a throwaway Postgres 17.4, two past-bound rows failing side by side
at every look, 400 and 502 alike, were stamped `UNREACHABLE` in the second of
six sweeps, and a pass whose first transaction raised and whose retry
committed left the ledger at 3 written and 0 failed. Review round 4 changed
what a 404 must say and where the control comes from: 20 more mutations,
each caught once two survivors were given tests. Its 404 rule rests on
OpenRouter's 404s read live on 2026-12-01 — an unknown id answered
`"Generation <id> not found"`, the path form and an unknown route `"Not Found"`,
a malformed id a 400 — beside the three in-lag 404s archived on 2026-09-05.
On a throwaway Postgres 17.4, `newest_pending` named the newest row; a sweep
over six never-looked 403 rows ahead of three healthy ones found all three in
its first pass and stopped nothing; and five past-bound rows answered by a
route's 404 were stamped nothing. Review round 5 required the 404's exact
sentence and code and a record's `data.id`, never asked an empty id, and split
the exit report: 17 more mutations, each caught once one fixture was
sharpened. On the same throwaway Postgres, a past-bound row with an empty id
was not asked and not stamped, three past-bound rows whose 404 echoed the URL
were stamped nothing, and a seamed run that wrote nothing reported
`Call log: nothing was written` with the sweep's `4 of 5 writes landed; 1
failed (1× DataError)` on a line of its own. Review round 6 withheld the
message of a sweep write's failure from the ledger's warning: 5 mutations,
each caught, and on the same Postgres a set-aside record holding a
`workspace_id` left neither it nor Postgres's `CONTEXT:` in any log line, on
psycopg or asyncpg. #464 repeated that for a write that is not the sweep's,
on a throwaway Postgres 17.4 with `log_parameter_max_length_on_error = -1`:
an `llm_run` whose `git_dirty_paths` held a NUL was refused, and the ledger's
warning carried neither its `hostname` nor its paths, nor `CONTEXT:`, on
either driver; on the commit before, both drivers' lines carried both values,
and psycopg's carried `CONTEXT:` and a line quoting the parameter whole.
The record's contents and the
endpoint's URL form were read live once (§*The enrichment sweep*); the sweep
has never swept a live row (*Known gaps*). That nothing computes a cost with
`calculate_token_cost` (§*Cost is read, never computed*) was checked by
`git grep -n "calculate_token_cost(" -- ':!docs'`, which returned nothing, on
the branch that removed `compliance_agent.py`'s import of it (#456). `docs/` is
excluded because it quotes the call and computes nothing; over the whole tree
the same command returns this sentence.

**The header arm of the working set (#467) was checked on 2026-12-07** against a
throwaway local Postgres 17.4 whose `data_directory` was read back as the
session's own before anything was written. `upgrade 6c0e1d2a9b47:9e4a467c0d21
--sql` printed, between its `BEGIN;` and `COMMIT;`:

```
DROP INDEX ix_llm_attempt_pending_enrichment;

CREATE INDEX ix_llm_attempt_pending_enrichment ON llm_attempt (llm_server) WHERE enriched_at IS NULL AND (generation_id IS NOT NULL OR (generation_id IS NULL AND generation_id_header IS NOT NULL AND http_status IS NULL));

UPDATE alembic_version SET version_num='9e4a467c0d21' WHERE alembic_version.version_num = '6c0e1d2a9b47';
```

At `6c0e1d2a9b47`, with the model's predicate already changed, autogenerate's
`compare_metadata` returned `[]`, which is why the revision is written by
hand. At head, `pg_indexes` read the new predicate back, `alembic check`
reported *No new upgrade operations detected*, and `EXPLAIN` of
`pending_enrichment('openrouter', limit=100)`, as `statements.py` compiles it,
read, on an empty table, the same under the planner's defaults and with
`enable_seqscan` off:

```
Limit  (cost=8.17..8.17 rows=1 width=65)
  ->  Sort  (cost=8.17..8.17 rows=1 width=65)
        Sort Key: last_enrich_attempt_at NULLS FIRST, started_at
        ->  Index Scan using ix_llm_attempt_pending_enrichment on llm_attempt  (cost=0.12..8.16 rows=1 width=65)
              Index Cond: ((llm_server)::text = 'openrouter'::text)
              Filter: ((last_enrich_attempt_at IS NULL) OR (last_enrich_attempt_at < (now() - '00:01:00'::interval)))
```

The id disjunction is absent from `Filter`, so the planner proved it from the
index's predicate; `newest_pending` read `Index Scan using
ix_llm_attempt_pending_enrichment` too. With five rows written — a body id, both
ids, a header id with no status 30 h old, a header-only 400 and a header-only
streamed 200 — the working set held three: `gen-raised` past the bound, then
`gen-body` and `gen-both-body`. The 400 and the streamed 200 were left out (the
rule of that date; #520 has since taken the 200 in), the
row carrying both ids was asked by its body id, and `newest_pending` named
`gen-both-body`. `downgrade -1` restored the body-id predicate in `pg_indexes`,
and `upgrade head` applied again. Seven single-edit mutations of the rule, the
coalesce, the control and the index predicate were each caught; the first five
were caught by `tests/test_db_sweep.py` alone, whose fake table evaluates the
statements' own `WHERE` and selected id. The revision is not applied to the live
instance.

**What the live index does for the widened query until it is applied** was
measured the same day, after review round 1 of #514. rev-agent-467 read a
`BitmapOr` of the two indexes below on a throwaway Postgres 14 with
`enable_seqscan` off. The assistant repeated it on a throwaway Postgres 17.4,
`data_directory` read back first, private socket, the table at `6c0e1d2a9b47`
(the old predicate) and empty: with `enable_seqscan` off, both statements as
`statements.py` compiles them read that plan; `pending_enrichment`'s:

```
Bitmap Heap Scan on llm_attempt
  Recheck Cond: ((((llm_server)::text = 'openrouter'::text) AND (enriched_at IS NULL) AND (generation_id IS NOT NULL)) OR (generation_id IS NULL))
  Filter: ((enriched_at IS NULL) AND ((generation_id IS NOT NULL) OR ((generation_id IS NULL) AND (generation_id_header IS NOT NULL) AND (http_status IS NULL))) AND ((llm_server)::text = 'openrouter'::text) AND ((last_enrich_attempt_at IS NULL) OR (last_enrich_attempt_at < (now() - '00:01:00'::interval))))
  ->  BitmapOr
        ->  Bitmap Index Scan on ix_llm_attempt_pending_enrichment
              Index Cond: ((llm_server)::text = 'openrouter'::text)
        ->  Bitmap Index Scan on ix_llm_attempt_generation_id
              Index Cond: (generation_id IS NULL)
```

So the old partial index serves the body-id arm and `ix_llm_attempt_generation_id`
the rest, which the earlier text here, reasoned and not observed, said the planner
could not do. With `enable_seqscan` on, 17.4 read a `Seq Scan` with the whole rule
in `Filter`, where at head it read the index scan above. Neither is a reading of a
populated table, and Supabase's major version was not checked.

**The header arm's 200 (#520) was checked on 2026-12-23** against a throwaway
local Postgres 17.4 whose `data_directory` was read back as the session's own
before anything was written. `upgrade 9e4a467c0d21:head --sql` printed, between
its `BEGIN;` and `COMMIT;`:

```
DROP INDEX ix_llm_attempt_pending_enrichment;

CREATE INDEX ix_llm_attempt_pending_enrichment ON llm_attempt (llm_server) WHERE enriched_at IS NULL AND (generation_id IS NOT NULL OR (generation_id IS NULL AND generation_id_header IS NOT NULL AND (http_status IS NULL OR http_status = 200)));

UPDATE alembic_version SET version_num='b7d3e1a5c942' WHERE alembic_version.version_num = '9e4a467c0d21';
```

At head, `alembic check` reported *No new upgrade operations detected*,
`downgrade -1` restored the `9e4a467c0d21` predicate in `pg_indexes`, and
`upgrade head` applied again. On an empty table, `EXPLAIN` of
`pending_enrichment` and of `newest_pending`, as `statements.py` compiles them,
read `Index Scan using ix_llm_attempt_pending_enrichment` under the planner's
defaults and with `enable_seqscan` off, the id disjunction absent from
`Filter`. With `plan_cache_mode = force_generic_plan`, the same predicate
prepared with `200` as a literal read that index, and with `$1` read a
`Seq Scan`. At `6c0e1d2a9b47` and at `9e4a467c0d21`, each on its own empty
table, the two statements read the plans the *Applied* row gives. With ten rows
written, the working set held four: the header id with no status 30 h old, past
the bound, then the body id, both ids and the header-only 200. Header-only 201,
400, 429 and 502 rows and two rows with no id were left out, and
`newest_pending` named the header-only 200. None of this is a reading of a
populated, analyzed table. Neither `9e4a467c0d21` nor `b7d3e1a5c942` is
applied to the live instance. This document's statements of the header arm were
checked against the code at `a093d9b`; eight single-edit mutations of the arm,
its inline literal, the model's predicate and the revision were each caught by
`tests/test_db_sweep.py`, `test_db_repos.py`, `test_db_models.py` or
`test_migrations.py`.

What was checked against the live Supabase instance on 2026-08-26, rather than
reasoned about: the connection parameters as the server reports them, the DDL
via `create_all` into a throwaway schema and then via `upgrade head` for real,
the schema read back from `information_schema` and `pg_indexes`, the empty
autogenerate, the `include_object` filter against a real foreign table, the
repositories writing and reading back every real row shape, and every latency
figure quoted above. The rows those probes wrote were deleted afterwards.

On 2026-11-30, at `dev-06` `10b8430`, the second revision was applied to the
same instance (the *live apply* record above). The following were read there, live:

- the three row counts and the zero-call runs, before the apply and again after it, 0 each time (*Row counts*, in that record)
- the empty `alembic check`
- the `EXPLAIN` plan

The pre-build measurements were taken on 2026-08-25 and 2026-08-26 at commit
`4768ce9`, against `langchain_openrouter` and `langsmith 0.11.1` as pinned in
`uv.lock` on those dates; those figures come from
`scripts/probe_retry_visibility.py`.