# Does a stalled name lookup hold an exit past the sweep's budget? 2026-12-23

[#518](https://github.com/bgunyel/clause-and-effect/issues/518): the exit
sweep's wall-clock budget (`src.db.sweep.EXIT_BUDGET`, 45 s, #468) was
documented as bounding the exit pass, with one stated exception, a sync fetch
from a server that trickles bytes. This measures name resolution, which the
issue reads from the installed code as a second exception. Run by the assistant
(dev-agent-518).

**The answer: yes, on both paths.** A sync sweep returns late. An async sweep
returns on time and the process then waits for the lookup's thread.

## Provenance

| | |
|---|---|
| **Captured** | 2026-12-23, 08:46–09:02 UTC |
| **Producer** | `scripts/probe_sweep_name_resolution.py`, branch `worktree-issue-518` |
| **Code measured** | `src/db/sweep.py` as of `28b120d`; `sweep_sync` and `sweep_async`, one pass, `budget=EXIT_BUDGET`, the client the sweep builds itself |
| **Stack** | Python 3.13.15, httpx 0.29.0, httpcore 1.0.9, glibc 2.39 |
| **Log and rows** | a fake log serving 1 or 3 pending rows, none past the give-up bound; a dummy key |
| **Not used** | no database, no model API, no network: every lookup failed before a request could be sent |
| **Times** | seconds from the sweep's start. The process exit is timed by the parent process, so it includes the interpreter's shutdown |

## Two resolvers, and what each one shows

- **patch**: `socket.getaddrinfo` replaced by one that sleeps a stated time and
  raises `socket.gaierror`. It exercises the code path, **not a real resolver**.
- **stub**: glibc's own resolver, asking a DNS server on `127.0.0.1` that reads
  every query and never answers, inside a container with no network. This is a
  **real stalled resolver**. `getaddrinfo` was only wrapped, to time it. How
  long a lookup took was glibc's decision: 20.0 s with `timeout:5 attempts:2`,
  120.1 s with `timeout:30 attempts:2`. Both are four times the `timeout`, and
  the stub received eight queries in each lookup, an A and an AAAA four times.

## Results

| resolver | lookup took | rows | path | sweep returned | `asyncio.run` returned | process exited | lookups |
|---|---|---|---|---|---|---|---|
| patch, control | 0 s | 1 | sync | 0.04 | — | 0.23 | 1 |
| patch, control | 0 s | 1 | async | 0.09 | 0.09 | 0.30 | 1 |
| patch | 60 s | 1 | sync | **60.05** | — | 60.20 | 1 |
| patch | 60 s | 1 | async | 10.07 | 60.06 | **60.22** | 1 |
| patch | 20 s | 3 | sync | **60.04** | — | 60.20 | 3 |
| patch | 20 s | 3 | async | 30.08 | 40.08 | 40.25 | 3 |
| patch | 330 s | 1 | async | 10.06 | 310.17 | **330.20** | 1 |
| stub, 5 s × 2 | 20.0 s | 1 | sync | 20.06 | — | 20.21 | 1 |
| stub, 5 s × 2 | 20.0 s | 1 | async | 10.09 | 20.10 | 20.27 | 1 |
| stub, 5 s × 2 | 20.0 s | 3 | sync | **60.11** | — | 60.31 | 3 |
| stub, 5 s × 2 | 20.0 s | 3 | async | 30.11 | 40.12 | 40.30 | 3 |
| stub, 30 s × 2 | 120.1 s | 1 | sync | **120.17** | — | 120.32 | 1 |
| stub, 30 s × 2 | 120.1 s | 1 | async | 10.07 | 120.19 | **120.35** | 1 |

Bold is past the 45 s budget.

## What the rows say

**Sync: the lookup is inside the sweep, and nothing bounds it.**
`socket.create_connection` calls `getaddrinfo`, which takes no timeout. Each of
the two 45 s-overrunning one-row runs returned when its lookup did, 60 s and
120 s.

**Async: the sweep returns, the process does not.** The lookup runs on the
loop's default executor. The await is abandoned and the thread runs on, and
`asyncio.run` joins it. In every one-row run with a stall, the await was
abandoned at about 10 s by httpcore's **connect timeout**, `FETCH_TIMEOUT`, not
by the budget, which had 35 s left. So the thread is left behind whether or not
the budget is spent.

**The 300 s is not a cap.** In the 330 s run, `asyncio.run` gave up its join
300 s after the sweep returned, with `RuntimeWarning: The executor did not
finishing joining its threads within 300 seconds.`, and the process then waited
another 20 s for the same thread in `concurrent.futures`' atexit join, which has
no timeout. Only the patch resolver was run past 300 s. The joins do not depend
on what the thread is doing.

**A lookup that fails is paid again by every fetch.** A failed connect leaves no
connection to keep alive, so in the three-row runs the two rows and the control
each did their own lookup, three to a pass. Under the budget each, they add up:
with glibc's default options and three pending rows the sync sweep took 60 s,
the third lookup having started at 40 s, before the budget was spent. Async, the
three lookups overlap, started 10 s apart.

**The exit line does not mention the budget.** No run's `stopped` named it. The
one-row runs stopped for no reason at all, and the three-row runs on the failed
control.

## What this does not show

- **A stall at a real exit.** None has been observed.
- **This machine's resolver.** It resolves through `systemd-resolved` at
  `127.0.0.53`. The stub stands for a resolver that never answers, and how
  `systemd-resolved` answers when its own upstream stalls was not measured. Nor
  was how often an exit's lookup is answered from its cache.
- **A slow lookup that succeeds.** Every lookup here failed. One that succeeds
  late goes on to connect, and a successful fetch's connection is kept for the
  rest of the pass.
- **The bound at its edge.** From the code, the sync path starts no fetch once
  the budget is spent, so the last lookup starts before 45 s and runs to its
  end. No run started one close to 45 s.

## Reproducing

On the host, the patch resolver:

```
DB_URL= uv run python -m scripts.probe_sweep_name_resolution --resolver patch \
    --stall 0 --rows 1 --out-dir <dir>          # then --stall 60 --rows 1,
                                                # --stall 20 --rows 3,
                                                # --stall 330 --rows 1 --paths async
```

The stub resolver, from the repository root, with `OUT` an existing directory:

```
docker run --rm --network none --dns 127.0.0.1 \
    --dns-option timeout:5 --dns-option attempts:2 \
    --user "$(id -u):$(id -g)" -e DB_URL= -e PYTHONDONTWRITEBYTECODE=1 \
    -v "$PWD:$PWD:ro" -v "$OUT:$OUT" \
    -v "$HOME/.local/share/uv/python:$HOME/.local/share/uv/python:ro" \
    -w "$PWD" ubuntu:24.04 .venv/bin/python -m scripts.probe_sweep_name_resolution \
    --resolver stub --rows 1 --out-dir "$OUT"   # then --rows 3, and timeout:30 --rows 1
```

Each run writes one JSON file beside this one, with every lookup's start and end
and, for the stub, every query it received.

## Corrections after review, 2026-12-23

A review of the branch found these. The measurements and their files are
unchanged.

- **Bold in the table.** It marks only some of the times past 45 s. The
  `asyncio.run` returns of 60.06 s, 310.17 s and 120.19 s are past it too.
- **The join with no timeout is not an `atexit` handler.** `concurrent.futures`
  registers it with `threading._register_atexit`, which CPython uses instead of
  `atexit.register`. It runs as the interpreter shuts down, as measured.
- **The one-row async runs did not record the exception.** That the await was
  abandoned by the connect timeout is read from its 10 s and from the run not
  being stopped by the budget. The three-row runs did record `ConnectTimeout`.
- **The client is one per sweep, not per pass.** "Kept for the rest of the
  pass" under *What this does not show* should say the rest of the sweep. An
  exit sweep is one pass, so no figure here changes.
- **Two sentences, said plainly.** "Under the budget each, they add up" means
  that lookups each shorter than the budget add up to more than it. "The one-row
  runs stopped for no reason at all" means their report had no `stopped` reason.
