"""
Does a stalled name lookup hold an exit past the sweep's budget? (#518)

``sweep.EXIT_BUDGET`` bounds the exit sweep's fetches: async under
``asyncio.timeout``, sync with each phase's timeout shrunk to what is left
(#468). Reading the installed connect paths says name resolution escapes both:
the sync one calls ``getaddrinfo`` inside ``socket.create_connection``, which
takes no timeout, and the async one runs it on the loop's default executor,
whose thread a cancelled await leaves running until the process joins it.
This measures that.

**What is run.** One child process per path. It calls ``sweep_sync``, or
``sweep_async`` under ``asyncio.run``, as the seam's exit sweep does — one
pass, ``EXIT_BUDGET``, the client the sweep builds itself — with a fake log
that serves ``--rows`` askable pending rows and a dummy key. **The parent times
the child's exit**, on the same monotonic clock the child stamps its events
with, so the time includes whatever the child does after its ``main`` returns,
the joins the interpreter makes as it shuts down included. Every time printed is
in seconds from the sweep's start.

**Two resolvers, and they are not the same evidence.**

- ``--resolver patch``: ``socket.getaddrinfo`` is replaced by one that sleeps
  ``--stall`` seconds and raises ``socket.gaierror``, as a resolver that gave
  up does. This exercises the code path, **not a real resolver**. ``--stall 0``
  is the control: the same failure with no stall.
- ``--resolver stub``: nothing is replaced. The C library's own resolver asks a
  DNS server on ``127.0.0.1:53`` that this script runs and that **never
  answers**, and gives up after whatever ``/etc/resolv.conf`` says.
  ``getaddrinfo`` is only wrapped, to time it. It needs a ``resolv.conf``
  naming ``127.0.0.1`` alone, so it is run in a container with no network.
  **How long a lookup takes is set by that whole file**, the search list too:
  Docker copies the host's ``search`` line in unless told otherwise, and one
  makes glibc ask the name again, doubling the time (#518's review).
  ``--dns-search .`` leaves no search line, ``--dns-search lan`` one domain::

      docker run --rm --network none --dns 127.0.0.1 --dns-search . \\
          --dns-option timeout:5 --dns-option attempts:2 \\
          --user "$(id -u):$(id -g)" -e DB_URL= -e PYTHONDONTWRITEBYTECODE=1 \\
          -v "$PWD:$PWD:ro" -v "$OUT:$OUT" \\
          -v "$HOME/.local/share/uv/python:$HOME/.local/share/uv/python:ro" \\
          -w "$PWD" ubuntu:24.04 .venv/bin/python -m \\
          scripts.probe_sweep_name_resolution --resolver stub --rows 1 --out-dir "$OUT"

  with ``OUT`` an existing directory and ``.venv`` built by ``uv sync`` on the
  host.

The patch mode, on the host:

    DB_URL= uv run python -m scripts.probe_sweep_name_resolution \\
        --resolver patch --stall 60 --rows 1 --out-dir <dir>

**No database, no model API and no network**: the lookup stalls, then fails,
before any request can be sent.

**A Ctrl-C** is measured with ``--sigint AT [AT ...]``: the parent sends the
child a SIGINT at each of those times that finds it still running, in either
resolver mode. Use the stub for it. The patch's ``time.sleep`` in the main
thread is interrupted by a signal and ``getaddrinfo`` is not, so the patch
shows the sync path freed when it is not (#518's review).

Run it with the call log off; with it on, the
script refuses before it enters the seam. The seam is entered with
``capture_attempts=False``: nothing is sent for a patch to see.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from src.call_log_run import call_log_run, call_log_run_sync

logger = logging.getLogger(__name__)

# What a child prints in front of each event, so the parent can tell an event
# from a log line on the same stream.
EVENT = "PROBE-EVENT "
DUMMY_KEY = "sk-or-probe-518-not-a-key"
STUB_ADDRESS = ("127.0.0.1", 53)


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--resolver", choices=("patch", "stub"), required=True)
    ap.add_argument("--stall", type=float, default=None,
                    help="seconds the patched getaddrinfo sleeps; patch mode only")
    ap.add_argument("--rows", type=int, default=1, help="pending rows the fake log serves")
    ap.add_argument("--paths", nargs="+", choices=("sync", "async"), default=["sync", "async"])
    ap.add_argument("--sigint", nargs="+", type=float, default=[], metavar="AT",
                    help="send the child a SIGINT at each of these seconds")
    ap.add_argument("--out-dir", help="where the result's JSON is written")
    ap.add_argument("--child", choices=("sync", "async"), help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if (args.stall is None) != (args.resolver == "stub"):
        ap.error("--stall is for --resolver patch, which needs it: the stub's stall is "
                 "resolv.conf's timeout and attempts")
    if args.rows < 1:
        ap.error("--rows must be at least 1")
    if args.child is None and args.out_dir is None:
        ap.error("--out-dir is required")
    # Before the seam, so that a refusal does not exit-sweep the log it names
    # (`probe_generation_fetch_timing`, #516's review).
    from src.call_log.engine import is_enabled

    if is_enabled():
        ap.error("the call log is enabled: rerun with DB_URL= so that no exit sweep "
                 "runs against the live log")
    return args


# --- the child ---------------------------------------------------------------


def emit(event: str, **fields: Any) -> None:
    """One line, written and flushed at once: the parent reads them after the exit."""
    line = EVENT + json.dumps({"event": event, "t": time.monotonic(), **fields}) + "\n"
    os.write(sys.stdout.fileno(), line.encode())


def instrument(resolver: str, stall: float | None) -> None:
    """
    Replace ``socket.getaddrinfo`` with one that reports each call. In patch
    mode it also stands in for the resolver; in stub mode it calls the real one.
    Both connect paths read the name from the ``socket`` module at call time.
    """
    real = socket.getaddrinfo

    def timed(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        call = uuid.uuid4().hex[:8]
        emit("lookup_start", call=call, host=name, thread=threading.current_thread().name)
        try:
            if resolver == "patch":
                time.sleep(stall)
                raise socket.gaierror(socket.EAI_AGAIN, "probe: the resolver gave up")
            return real(host, *args, **kwargs)
        except BaseException as exc:
            emit("lookup_end", call=call, raised=f"{type(exc).__name__}: {exc}")
            raise

    socket.getaddrinfo = timed


def fake_log(rows: int, asynchronous: bool) -> Any:
    """A repository that serves ``rows`` pending rows and takes any writes."""
    from src.call_log.repos.statements import EnrichmentLanded

    pending = [(uuid.UUID(int=i + 1), f"gen-probe518-{i}", False) for i in range(rows)]

    def writes_taken(writes: list) -> Any:
        emit("writes", outcomes=[w.outcome and w.outcome.value for w in writes])
        return EnrichmentLanded(len(writes))

    class Sync:
        def pending_enrichment(self, llm_server: str, *, limit: int) -> list:
            return pending

        def newest_pending(self, llm_server: str) -> str:
            return "gen-probe518-newest"

        def enrich_attempts(self, writes: list) -> Any:
            return writes_taken(writes)

    class Async:
        async def pending_enrichment(self, llm_server: str, *, limit: int) -> list:
            return pending

        async def newest_pending(self, llm_server: str) -> str:
            return "gen-probe518-newest"

        async def enrich_attempts(self, writes: list) -> Any:
            return writes_taken(writes)

    return Async() if asynchronous else Sync()


def measured(args: argparse.Namespace) -> tuple[Any, Dict[str, Any]]:
    """The fake log and the arguments of one child's sweep, the lookup instrumented."""
    from src.call_log import sweep

    instrument(args.resolver, args.stall)
    log = fake_log(args.rows, asynchronous=args.child == "async")
    return log, {"passes": 1, "api_key": DUMMY_KEY, "budget": sweep.EXIT_BUDGET}


def emit_start() -> None:
    from src.call_log import sweep

    emit("sweep_start", budget=sweep.EXIT_BUDGET, fetch_timeout=sweep.FETCH_TIMEOUT)


def emit_return(report: Any) -> None:
    emit("sweep_returned", fetched=report.fetched, stopped=report.stopped)


def child_sync(args: argparse.Namespace) -> None:
    from src.call_log import sweep

    log, kwargs = measured(args)
    emit_start()
    emit_return(sweep.sweep_sync(log, **kwargs))


async def sweep_once_async(args: argparse.Namespace) -> None:
    from src.call_log import sweep

    log, kwargs = measured(args)
    emit_start()
    emit_return(await sweep.sweep_async(log, **kwargs))


async def child_async(args: argparse.Namespace) -> None:
    async with call_log_run(capture_attempts=False):
        await sweep_once_async(args)


# --- the parent --------------------------------------------------------------


class SilentResolver:
    """A DNS server that reads every query and answers none. It records them."""

    def __init__(self) -> None:
        self.queries: list[tuple[float, str, int]] = []
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(STUB_ADDRESS)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            packet, _ = self._socket.recvfrom(4096)
            self.queries.append((time.monotonic(), *question(packet)))


def question(packet: bytes) -> tuple[str, int]:
    """The name and type asked for by one DNS query: labels after the 12-byte header."""
    labels, at = [], 12
    while packet[at]:
        labels.append(packet[at + 1: at + 1 + packet[at]].decode("ascii", "replace"))
        at += packet[at] + 1
    return ".".join(labels), int.from_bytes(packet[at + 1: at + 3], "big")


def resolv_conf() -> List[str]:
    with open("/etc/resolv.conf", encoding="utf-8") as fh:
        return [line.strip() for line in fh if line.strip() and not line.startswith("#")]


def conf_name(conf: List[str]) -> str:
    """
    The part of a stub result's file name that says what set the lookup's time:
    the ``options`` and the search list, both of them.
    """
    def words(keyword: str) -> str:
        line = " ".join(line.split(None, 1)[1] for line in conf if line.startswith(keyword))
        return "".join(c for c in line.replace(".", "dot") if c.isalnum())

    search = words("search")
    return (words("options") or "defaults") + (f"-search{search}" if search else "-nosearch")


def run_child(command: List[str], sigint: List[float]) -> tuple[int, str, str, float, list]:
    """
    Run one child, sending it a SIGINT at each of ``sigint``'s times after its
    sweep starts. Returns its exit code, output, errors, the time it was seen
    to have exited, and the time of each signal sent: a child already gone is
    sent none.
    """
    with tempfile.TemporaryFile("w+") as errors:
        child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, text=True)
        output, start, sent = [], None, []
        for line in child.stdout:
            output.append(line)
            if EVENT in line and json.loads(line.split(EVENT, 1)[1])["event"] == "sweep_start":
                start = json.loads(line.split(EVENT, 1)[1])["t"]
                break
        if start is not None:
            for at in sorted(sigint):
                try:
                    child.wait(timeout=max(start + at - time.monotonic(), 0))
                    break
                except subprocess.TimeoutExpired:
                    sent.append(time.monotonic())
                    child.send_signal(signal.SIGINT)
        output.append(child.stdout.read())
        child.wait()
        exited = time.monotonic()
        errors.seek(0)
        return child.returncode, "".join(output), errors.read(), exited, sent


def measure(path: str, args: argparse.Namespace, stub: SilentResolver | None) -> Dict[str, Any]:
    command = [sys.executable, "-m", __spec__.name,
               "--child", path, "--resolver", args.resolver, "--rows", str(args.rows)]
    if args.stall is not None:
        command += ["--stall", str(args.stall)]
    queries_before = 0 if stub is None else len(stub.queries)
    returncode, stdout, stderr, exited, sent = run_child(command, args.sigint)

    events = [json.loads(line.split(EVENT, 1)[1])
              for line in stdout.splitlines() if EVENT in line]
    by_name = {e["event"]: e for e in events}
    # An interrupted child may die with the sweep unreturned: that is a result.
    if "sweep_start" not in by_name or (
            not sent and (returncode != 0 or "sweep_returned" not in by_name)):
        raise RuntimeError(f"the {path} child did not measure: exit {returncode}\n"
                           f"{stdout}\n{stderr}")
    start = by_name["sweep_start"]["t"]

    def since(t: float) -> float:
        return round(t - start, 3)

    ends = {e["call"]: e for e in events if e["event"] == "lookup_end"}
    lookups = [{
        "host": e["host"],
        "thread": e["thread"],
        "started": since(e["t"]),
        "ended": since(ends[e["call"]]["t"]) if e["call"] in ends else None,
        "raised": ends.get(e["call"], {}).get("raised"),
    } for e in events if e["event"] == "lookup_start"]
    ran = by_name.get("asyncio_run_returned")
    returned = by_name.get("sweep_returned")
    result = {
        "path": path,
        "budget": by_name["sweep_start"]["budget"],
        "fetch_timeout": by_name["sweep_start"]["fetch_timeout"],
        "sweep_returned": None if returned is None else since(returned["t"]),
        "asyncio_run_returned": None if ran is None else since(ran["t"]),
        "process_exited": since(exited),
        "fetched": None if returned is None else returned["fetched"],
        "stopped": None if returned is None else returned["stopped"],
        "writes": by_name.get("writes", {}).get("outcomes"),
        "lookups": lookups,
        "warnings": [line for line in stderr.splitlines() if "Warning" in line],
        "sigints": [since(t) for t in sent],
        "returncode": returncode,
        "keyboard_interrupt": "KeyboardInterrupt" in stderr,
    }
    if stub is not None:
        result["dns_queries"] = [{"at": since(t), "name": name, "type": qtype}
                                 for t, name, qtype in stub.queries[queries_before:]]
    def seconds(value: float | None) -> str:
        return "      -  " if value is None else f"{value:7.2f} s"

    logger.info(
        "%-5s sweep returned %s | asyncio.run returned %s | process exited %7.2f s | "
        "%d lookups, %d SIGINTs, exit %d",
        path, seconds(result["sweep_returned"]), seconds(result["asyncio_run_returned"]),
        result["process_exited"], len(lookups), len(sent), returncode,
    )
    return result


def main(args: argparse.Namespace) -> int:
    stub = None
    conf = resolv_conf()
    if args.resolver == "stub":
        servers = [line.split()[1] for line in conf if line.startswith("nameserver")]
        if servers != [STUB_ADDRESS[0]]:
            logger.error("/etc/resolv.conf names %s, not %s alone: run it in the container "
                         "the module docstring gives.", servers, STUB_ADDRESS[0])
            return 1
        stub = SilentResolver()

    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results = [measure(path, args, stub) for path in args.paths]
    record = {
        "started_utc": started,
        "resolver": args.resolver,
        "stall": args.stall,
        "rows": args.rows,
        "sigint": args.sigint,
        "python": sys.version.split()[0],
        "resolv_conf": conf,
        "proxy_variables": sorted(k for k in os.environ if k.lower().endswith("_proxy")),
        "results": results,
    }
    os.makedirs(args.out_dir, exist_ok=True)
    what = f"stall{args.stall:g}" if args.resolver == "patch" else conf_name(conf)
    # The first time and how many, so that two schedules started in one second
    # do not name one file.
    interrupted = f"-sigint{min(args.sigint):g}x{len(args.sigint)}" if args.sigint else ""
    stamp = started[11:19].replace(":", "")
    path = os.path.join(
        args.out_dir,
        f"{args.resolver}-{what}-rows{args.rows}-{'-'.join(args.paths)}{interrupted}-{stamp}.json",
    )
    with open(path, "x", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2)
        fh.write("\n")
    logger.info("written to %s", path)
    return 0


if __name__ == "__main__":
    # Parsed, and the call log refused, before the seam (#462); the seam sets up
    # logging.
    arguments = parse_args()
    if arguments.child is not None:
        # A terminal's Ctrl-C: a child started under an ignored SIGINT would
        # otherwise keep ignoring it, and `--sigint` would measure nothing.
        signal.signal(signal.SIGINT, signal.default_int_handler)
    if arguments.child == "async":
        asyncio.run(child_async(arguments))
        # Stamped out here: what `asyncio.run` joins before returning is timed.
        emit("asyncio_run_returned")
        sys.exit(0)
    with call_log_run_sync(capture_attempts=False):
        if arguments.child == "sync":
            child_sync(arguments)
            code = 0
        else:
            code = main(arguments)
    sys.exit(code)
