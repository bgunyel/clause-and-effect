"""
Complete pending ``llm_attempt`` rows from OpenRouter's generation endpoint.

The standalone half of decision 18 (#436): every entry point sweeps one pass at
exit, and this mops up what those left — rows still inside the endpoint's lag
when their process exited, or a backlog one pass did not reach. Re-runnable at
any time and as often as wanted: the working set is global, stamped rows leave
it, and a row looked at in the last 60 s is held back by the floor, so a second
run straight after the first fetches nothing it already asked.

    python -m src.scripts.enrichment_sweep [--passes N]

**It enters the seam itself** (``call_log_run_sync``), as every entry point
does, and the seam's own exit hook then runs one more pass after this one.
That pass is the same sweep and is not suppressed: after a run that emptied
the working set it reads an empty set and fetches nothing, and after one that
hit ``--passes`` it is one pass more of the same work.

Exit code 0 when the sweep ran to the end of its working set or its passes,
1 when the call log is not connected or the sweep stopped early — no key, an
endpoint that refused or could not be reached, or a pass that rolled back —
which the last log line names.
"""
from __future__ import annotations

import argparse
import logging
import sys
from typing import List

from src.call_log_run import call_log_run_sync

logger = logging.getLogger(__name__)

DEFAULT_PASSES = 20


def main(argv: List[str] | None = None, *, connected: bool = True) -> int:
    from src.db import sweep
    from src.db.repos import SyncCallLog

    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument(
        "--passes", type=int, default=DEFAULT_PASSES,
        help=(
            f"passes of up to {sweep.PASS_LIMIT} rows each, one transaction per pass "
            f"(default {DEFAULT_PASSES})"
        ),
    )
    args = ap.parse_args(argv)
    if args.passes < 1:
        ap.error("--passes must be at least 1")
    if not connected:
        logger.info("Enrichment sweep: the call log is not connected; nothing was swept.")
        return 1

    report = sweep.sweep_sync(SyncCallLog(), passes=args.passes)
    return 0 if report.stopped is None else 1


if __name__ == "__main__":
    # The exit code leaves after the seam: a `sys.exit` inside it would read as
    # an unfinished run.
    with call_log_run_sync() as verdict:
        code = main(connected=verdict)
    sys.exit(code)
