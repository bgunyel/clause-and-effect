"""
How long does one enrichment-sweep fetch take? (#468, step 1)

The exit sweep (:mod:`src.call_log.sweep`) asks ``GET /api/v1/generation?id=…`` once
per pending row, sequentially, on one client, up to ``PASS_LIMIT`` rows and a
control per pair of failures. #468 gives that pass a wall-clock budget and
Bertan decided the budget is set from a timed fetch, not guessed. This is the
timing.

**It fetches the way the sweep does**: one ``httpx.Client`` built with
``timeout=FETCH_TIMEOUT``, the sweep's ``GENERATION_URL`` and headers, requests
made one after another on it, and each answer read by the sweep's own
``_read``, so the answer kinds recorded are the ones the sweep would act on.
The first fetch pays the connect and the TLS handshake, which every exit sweep
pays once, so it is reported apart as well as in the whole. On 2026-12-07 that
was small: a run's first fetch of a cached record took 0.08 s and 0.14 s,
connect included. A first *cold* fetch was slower, for a reason not found.

**The ids.** The seven generation ids archived on 2026-09-05
(``docs/eval-reports/2026-09-05-openrouter-body-observations``), whatever the
endpoint now says about them, interleaved with ids that name no generation,
which the endpoint answers with its *Generation <id> not found* 404. Both are
answers the sweep takes; which each fetch got is recorded beside its time.

**A record fetched again is cached.** In the first run each archived id took
0.24-0.79 s the first time and about 0.04 s on every repeat, and in a check
nine minutes later two of them were slow again (0.70 s and 0.40 s). An exit
sweep asks for each row once, so a repeated record is not what it pays, and
the three 100-fetch runs time 7 cold records and 143 cached ones.
``--archived-only`` asks each archived id once, for cold records, and is meant
to be run in rounds spaced past the cache. An unknown id is asked once a run;
the three runs of 2026-12-07 asked the same 50 three times, and their 404s did
not get faster (median 0.26 s, 0.23 s, 0.24 s), so no cache shows there.

**Read-only and unbilled**: a generation lookup is not a generation. Run it with
the call log off, so the exit sweep does not run against the live log; with it
on, the script refuses before it enters the seam. The seam is entered with
``capture_attempts=False``, so no socket patch is on the wire being timed
either way:

    DB_URL= uv run python -m scripts.probe_generation_fetch_timing \\
        --out-dir docs/eval-reports/2026-12-07-generation-fetch-timing
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

import httpx

from src.call_log_run import call_log_run_sync

logger = logging.getLogger(__name__)

ARCHIVED_IDS = (
    "gen-1788603999-mpUVWU2WNWp75PBo3TFc",
    "gen-1788604000-UHBz8tVU4s9wAEjB90W3",
    "gen-1788604001-HxB9lCtQ4J89DIDgHXUG",
    "gen-1788604002-IkfyZH6VdB2oI8PlH9Ry",
    "gen-1788604004-zDbOcRDMZXwkKFsONgpl",
    "gen-1788604005-FWNP4eQHPSVrupsNHHjj",
    "gen-1788604093-voVY75H1XpkSOREW007c",
)
DEFAULT_N = 100


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--n", type=int, default=None,
                    help=f"fetches, sequential on one client (default {DEFAULT_N}, one pass); "
                         "not with --archived-only")
    ap.add_argument("--archived-only", action="store_true",
                    help="fetch each archived id once and nothing else (cold records; "
                         "run at least ten minutes after the last fetch of them)")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args(argv)
    if args.archived_only and args.n is not None:
        # Each archived id is asked once whatever --n says (review round 3 of
        # #516, R3-7).
        ap.error("--n has no effect with --archived-only, which asks each archived id once")
    if args.n is None:
        args.n = DEFAULT_N
    if args.n < 1:
        ap.error("--n must be at least 1")
    # Before the seam, not inside it: the seam's normal exit sweeps the log, so
    # a refusal from inside would still run the exit sweep against the live log
    # it names (review round 1 of #516, G4). The patch is off either way
    # (``capture_attempts=False``).
    from src.call_log.engine import is_enabled

    if is_enabled():
        ap.error("the call log is enabled: rerun with DB_URL= so that no exit sweep "
                 "runs against the live log")
    return args


def ids(n: int) -> List[str]:
    """Archived and unknown ids, alternating, ``n`` in all."""
    out = []
    for i in range(n):
        if i % 2 == 0:
            out.append(ARCHIVED_IDS[(i // 2) % len(ARCHIVED_IDS)])
        else:
            out.append(f"gen-0000000000-probe468unknown{i:04d}")
    return out


def quantile(values: List[float], q: float) -> float:
    """Nearest-rank quantile: an observed value, never an interpolation."""
    ordered = sorted(values)
    rank = max(1, -(-int(q * 100) * len(ordered) // 100))
    return ordered[rank - 1]


def summary(values: List[float]) -> Dict[str, Any]:
    return {
        "n": len(values),
        "min": min(values),
        "median": statistics.median(values),
        "p90": quantile(values, 0.90),
        "p99": quantile(values, 0.99),
        "max": max(values),
        "sum": sum(values),
    }


def main(args: argparse.Namespace) -> int:
    from src.call_log import sweep

    key = sweep._resolve_key(None)
    if key is None:
        logger.error("No OPENROUTER_API_KEY.")
        return 1

    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    with httpx.Client(timeout=sweep.FETCH_TIMEOUT) as client:
        for generation_id in ARCHIVED_IDS if args.archived_only else ids(args.n):
            t0 = time.perf_counter()
            error = None
            response = None
            try:
                response = client.get(sweep.GENERATION_URL, params={"id": generation_id},
                                      headers=sweep._headers(key))
            except httpx.RequestError as exc:
                error = exc
            elapsed = time.perf_counter() - t0
            answer = sweep._read(generation_id, response, error)
            rows.append({
                "id": generation_id,
                "seconds": round(elapsed, 4),
                "status": None if response is None else response.status_code,
                "answer": answer.kind,
                "detail": answer.detail,
                "bytes": None if response is None else len(response.content),
            })
    finished = datetime.now(timezone.utc).isoformat(timespec="seconds")

    times = [r["seconds"] for r in rows]
    result = {
        "started_utc": started,
        "finished_utc": finished,
        "fetch_timeout": sweep.FETCH_TIMEOUT,
        "pass_limit": sweep.PASS_LIMIT,
        "all": summary(times),
        "first": rows[0]["seconds"],
        "after_first": summary(times[1:]) if len(times) > 1 else None,
        "by_answer": {
            kind: summary([r["seconds"] for r in rows if r["answer"] == kind])
            for kind in sorted({r["answer"] for r in rows})
        },
        "by_status": {
            str(status): sum(1 for r in rows if r["status"] == status)
            for status in sorted({r["status"] for r in rows}, key=str)
        },
        "fetches": rows,
    }
    os.makedirs(args.out_dir, exist_ok=True)
    stamp = started[11:19].replace(":", "")
    path = os.path.join(args.out_dir, f"timings-{stamp}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    logger.info("by status: %s", result["by_status"])
    logger.info("all: %s", result["all"])
    logger.info("first: %s; after first: %s", result["first"], result["after_first"])
    for kind, s in result["by_answer"].items():
        logger.info("%s: %s", kind, s)
    logger.info("written to %s", path)
    return 0


if __name__ == "__main__":
    import sys

    # Parsed, and the call log refused, before the seam (#462, #516's review);
    # the seam sets up logging.
    arguments = parse_args()
    with call_log_run_sync(capture_attempts=False):
        code = main(arguments)
    sys.exit(code)
