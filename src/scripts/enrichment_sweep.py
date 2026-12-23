"""
Complete pending ``llm_attempt`` rows from OpenRouter's generation endpoint.

The standalone half of decision 18 (#436): every entry point sweeps one pass at
exit, and this mops up what those left — rows still inside the endpoint's lag
when their process exited, or a backlog one pass did not reach, or one an
exit's budget cut short (#468). It sweeps with no budget, since clearing a
backlog is its job; the exit pass it runs afterwards has one. Re-runnable at
any time and as often as wanted: the working set is global, stamped rows leave
it, and a row looked at in the last 60 s is held back by the floor, so a second
run started after the first has finished fetches nothing it already asked. Two
runs at once can each fetch the same rows: the floor bounds sequential runs
only (#463), and stamps stay correct either way.

    python -m src.scripts.enrichment_sweep [--passes N]

**It enters the seam itself** (``call_log_run_sync``), as every entry point
does, and the seam's own exit hook then runs one more pass after this one.
That pass is the same sweep and is not suppressed: after a run that emptied
the working set it reads an empty set and fetches nothing, and after one that
hit ``--passes`` it is one pass more of the same work. After one that
**stopped** — a refusal, an endpoint that failed its control, a pass that did
not land — it most likely starts straight back into the same condition, on
rows the floor has not held back, and stops the same way: after one refused
fetch, or three failed ones, writing nothing wrongly,
since a stop defers and never stamps. The exception is a pass whose commit
was not confirmed (#465), which the sweep's line names as one that may have
landed (#511): a lost acknowledgement need not recur, so the exit's pass may
well run normally. A retry whose own commit failed is named as a pass that
failed on both tries, and need not recur either. The exit's line is the last
sweep line, so read the command's own line above it for why the command
stopped.

Exit code 0 when the sweep ran to the end of its working set or its passes,
1 when the call log is not connected, when the sweep stopped early — no key, an
endpoint that refused or failed its control, or a pass that did not land or
whose commit was not confirmed — which the sweep's line names, or when the
call log counted a failure during the sweep that the sweep does not account
for. That last is the one a report
cannot show: the repository answers a working set it could not read with
``[]``, the same answer as *nothing pending*, so a sweep over an unreadable log
ends with nothing stopped. The ledger counted it — as a failed read since
#440, so the command counts read failures with write failures — and the seam's
exit report prints the ledger's line (#436's review round 2, F6).

**The pass a sweep stopped on is accounted for** (#511). A pass reported lost
is one failure in the ledger, and the ``Stopped:`` line has named it, so
``report.lost_passes`` is subtracted; until then the command also warned that
it could not account for it. The exit code is 1 either way.

**A set-aside row does not fail the command** (review round 3, C9). The
ledger counts its refused write, as it must count every write that did not
land, and the sweep reports it — a warning naming the row, and *N set aside*
on its line — so those failures are accounted for and subtracted. The trade,
taken knowingly: such a row is refused again on every run (design §*Known
gaps*), so counting it would make the exit code 1 on every run for as long as
it exists, an exit code an operator learns to ignore, and then a real failure
reads the same. The cost is that a **new** set-aside row exits 0 too; it is
named on that run's line and in its warning, and nowhere in the exit code.
"""
from __future__ import annotations

import argparse
import logging
import sys
from typing import List

from src.call_log_run import call_log_run_sync

logger = logging.getLogger(__name__)

DEFAULT_PASSES = 20


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    """
    The command line, parsed and validated. Called before the seam is entered
    (#462), so ``--help``, an unknown flag and a refused ``--passes`` leave
    through argparse's ``SystemExit`` without warming up the call log.

    It imports ``src.call_log.sweep`` for ``PASS_LIMIT`` in the help text, so that
    import now comes before the seam rather than inside it: 0.40s, measured
    three times, loading ``httpx`` and ``sqlalchemy`` and not torch. The
    order changes nothing the seam's patch intercepts, because the patch
    replaces ``send`` on httpx's client classes when the seam is entered,
    whatever imported httpx first.
    """
    from src.call_log import sweep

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
    return args


def main(args: argparse.Namespace, *, connected: bool = True) -> int:
    from src.call_log import sweep
    from src.call_log.repos import SyncCallLog
    from src.call_log.repos.ledger import LEDGER
    from src.call_log.quiet import quiet_httpx

    if not connected:
        logger.info(
            "Enrichment sweep: the call log is not connected — no DB_URL, or unreachable "
            "at warm-up — so this command sweeps nothing; when the log is enabled, the "
            "seam's exit pass still tries once, as it does after any warm-up."
        )
        return 1

    # Reads too (#440): the working set's read is booked as a read, and its
    # failure answers ``[]`` — the same as nothing pending — so the ledger's
    # read count is the only place it shows.
    failed_before = LEDGER.failed + LEDGER.reads_failed
    # One `httpx` line per fetch, over as many passes as `--passes` allows, is
    # noise around the command's own report (#466); the sweep makes every
    # request this command's body makes, so none of them logs its `httpx` line.
    with quiet_httpx():
        report = sweep.sweep_sync(SyncCallLog(), passes=args.passes)
    accounted = report.set_aside + report.lost_passes
    unaccounted = LEDGER.failed + LEDGER.reads_failed - failed_before - accounted
    if unaccounted > 0:
        logger.warning(
            "Enrichment sweep: the call log counted %d failure(s) during the sweep "
            "that it does not account for; see its line in the exit report.", unaccounted,
        )
        return 1
    return 0 if report.stopped is None else 1


if __name__ == "__main__":
    # Parsed before the seam, so `--help` or an argument argparse refuses
    # leaves through its `SystemExit` before the call log warms up and without
    # the seam's report lines (#462). The exit code leaves after the seam: a
    # `sys.exit` inside it would read as a run that did not finish.
    arguments = parse_args()
    with call_log_run_sync() as verdict:
        code = main(arguments, connected=verdict)
    sys.exit(code)
