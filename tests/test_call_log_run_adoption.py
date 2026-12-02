"""
Every entry point enters the call-log seam (#12, #433). The static net.

**Enumerated, never listed.** The entry points are the tracked ``.py`` files
under ``src/`` and ``scripts/`` with an ``if __name__ == "__main__"`` block,
found by ``git ls-files`` and read with ``ast``. Not a filesystem walk: a walk of
this repository also finds the untracked full copies under ``.claude/worktrees/``,
which are stale by construction and would turn this red on files nobody edited.
Not by directory: ``src/eval/sufficiency/judge.py``, ``src/eval/golden_qa.py``
and ``src/main_dev.py`` sit in neither ``scripts/`` nor ``src/scripts/``, and a
hand-derived list once missed exactly those three. The scope is ``src/`` and
``scripts/`` because that is where code that can reach a model lives;
``.github/scripts/check_hooks_ci.py`` is CI tooling for the hook suite, outside
it, and imports nothing from ``src/``.

**The enumeration never raises at import** (#453). It runs at module level, so
the parametrized tests can be built from it, and an exception there is a
collection error that stops the module before any test is named. So git's
failure, and each tracked file that cannot be read or parsed, becomes an error
string that ``test_the_enumeration_read_every_tracked_file`` fails on. That
test asserts on the error itself because a ``parametrize`` over no entry points
skips: an enumeration that found nothing would otherwise read as nothing wrong.
The floor tests fail beside it, naming the same error, and do not skip, for the
same reason. ``tests/test_db_pin_read.py`` still runs ``git`` at import, a
recorded trade of #444's, so a git-less ``pytest tests/`` still stops there.

**Which seam is derived too**: a file that calls ``asyncio.run`` runs a loop and
must ``async with call_log_run()``; a file that may run one some other way fails
as unrecognised, below; any other must ``with call_log_run_sync()``.
The split is process shape, not whether the file calls a model, which is what
makes it checkable without judgement.

**A loop run any other way is unreadable, and unreadable is red** (#453). Only
the literal ``asyncio.run(...)``, through the name ``asyncio``, is read as a
loop; a file that ran one through ``from asyncio import run``, an alias,
``run_until_complete`` or ``anyio.run`` used to be read as sync, told to
``with call_log_run_sync()``, and passed — and the sync seam cannot dispose an
async engine built on that loop (``src/call_log_run.py``). The classifier now
has a third answer. A file is *unrecognised* when it imports ``asyncio`` under
an alias, imports anything ``from asyncio``, imports ``anyio`` or ``trio``, or
calls anything named ``run_until_complete``, ``run_forever`` or ``Runner``, and
an unrecognised file fails and is told to use the literal spelling. The rule is
on imports and loop-specific names, not on calls named ``run``:
``src/scripts/generate_chunks.py`` calls ``chunker.run(...)``, and a rule on that
name would be red on it. It matched none of the entry points when it was
written. **The trade**: an unrecognised marker wins even beside a literal
``asyncio.run``, so ``from asyncio import Semaphore`` in a file that runs its
loop correctly is red; the fix is one edit, ``asyncio.Semaphore``. What it still
cannot read is a loop reached through a name it never sees — ``getattr``, an
import inside ``importlib`` — or a loop library not named here. ``LOOP_SHAPES``
pins each, the trade included.

**There is no exemption list, and there will not be one.** Every entry point
adopts the seam, which costs a third of a second where it is unnecessary: no
``DB_URL``, no patch, one INFO line of the seam's own — and the logging it
configures, which on an entry point that prints its report lets library
INFO records onto stdout beside it (``src/logging_setup.py``). An exemption list is a
maintained artifact whose wrong entries are silent, which is the defect this
test exists to catch, rebuilt inside it. To exempt a file, delete its
``__main__``; that is an honest edit that says what it means.

**The first exemption request will be for ``src/main_dev.py``** — "a living file
that may change abruptly". It is the wrong file to exempt: it is the only caller
of ``ComplianceAgent.ask()``, so the only thing that exercises the sync product
path at all, and a file that changes abruptly is the one least likely to keep a
seam through an edit unless something checks.

**Entered means reached and wrapping.** A ``with`` item that names the seam is
not enough: a seam in a function nothing calls, or a ``with`` whose body does
nothing beside a bare ``main()``, both mention it and neither enters it — and
both passed this test once (#450 review round 1, G2). So the seam counts only
where it is **reached** from the ``__main__`` block, through calls to the
file's own module-level functions — ``asyncio.run(_run())`` is a call to
``_run`` like any other — and only when its body **calls one of those
functions**. That takes in all three shapes the entry points use today: the
seam in the ``__main__`` block (``with call_log_run_sync(): code = main()``),
in a coroutine ``asyncio.run`` is handed (``_run``), and in a coroutine handed
to ``asyncio.run`` by a ``main()`` the block calls
(``gdpr_test_data_generation.py``). It refuses one correct shape, a seam in a
function defined *inside* the ``__main__`` block, because reachability follows
module-level functions only; no entry point is written that way, and the fix
is to move the function out. ``SHAPES`` pins each, the trade included.

**What this cannot prove**: that the function the seam's body calls is the one
that reaches models, that nothing calls it again after the block, or that a
call reached through an import does anything at all — reachability stops at
the file's edge. The runtime net is ``build_structured_llm``'s warning
(``src/llm/structured.py``), which a direct ``get_llm`` caller never reaches —
so for an entry point that builds its models only that way, this test is the
only net there is (the product path builds through ``build_structured_llm``
since #434, and ``main_dev.py`` is warned on that path). This one is worth
having beside it because a probe run spends money, and commit time is before
the spend.

**A probe that wraps ``send`` says which side of the seam's patch it wants.**
The seam's patch is installed before ``main()``, so it sits inside any wrapper
a probe puts on ``httpx``'s ``send``: right for a fault injector, wrong for a
probe that measures the wire (``src/call_log_run.py`` has the measurement). So
a file that writes ``send`` must pass ``capture_attempts=`` to its seam
explicitly — the default is not a decision anybody made — and which files say
``False`` is pinned as a literal, because that set is the decision.

**A write to ``send`` is found by any spelling of its receiver** (#453). The
rule once asked for an assignment to ``httpx.AsyncClient.send`` or
``httpx.Client.send`` spelled exactly so, and a probe that wrapped ``send``
through ``setattr``, ``from httpx import AsyncClient`` or an annotated
assignment was never asked, and inherited ``True``. Now a file writes ``send``
when any ``=``, annotated or augmented assignment has an attribute named
``send`` anywhere in its target, on any receiver, or when any call passes the
string ``"send"`` as an argument, positional or keyword — which takes in
``setattr`` and ``patch.object``. It matched exactly the four known patchers
when it was written. **The trade**: a file that passes ``"send"`` for an
unrelated reason, or assigns to some other object's ``send``, is asked to state
``capture_attempts=`` too. That costs one keyword and never a permission.
``SEND_SHAPES`` pins each, the trade included.
"""
import ast
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git_ls_files(root: Path) -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "src/*.py", "scripts/*.py"],
        cwd=root, capture_output=True, text=True, check=True,
    )
    # NUL-separated, so a tracked path with a space in it is one path.
    return [path for path in listed.stdout.split("\0") if path]


def _enumerate(
    root: Path, lister: Callable[[Path], list[str]] = _git_ls_files,
) -> tuple[dict[str, ast.Module], list[str]]:
    """
    ``(trees of the entry points, errors)``, sorted by path. Never raises: it
    runs at import, where an exception is a collection error and not a failing
    test, so git's failure and each file that cannot be read or parsed become
    an error string, and ``test_the_enumeration_read_every_tracked_file`` fails
    on them by name.
    """
    try:
        listed = lister(root)
    except subprocess.CalledProcessError as error:
        return {}, [f"`git ls-files` exited {error.returncode}: {(error.stderr or '').strip()}"]
    except OSError as error:
        return {}, [f"`git ls-files` could not run: {error}"]
    trees, errors = {}, []
    for path in sorted(listed):
        try:
            tree = ast.parse((root / path).read_text(), filename=path)
        except (SyntaxError, ValueError, OSError) as error:
            errors.append(f"{path}: {type(error).__name__}: {error}")
            continue
        if _has_main_guard(tree):
            trees[path] = tree
    return trees, errors


def _has_main_guard(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            names = [node.test.left, *node.test.comparators]
            if any(isinstance(n, ast.Name) and n.id == "__name__" for n in names) and any(
                isinstance(n, ast.Constant) and n.value == "__main__" for n in names
            ):
                return True
    return False


def _called_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _runs_a_loop(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "asyncio"
        for node in ast.walk(tree)
    )


_LOOP_LIBRARIES = {"anyio", "trio"}
_LOOP_CALLS = {"run_until_complete", "run_forever", "Runner"}


def _unreadable_loop_markers(tree: ast.Module) -> list[str]:
    """
    What in the file could run a loop by some spelling other than the literal
    ``asyncio.run`` through ``import asyncio``. Imports and loop-specific call
    names, never the name ``run``, which ``chunker.run(...)`` also has.
    """
    markers = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top == "asyncio" and alias.asname not in (None, "asyncio"):
                    markers.append((node.lineno, f"`import {alias.name} as {alias.asname}`"))
                elif top in _LOOP_LIBRARIES:
                    markers.append((node.lineno, f"`import {alias.name}`"))
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            top = node.module.split(".")[0]
            if top == "asyncio" or top in _LOOP_LIBRARIES:
                markers.append((node.lineno, f"`from {node.module} import ...`"))
        elif _called_name(node) in _LOOP_CALLS:
            markers.append((node.lineno, f"a call to `{_called_name(node)}`"))
    return [f"line {line}: {what}" for line, what in sorted(markers)]


def _loop_shape(tree: ast.Module) -> tuple[str, list[str]]:
    """
    ``("unrecognised", markers)`` when the file has any unreadable marker, even
    beside a literal ``asyncio.run``; else ``("loop", [])`` or ``("sync", [])``.
    """
    markers = _unreadable_loop_markers(tree)
    if markers:
        return "unrecognised", markers
    return ("loop" if _runs_a_loop(tree) else "sync"), []


SEAMS = {"call_log_run", "call_log_run_sync"}


def _main_block(tree: ast.Module) -> ast.If:
    return next(
        node for node in tree.body
        if isinstance(node, ast.If) and _has_main_guard(ast.Module(body=[node], type_ignores=[]))
    )


def _module_functions(tree: ast.Module) -> dict[str, ast.AST]:
    return {
        node.name: node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _executed(root: ast.AST):
    """
    The nodes that run when ``root`` does: ``ast.walk`` without descending into
    a nested definition, whose body runs only if something calls it. A
    function's own body is walked, since reaching it is what calling it means.
    """
    stack = list(root.body) if isinstance(root, (ast.FunctionDef, ast.AsyncFunctionDef)) else [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(
            child for child in ast.iter_child_nodes(node) if not isinstance(child, _DEFINITIONS)
        )


def _calls_into(nodes: list[ast.AST], functions: dict[str, ast.AST]) -> set[str]:
    """The file's own module-level functions called wherever ``nodes`` run."""
    return {
        node.func.id
        for root in nodes for node in _executed(root)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in functions
    }


def _seams_entered(tree: ast.Module) -> list[tuple[str, str, ast.AST]]:
    """
    ``(statement, called, call)`` for every ``with`` item naming a seam that is
    reached from the ``__main__`` block and whose body calls into the file.
    """
    functions = _module_functions(tree)
    reached: list[ast.AST] = [_main_block(tree)]
    seen: set[str] = set()
    frontier = _calls_into(reached, functions)
    while frontier - seen:
        name = (frontier - seen).pop()
        seen.add(name)
        reached.append(functions[name])
        frontier |= _calls_into([functions[name]], functions)

    found = []
    for root in reached:
        for node in _executed(root):
            if not isinstance(node, (ast.With, ast.AsyncWith)):
                continue
            if not _calls_into(node.body, functions):
                continue
            kind = "async with" if isinstance(node, ast.AsyncWith) else "with"
            for item in node.items:
                name = _called_name(item.context_expr)
                if name in SEAMS:
                    found.append((kind, name, item.context_expr))
    return found


def _assignment_targets(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return [node.target]
    return []


def _patches_send(tree: ast.Module) -> bool:
    """
    Whether the file may write a ``send`` attribute: any assignment to an
    attribute named ``send``, on any receiver however spelled, or any call
    passing the string ``"send"`` (``setattr``, ``patch.object``).
    """
    for node in ast.walk(tree):
        for target in _assignment_targets(node):
            if any(
                isinstance(part, ast.Attribute) and part.attr == "send"
                for part in ast.walk(target)
            ):
                return True
        if isinstance(node, ast.Call) and any(
            isinstance(arg, ast.Constant) and arg.value == "send"
            for arg in [*node.args, *(keyword.value for keyword in node.keywords)]
        ):
            return True
    return False


def _capture_attempts(call: ast.Call) -> object:
    """The literal ``capture_attempts=`` a seam call passes, or ``MISSING``."""
    for keyword in call.keywords:
        if keyword.arg == "capture_attempts" and isinstance(keyword.value, ast.Constant):
            return keyword.value.value
    return MISSING


MISSING = object()


def _choices(tree: ast.Module) -> set[object]:
    """Every ``capture_attempts=`` the file's entered seams pass, ``MISSING`` included."""
    return {_capture_attempts(call) for _, _, call in _seams_entered(tree)}


TREES, ENUMERATION_ERRORS = _enumerate(REPO_ROOT)
ENTRY_POINTS = list(TREES)


def _unless_the_enumeration_failed() -> str:
    """A floor's failure message, naming the enumeration's error if it had one."""
    if not ENUMERATION_ERRORS:
        return "The enumeration read every tracked file; the files themselves changed."
    return "The enumeration failed, so this floor cannot be met:\n" + "\n".join(ENUMERATION_ERRORS)


def test_the_enumeration_finds_the_entry_points_a_list_once_missed():
    """
    A floor, not a count: the three files outside the scripts directories that
    the first hand-made list left out, and one of each kind beside them. A
    count would be a list in disguise and go red on every new probe.
    """
    assert {
        "src/eval/sufficiency/judge.py",
        "src/eval/golden_qa.py",
        "src/main_dev.py",
        "scripts/probe_a2_panel.py",
        "src/scripts/generate_chunks.py",
    } <= set(ENTRY_POINTS), _unless_the_enumeration_failed()
    assert "scripts/probe_spend.py" not in ENTRY_POINTS


def test_the_enumeration_read_every_tracked_file():
    """
    The enumeration runs at import and never raises there, so a failure of it
    is reported here and not as a collection error. With no entry points the
    parametrized tests below would skip rather than fail, which is why this one
    asserts on the error itself.
    """
    assert not ENUMERATION_ERRORS, (
        "The entry points could not be enumerated, so the tests below ran on "
        "fewer files than there are, or none:\n" + "\n".join(ENUMERATION_ERRORS)
    )


def test_a_failing_git_is_reported_with_its_stderr(tmp_path):
    def failing_git(root):
        raise subprocess.CalledProcessError(
            128, ["git", "ls-files"], stderr="fatal: not a git repository: '/nonexistent'\n",
        )

    trees, errors = _enumerate(tmp_path, failing_git)

    assert trees == {}
    assert errors == [
        "`git ls-files` exited 128: fatal: not a git repository: '/nonexistent'",
    ]


def test_a_missing_git_is_reported(tmp_path):
    def no_git(root):
        raise FileNotFoundError(2, "No such file or directory", "git")

    trees, errors = _enumerate(tmp_path, no_git)

    assert trees == {}
    assert errors == [
        "`git ls-files` could not run: [Errno 2] No such file or directory: 'git'",
    ]


def test_a_file_that_does_not_parse_is_reported_and_the_rest_are_read(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "broken.py").write_text("if __name__ == '__main__':\n    main(\n")
    (tmp_path / "scripts" / "fine.py").write_text("if __name__ == '__main__':\n    main()\n")
    (tmp_path / "scripts" / "library.py").write_text("def f():\n    pass\n")

    trees, errors = _enumerate(
        tmp_path, lambda root: ["scripts/broken.py", "scripts/fine.py", "scripts/library.py"],
    )

    assert list(trees) == ["scripts/fine.py"]
    assert len(errors) == 1
    assert errors[0].startswith("scripts/broken.py: SyntaxError: ")


def test_a_tracked_file_missing_from_the_tree_is_reported(tmp_path):
    trees, errors = _enumerate(tmp_path, lambda root: ["scripts/gone.py"])

    assert trees == {}
    assert len(errors) == 1
    assert errors[0].startswith("scripts/gone.py: FileNotFoundError: ")


def test_the_standalone_enrichment_sweep_is_enumerated():
    """
    #436: the standalone sweep enters the seam itself, so the per-file test
    below holds it to the sync seam. Named here because the enumeration reads
    tracked files only: an uncommitted command would be missing from it
    silently, and this would be the line that says so.
    """
    assert "src/scripts/enrichment_sweep.py" in ENTRY_POINTS, _unless_the_enumeration_failed()


@pytest.mark.parametrize("path", ENTRY_POINTS)
def test_every_entry_point_enters_the_seam_of_its_shape(path):
    tree = TREES[path]
    shape, markers = _loop_shape(tree)
    assert shape != "unrecognised", (
        f"{path} may run an event loop in a way this test cannot read, so it "
        "cannot say which seam the file needs: " + "; ".join(markers) + ". Run the "
        "loop as the literal `asyncio.run(...)`, through `import asyncio` and no "
        "alias, and import nothing from asyncio by name; see this test's docstring."
    )
    expected = ("async with", "call_log_run") if shape == "loop" else ("with", "call_log_run_sync")

    assert expected in {(kind, name) for kind, name, _ in _seams_entered(tree)}, (
        f"{path} is an entry point and does not `{expected[0]} {expected[1]}()` "
        "on the path its `__main__` block runs, around a call into the file. "
        "Every entry point enters the call-log seam; see this test's docstring."
    )


SHAPES = {
    "the seam in the block": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        code = main()\n",
        True,
    ),
    "the seam in the coroutine asyncio.run is handed": (
        "async def main():\n    pass\n"
        "async def _run():\n    async with call_log_run():\n        await main()\n"
        "if __name__ == '__main__':\n    asyncio.run(_run())\n",
        True,
    ),
    "the seam one call further, through main()": (
        "async def work():\n    pass\n"
        "async def _run():\n    async with call_log_run():\n        await work()\n"
        "def main():\n    asyncio.run(_run())\n"
        "if __name__ == '__main__':\n    main()\n",
        True,
    ),
    "a seam around nothing, the work after it": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        pass\n    code = main()\n",
        False,
    ),
    "a seam in a module-level function nothing calls": (
        "def main():\n    pass\n"
        "def _never_called():\n    with call_log_run_sync():\n        main()\n"
        "if __name__ == '__main__':\n    main()\n",
        False,
    ),
    "a seam in a function defined in the block and never called": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n    main()\n"
        "    def _never_called():\n        with call_log_run_sync():\n            main()\n",
        False,
    ),
    # The trade: reachability follows the file's module-level functions only,
    # so a seam in a function defined inside the block is refused even when the
    # block calls it. No entry point is written that way; move the function out.
    "TRADE: a seam in a function defined in the block, called": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    def _go():\n        with call_log_run_sync():\n            main()\n"
        "    _go()\n",
        False,
    ),
}


@pytest.mark.parametrize("shape", SHAPES)
def test_the_seam_counts_only_where_it_is_reached_and_wraps(shape):
    source, counts = SHAPES[shape]
    entered = bool(_seams_entered(ast.parse(source)))
    assert entered is counts


LOOP_SHAPES = {
    "asyncio.run through the bare name": (
        "import asyncio\nasync def f():\n    pass\nasyncio.run(f())\n",
        "loop",
    ),
    "a plain sync file": (
        "def main():\n    return 0\nmain()\n",
        "sync",
    ),
    # The false-positive guard: src/scripts/generate_chunks.py calls a method
    # named `run`, and a rule on call names would be red on it.
    "a method named run on something else": (
        "chunker = Chunker()\nchunker.run(regulation)\n",
        "sync",
    ),
    "from asyncio import run": (
        "from asyncio import run\nasync def f():\n    pass\nrun(f())\n",
        "unrecognised",
    ),
    "import asyncio as aio": (
        "import asyncio as aio\nasync def f():\n    pass\naio.run(f())\n",
        "unrecognised",
    ),
    "loop.run_until_complete": (
        "import asyncio\nloop = asyncio.new_event_loop()\nloop.run_until_complete(f())\n",
        "unrecognised",
    ),
    "loop.run_forever": (
        "import asyncio\nloop = asyncio.new_event_loop()\nloop.run_forever()\n",
        "unrecognised",
    ),
    "asyncio.Runner": (
        "import asyncio\nwith asyncio.Runner() as r:\n    r.run(f())\n",
        "unrecognised",
    ),
    "anyio.run": (
        "import anyio\nanyio.run(f)\n",
        "unrecognised",
    ),
    "trio.run": (
        "import trio\ntrio.run(f)\n",
        "unrecognised",
    ),
    "from anyio import run, inside a function": (
        "def main():\n    from anyio import run\n    run(f)\n",
        "unrecognised",
    ),
    # The trade: any `from asyncio import` is unreadable, even beside a literal
    # `asyncio.run`, because the rule is on the import and not on what the
    # imported name is used for. The fix is one edit: `asyncio.Semaphore`.
    "TRADE: from asyncio import anything, beside asyncio.run": (
        "import asyncio\nfrom asyncio import Semaphore\nasync def f():\n    pass\n"
        "asyncio.run(f())\n",
        "unrecognised",
    ),
}


@pytest.mark.parametrize("shape", LOOP_SHAPES)
def test_a_loop_is_read_only_through_the_literal_asyncio_run(shape):
    source, expected = LOOP_SHAPES[shape]
    assert _loop_shape(ast.parse(source))[0] == expected


SEND_SHAPES = {
    "assigned through httpx.AsyncClient.send": (
        "import httpx\nhttpx.AsyncClient.send = wrapped\n",
        True,
    ),
    "assigned through a from-import alias": (
        "from httpx import AsyncClient\nAsyncClient.send = wrapped\n",
        True,
    ),
    "an annotated assignment": (
        "import httpx\nhttpx.Client.send: object = wrapped\n",
        True,
    ),
    "an augmented assignment": (
        "import httpx\nhttpx.Client.send += wrapped\n",
        True,
    ),
    "one target of a tuple assignment": (
        "import httpx\nhttpx.Client.send, other = wrapped, None\n",
        True,
    ),
    "setattr": (
        "import httpx\nsetattr(httpx.AsyncClient, 'send', wrapped)\n",
        True,
    ),
    "patch.object": (
        "import httpx\nfrom unittest import mock\n"
        "with mock.patch.object(httpx.AsyncClient, 'send', wrapped):\n    main()\n",
        True,
    ),
    "patch.object with the attribute as a keyword": (
        "import httpx\nfrom unittest import mock\n"
        "with mock.patch.object(target=httpx.AsyncClient, attribute='send', new=wrapped):\n"
        "    main()\n",
        True,
    ),
    "an entry point that writes no send": (
        "import httpx\nasync def main():\n    async with httpx.AsyncClient() as c:\n"
        "        await c.get('https://example.invalid')\n",
        False,
    ),
    "a call to send is not a write to it": (
        "import httpx\nasync def main(client, request):\n    return await client.send(request)\n",
        False,
    ),
    # The trade: any call that passes the string "send" makes the file a send
    # patcher, whatever the call is for, so this file is asked for one keyword
    # it did not need. It costs a keyword and never a permission.
    "TRADE: the string 'send' passed for another reason": (
        "import logging\nlogging.getLogger(__name__).info('send')\n",
        True,
    ),
}


@pytest.mark.parametrize("shape", SEND_SHAPES)
def test_a_write_to_send_is_found_by_any_spelling(shape):
    source, expected = SEND_SHAPES[shape]
    assert _patches_send(ast.parse(source)) is expected


SEND_PATCHERS = [path for path, tree in TREES.items() if _patches_send(tree)]


def test_the_send_patchers_are_found():
    """A floor, so the next test cannot pass by finding nothing."""
    assert {
        "scripts/probe_header_ab.py",
        "scripts/probe_retry_visibility.py",
        "scripts/probe_three_shape_pool.py",
        "scripts/probe_wire_params.py",
    } <= set(SEND_PATCHERS), _unless_the_enumeration_failed()


@pytest.mark.parametrize("path", SEND_PATCHERS)
def test_a_probe_that_wraps_send_says_which_side_of_the_patch_it_wants(path):
    choices = _choices(TREES[path])

    assert MISSING not in choices and choices <= {True, False}, (
        f"{path} wraps httpx's `send` and enters the seam without a literal "
        "`capture_attempts=`. Say True or False; see this test's docstring."
    )


def test_the_entry_points_that_measure_the_wire_leave_the_patch_off():
    """The decision itself, as a literal: these two time or read the wire."""
    assert {
        path for path in SEND_PATCHERS
        if False in _choices(TREES[path])
    } == {
        "scripts/probe_header_ab.py",
        "scripts/probe_three_shape_pool.py",
    }, _unless_the_enumeration_failed()


def test_an_unreadable_loop_fails_its_entry_point_even_with_the_sync_seam(monkeypatch):
    """
    The per-file test itself, on a planted entry point: no real one is
    unrecognised, so without this the assertion that refuses one is reached by
    nothing. The witness is the shape #453 names — a loop run through
    ``from asyncio import run``, told it was sync, entering the sync seam.
    """
    monkeypatch.setitem(TREES, "scripts/probe_zz_witness.py", ast.parse(
        "from asyncio import run\n"
        "async def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        run(main())\n"
        "        main()\n"
    ))

    with pytest.raises(AssertionError, match="may run an event loop in a way this test cannot read"):
        test_every_entry_point_enters_the_seam_of_its_shape("scripts/probe_zz_witness.py")


def test_the_issue_witness_that_wraps_send_by_setattr_is_asked_to_choose(monkeypatch):
    """
    #453's witness from #450 review round 2: a probe that wraps ``send`` with
    ``setattr`` and enters ``call_log_run()`` with the default. It passed this
    module before ``_patches_send`` read any spelling: 43 passed, at
    ``79aaf8a``, in a scratch clone with the witness tracked.
    """
    witness = ast.parse(
        "import asyncio\nimport httpx\n"
        "async def main():\n    pass\n"
        "async def _run():\n"
        "    setattr(httpx.AsyncClient, 'send', wrapped)\n"
        "    async with call_log_run():\n        await main()\n"
        "if __name__ == '__main__':\n    asyncio.run(_run())\n"
    )
    monkeypatch.setitem(TREES, "scripts/probe_zz_witness.py", witness)

    assert _patches_send(witness) is True
    with pytest.raises(AssertionError, match="without a literal `capture_attempts=`"):
        test_a_probe_that_wraps_send_says_which_side_of_the_patch_it_wants(
            "scripts/probe_zz_witness.py",
        )
