# Generation-endpoint fetch timing, 2026-12-07

Step 1 of [#468](https://github.com/bgunyel/clause-and-effect/issues/468): time
the enrichment sweep's fetch, `GET /api/v1/generation?id=…`, so that the exit
sweep's wall-clock budget (`src.db.sweep.EXIT_BUDGET`) is set from a measurement
and not a guess. The issue reserved this step for a human. Bertan authorized the
assistant (dev-agent-468) to run it.

## Provenance

| | |
|---|---|
| **Captured** | 2026-12-07, 14:37:26–15:48:42 UTC |
| **Producer** | `scripts/probe_generation_fetch_timing.py`, branch `worktree-issue-468` |
| **Fetch** | the sweep's own: `GENERATION_URL`, its headers, one `httpx.Client(timeout=FETCH_TIMEOUT)` per run, requests made one after another, each answer read by `sweep._read` |
| **Call log** | off (`DB_URL=`): no exit sweep ran against the live log, and no socket patch was on the wire being timed |
| **Machine** | one workstation, one network, one afternoon |
| **Billing** | none: a generation lookup is not a generation |

```
DB_URL= uv run python -m scripts.probe_generation_fetch_timing \
    --out-dir docs/eval-reports/2026-12-07-generation-fetch-timing                  # 3 runs
DB_URL= uv run python -m scripts.probe_generation_fetch_timing --archived-only \
    --out-dir docs/eval-reports/2026-12-07-generation-fetch-timing                  # 6 rounds, 10 min apart
```

## The ids

- **Records:** the seven generation ids archived on 2026-09-05
  (`../2026-09-05-openrouter-body-observations`). All seven still answer 200 with
  their record, and their `data.id` is the id asked.
- **404s:** ids that name no generation (`gen-0000000000-probe468unknown0001` …
  `…0099`, odd numbers), which the endpoint answers with its *Generation <id> not
  found* 404. The three 100-fetch runs asked the same 50 three times.
- **Live ids: none.** The assistant read the call log, read-only, for OpenRouter
  attempt rows with a generation id. There were none, so no recently written
  record could be timed.

## What the files hold

| file | what |
|---|---|
| `timings-143726.json`, `-143759`, `-143820` | three runs of 100 fetches, alternating archived id and unknown id: 50 × 200, 50 × 404 each |
| `timings-145818.json` … `-154840` (six) | `--archived-only` rounds, ten minutes apart: each of the seven archived ids asked once, 7 × 200 each |

Each file has every fetch's id, seconds (`time.perf_counter` around
`client.get`), status, the sweep's reading of the answer, and the body's
length. No body is kept.

## Finding: a record asked again is cached

In the first run, each archived id took 0.24–0.79 s the first time it was
asked, and about 0.04 s on every later ask. Runs 2 and 3 started 13 s and 34 s
after run 1 ended, and every record fetch in them was cached: the slowest took
0.14 s. So **143 of the 150 record fetches in the three 100-fetch runs were
cache hits**, and those runs' pass times (19.25 s, 14.50 s, 14.58 s) are not
what an exit pays. An exit asks each pending row once.

The cache had expired nine minutes after run 3. In an ad hoc check at
14:47:54 UTC (not committed as a file), two archived ids took 0.70 s and
0.40 s, and the first of them took 0.05 s on a repeat. So the `--archived-only`
rounds were spaced ten minutes apart, and every fetch in them reads as cold.

The 404s show no such cache: their medians were 0.26 s, 0.23 s and 0.24 s
across the three runs, which asked the same ids.

## Timings

| fetches | n | min | median | mean | max |
|---|---|---|---|---|---|
| cold record, all | 49 | 0.21 s | 0.33 s | 0.45 s | 2.13 s |
| cold record, a client's first fetch (pays the connect) | 7 | 0.52 s | 0.61 s | — | 2.13 s |
| cold record, after the first | 42 | — | 0.32 s | 0.3915 s | 1.84 s |
| the endpoint's 404 | 150 | 0.20 s | 0.24 s | 0.26 s | 0.55 s |
| cached record (repeat ask) | 143 | 0.03 s | 0.04 s | — | 0.29 s |

The cold records are the first ask of each archived id in run 1 (7) and the six
rounds (42). Round means, a client's first fetch included: 0.43, 0.33, 0.72,
0.39, 0.37, 0.63, 0.31 s. The slowest round's fetches after its first averaged
0.74 s.

## The budget

An exit pass asks up to `PASS_LIMIT` = 100 distinct rows on one client, so every
row fetch is a first lookup. A record is the slower of the two answers. One
client's first fetch pays the connect, and the slowest such fetch took 2.13 s.
The other 99 are timed at the cold mean after the first fetch, 0.3915 s:

**2.13 s + 99 × 0.3915 s = 40.89 s, rounded up to `EXIT_BUDGET = 45.0`.**

A control fetch asks an id the pass has just answered, which the cache serves at
about 0.04 s, so controls are not budgeted. A pass at the mean cold rate is not
cut. One at the slowest round's rate (0.74 s a fetch) is cut at about 60 rows,
and its remaining rows are left for the next exit or the standalone command.
The derivation is restated next to the constant in `src/db/sweep.py`.

## What this does not show

- **A record seconds old.** An exit mostly asks for generations made minutes
  before. The archived records are three months old, and whether a fresh
  record's first lookup costs the same was not observed.
- **The endpoint under load, another network, another time of day.** All 342
  fetches came from one machine within 71 minutes.
- **Seven ids.** The 49 cold record fetches are the same seven ids asked seven
  times, so they are not 49 independent records.
- **The cache's lifetime.** It is somewhere under nine minutes. Nothing here
  depends on its exact value.
