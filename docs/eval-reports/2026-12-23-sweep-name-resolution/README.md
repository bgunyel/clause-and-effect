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

## Review round 1, 2026-12-23: what set the stub's figures, and a Ctrl-C

rev-agent-518's first review round of PR #572 found two things, and the
assistant (dev-agent-518) reproduced both. The files added with this section
were captured at 09:42–09:44 UTC by the same probe, extended with `--sigint`
and with the search list in the file name, on the same code and image. The
earlier files and the patch figures are unchanged.

### The stub figures above were measured with a `search .` line

Every stub run above recorded `search .` in its `resolv_conf`. Docker copied it
from the host's file, and the assistant's write-up did not say so. It makes
glibc ask for the same name a second time, so **every stub lookup above took
twice as long as it does without the line**:

| | with one search domain, as above | with none |
|---|---|---|
| `timeout:5 attempts:2`, glibc's defaults | 20 s, 8 queries | 10 s, 4 queries |
| `timeout:30 attempts:2` | 120 s | 60 s |

So the sentences above that say a lookup took four times the `timeout`, that
the stub received eight queries in each, and that glibc's default options held
a three-row sync sweep for 60 s are true **only with a search domain**. All
stub figures are also with **one nameserver**; more than one was not measured.

`resolv.conf` below is `nameserver 127.0.0.1` with the line or option named.

| search line | options | rows | path | lookup took | sweep returned | `asyncio.run` returned | process exited |
|---|---|---|---|---|---|---|---|
| none | defaults | 1 | sync | 10.0 s | 10.27 | — | 10.40 |
| none | defaults | 1 | async | 10.0 s | 10.07 | 10.08 | 10.25 |
| none | defaults | 3 | sync | 10.0 s | 30.23 | — | 30.58 |
| none | defaults | 3 | async | 10.0 s | 30.26 | 30.26 | 30.63 |
| `search lan` | defaults | 1 | sync | 20.0 s | 20.06 | — | 20.61 |
| `search lan` | defaults | 1 | async | 20.0 s | 10.09 | 20.10 | 20.25 |
| `search lan` | defaults | 3 | sync | 20.0 s | **60.16** | — | 60.33 |
| `search lan` | defaults | 3 | async | 20.0 s | 30.33 | 40.34 | 40.50 |
| none | `timeout:30` | 1 | sync | 60.1 s | **60.12** | — | 60.32 |
| none | `timeout:30` | 1 | async | 60.1 s | 10.34 | 60.40 | **60.56** |

Bold is a sweep return or a process exit past the 45 s budget.

Two statements above hold only for a lookup longer than the 10 s connect
timeout:

- **A thread is left behind** only then. At the plain defaults the lookup ends
  as the connect timeout expires, and the async exit is not held past it.
- **The async path's three lookups overlap** only then. At 10 s each they ran
  one after another.

### A Ctrl-C does not free the exit at once

The patch resolver cannot show this: a signal interrupts its `time.sleep` and
does not interrupt `getaddrinfo`. Stub, `search lan`, a 20 s lookup. "Sent at"
is seconds from the sweep's start; a child that has exited is sent no more.

| path | rows | SIGINT sent at | sent | process exited |
|---|---|---|---|---|
| sync | 1 | every second | 20 | 20.47 |
| sync | 3 | 3 | 1 | 20.74, with one lookup made and nothing written |
| async | 1 | 3 | 1 | 20.58 |
| async | 1 | 3, 4 | 2 | 20.57 |
| async | 1 | 3, 4, 5 | 3 | 5.17 |
| async | 1 | every second | 3 | 3.21 |
| async, after the sweep returned at 10 s | 1 | 12 | 1 | 20.55 |
| async, after the sweep returned at 10 s | 1 | 12, 13 | 2 | 13.17 |

**Sync:** a Ctrl-C is acted on when the lookup ends, however many were sent. It
is not lost: the sweep stops there, where without it three rows' run went on to
60 s. **Async:** one cancels the sweep, and the joins of the lookup's thread are
still made. It took three to leave during the sweep, and two after it returned.

### Reproducing, without the host's search line

The command under *Reproducing* copies the host's `search` line, so it gives
these figures only on a host that happens to have the same one. Name it:

```
docker run --rm --network none --dns 127.0.0.1 --dns-search . \
    --user "$(id -u):$(id -g)" -e DB_URL= -e PYTHONDONTWRITEBYTECODE=1 \
    -v "$PWD:$PWD:ro" -v "$OUT:$OUT" \
    -v "$HOME/.local/share/uv/python:$HOME/.local/share/uv/python:ro" \
    -w "$PWD" ubuntu:24.04 .venv/bin/python -m scripts.probe_sweep_name_resolution \
    --resolver stub --rows 1 --out-dir "$OUT"
```

`--dns-search .` leaves no search line and `--dns-search lan` adds one domain.
`--dns-option timeout:30 --dns-option attempts:2` gives the 30 s rows, and
`--paths async --sigint 3 4 5` a Ctrl-C row.

### The database's host has the same gap

Not this report's subject, and filed as
[#573](https://github.com/bgunyel/clause-and-effect/issues/573): the database
drivers' connect timeout does not bound their lookup either, observed with a
patched `getaddrinfo` only.
