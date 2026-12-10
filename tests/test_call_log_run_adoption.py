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
failure, a listing with nothing in it, and each tracked file that cannot be
read or parsed becomes an error string that
``test_the_enumeration_read_every_tracked_file`` fails on; the ``except``
clauses take ``Exception``, because a tuple of named types was narrower than
"never" (``_enumerate`` has the case). That
test asserts on the error itself because a ``parametrize`` over no entry points
skips: an enumeration that found nothing would otherwise read as nothing wrong.
The floor tests fail beside it, naming the same error, and do not skip, for the
same reason. Every other computation over the trees at import is held to the
same "never": ``_read_the_tree`` is the one function that computes anything
over the trees at import, and ``_send_patchers`` reports a file it cannot read
as an error too (#494 review round 4, N11). The other import-time computation,
``_ASYNCIO_MODULES``, reads the installed asyncio and not the tree. ``tests/test_db_pin_read.py`` still runs ``git`` at import, a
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
an alias, imports anything ``from asyncio``, imports ``anyio``, ``trio`` or
``uvloop``; names ``run_until_complete``, ``run_forever`` or ``Runner``, or
``import_module`` or ``__import__``, called or only referenced, or as a string
— bare or the last part of a dotted name, so ``getattr(loop,
"run_until_complete")`` is read; names asyncio's ``run`` by a dotted string
(``pydoc.locate("asyncio.runners.run")``); reads ``sys.modules``; reaches a
dunder on ``asyncio`` (``asyncio.__dict__["run"]``); uses ``asyncio``, or one
of its submodules as the installed asyncio lists them, as an object rather
than as ``asyncio.<name>`` (``getattr(asyncio.runners, "run")``,
``runners = asyncio.runners``); or names a ``run`` rooted at ``asyncio`` other
than in the call ``asyncio.run(...)`` itself — ``asyncio.runners.run(...)``,
or ``r = asyncio.run`` and then ``r(...)``. An unrecognised file fails, and
each marker in the failure says the edit that removes it. The rule is on
imports, names, strings and references, not on calls named ``run``, nor on
the bare string ``"run"``: ``src/scripts/generate_chunks.py`` calls
``chunker.run(...)``, an argparse choice is ``"run"`` far more often than a
loop is, and a rule on either would be red on them. It matched none of the
entry points when it was written, nor after each widening #494's review asked
for. **The trades**, each refusing and each one edit: an unrecognised
marker wins even beside a literal ``asyncio.run``, so ``from asyncio import
Semaphore`` in a file that runs its loop correctly is red
(``asyncio.Semaphore``); a class or method of the caller's own named
``Runner`` or ``run_forever``, or a dotted string ending in one, is read as
asyncio's (rename it); ``import_module`` of an unrelated module is red (an
``import`` statement); ``anyio`` imported for something other than a loop is
red (use it from a module the file imports); ``asyncio`` or a submodule held
as an object is red, ``patch.object(asyncio, ...)`` included
(``mock.patch("asyncio.sleep")``); and so is a harmless dunder on asyncio, and
``sys.modules`` read for any reason; the same names are read when imported
with ``from``, aliased or not, so ``import sys as s`` is red too (``import
sys``).

**The boundary is a rule, not a list** (#494 review round 3, G4). Three
rounds of review each found a spelling the classifier read as sync, and each
was added to a list of what it still could not read, which claimed to be closed
over a set that is not. So the boundary is stated instead, and stated per
kind of name, because the spellings read differ by kind and a rule that
said "every name, every spelling" was itself untrue of the code (round 4,
G5). The classifier reads a name **where the file spells it whole**, in these
forms and no others:

- a loop name or an importer (``run_until_complete``, ``run_forever``,
  ``Runner``, ``import_module``, ``__import__``): as a name or attribute in an
  expression, an imported name (aliased or not, relative or not), or a string
  that is the name or a dotted or ``module:attr`` name ending in it;
- asyncio's ``run``: as an attribute rooted at ``asyncio`` anywhere but the call
  ``asyncio.run(...)``, or a dotted or ``module:attr`` string that starts at
  ``asyncio`` and ends in ``run``;
- ``asyncio`` and its submodules: as a name or attribute used as an object, a
  dunder reached on one, an aliased ``import``, or any absolute
  ``from asyncio`` import;
- ``sys.modules``: as that attribute, ``from sys import modules``, or ``sys``
  imported under an alias;
- ``anyio``, ``trio`` and ``uvloop``: as an import.

A string naming ``asyncio``, a submodule or ``sys.modules`` is deliberately
**not** read: ``logging.getLogger("asyncio")`` is how a probe quiets asyncio's
logging, and reading the string would refuse it. Nor is the bare string
``"run"``, an argparse choice far more often than a loop. Everything else is
outside by this rule and not by oversight: a name reached only through a
string of that kind (``pkgutil.resolve_name("asyncio").run``), through another
object (``getattr(sys, "modules")``, ``vars(sys)["modules"]``), or built at
run time (``"run_" + "forever"``); code held in a string (``exec``); and a
loop library not named here. That is CLAUDE.md's stopping rule for these
guards — an evasion earns a rule only if it is a shape an agent would
plausibly write by accident, and these are written only on purpose.
``LOOP_SHAPES`` pins the trades, and pins measured evasions as
``UNREADABLE:`` rows, as examples of the boundary and not as the boundary:
the next one found is covered by the rule whether or not it gets a row.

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
where it is **reached** from the ``__main__`` block, through calls by a bare
name to the file's own functions in scope — ``asyncio.run(_run())`` is a call to
``_run`` like any other — and only when its body **calls one of those
functions**. In scope means a module-level function wherever its ``def``
stands, inside the ``__main__`` block or under a module-level ``if`` or ``try``
included, and a function nested in a reached one where its name is visible. A
definition is reached only through a call, wherever it stands, never by being
walked past: a ``def`` that was a direct statement of a walked body once had its
body read as running, and one under an ``if`` did not (#462 review round 1, B).
That takes in all three shapes the entry points use today: the
seam in the ``__main__`` block (``with call_log_run_sync(): code = main(arguments)``),
in a coroutine ``asyncio.run`` is handed (``_run``), and in a coroutine handed
to ``asyncio.run`` by a ``main()`` the block calls
(``gdpr_test_data_generation.py``). Not followed: a method, a function handed on
by reference rather than called, and a lambda called through the name it is
bound to (#503). ``SHAPES`` pins each.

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

**Arguments are parsed before the seam** (#462). argparse leaves by raising
``SystemExit`` — on ``--help``, on an argument it refuses, and on the parser's
own ``error`` or ``exit`` — and the seam re-raises it, so a parse inside the
block breaks the CLAUDE.md rule "call ``sys.exit`` after the block, not inside
it" in the same way a ``sys.exit`` does, by an exit from inside the run. Its
cost is not the same today: measured by #462's triage, it leaves no unfinished
row, because the run row is written at the first call and a
parse comes before any; what it does cost is a ``--help`` that waits for the
warm-up — a connect timeout on an unreachable database — and is followed by
the seam's report lines. The order does not lean on the lazy write, and this
test holds it. Every entry point that takes arguments has one shape:
``parse_args(argv)`` returns the namespace, validation included, ``main(args)``
runs it, and the ``__main__`` block calls the first before the seam — before
``asyncio.run`` in a probe — and hands its result in. **The rule**: nothing
that can raise argparse's ``SystemExit`` is reached from a seam's body, where
reached is what it is for the seam itself — the body, and the file's own
functions it calls, transitively — and also any ``with`` item listed after the
seam's, which is evaluated after the seam is entered. Read in these forms and no
others: a call of ``parse_args``, ``parse_known_args``,
``parse_intermixed_args`` or ``parse_known_intermixed_args`` by that name, bare
or on any receiver; and a call of ``error`` or ``exit`` on a receiver read as a
parser. A receiver is read as a parser when it is a call of ``ArgumentParser``,
``add_parser`` or a class the file derives from one; a call of a function of
the file's own that returns one; or a name the file binds to one. A name is
bound to one by ``=``, an annotated assignment or a walrus, a tuple's element by
position included, one level deep; and as a parameter, by a call of a function
of the file's own that hands it a parser by position or by keyword, or by its
default. A function returns one when a ``return`` of its own hands one back,
whole or as a tuple's element, one level deep. Each route can feed another, so
they are read to a fixed point
(#462 review round 1, A: a parser handed to a validator as ``parser`` was not
read, because only the name it was made under counted). **The trades**, each
refusing and each one edit: an object of the caller's own with a ``parse_args``
method, called inside the seam, is read as a parse (rename it); a parser's name
is read file-wide, not per scope, so a name that is a parser in one function and
something else in another is read as a parser in both (use another name); and a
function is matched to a call by its name, so a parser handed to any function
of that name makes the parameter a parser name everywhere. Outside, by that
rule: a parser made by a factory the file does not define
(``make_parser().error(...)`` with ``make_parser`` imported), held in an
attribute or a container (``self.parser.error(...)``), or bound any other way —
a ``for`` or ``with`` target, a starred unpacking, a ``*`` or ``**`` splat, a
lambda's parameter; a parse in a method, in a function handed on by reference,
or in a lambda called through its name (#503); and a parse reached through a
module the file imports, where reachability stops at the file's edge.
Nor is a seam whose body calls none of the file's own functions read, by either
check, since it is not counted as entered at all; the seam check above refuses
that file, unless a second seam elsewhere in it calls into the file.
``PARSE_SHAPES`` pins the trades and those examples.

**A probe that wraps ``send`` says which side of the seam's patch it wants.**
The seam's patch is installed before ``main()``, so it sits inside any wrapper
a probe puts on ``httpx``'s ``send``: right for a fault injector, wrong for a
probe that measures the wire (``src/call_log_run.py`` has the measurement). So
a file that writes ``send`` must pass ``capture_attempts=`` to its seam
explicitly — the default is not a decision anybody made — and which files say
``False`` is pinned as a literal, because that set is the decision.

**A write to ``send`` is found by any spelling that names it** (#453). The
rule once asked for an assignment to ``httpx.AsyncClient.send`` or
``httpx.Client.send`` spelled exactly so, and a probe that wrapped ``send``
through ``setattr``, ``from httpx import AsyncClient`` or an annotated
assignment was never asked, and inherited ``True``. Now a file writes ``send``
when any ``=``, annotated or augmented assignment has an attribute named
``send`` anywhere in its target, on any receiver; when any string in the file
is ``"send"`` or ends in ``".send"`` — ``setattr``, ``patch.object``, the dotted
``mock.patch("httpx.AsyncClient.send")`` and ``monkeypatch.setattr`` of the
same, a name held in a variable first, a ``{"send": ...}`` key; when any
keyword is named ``send`` (``patch.multiple``); or when a class body defines
``send``, by ``def`` or assignment, since a subclass of the client that
overrides ``send`` sits outside the seam's patch exactly as a wrapper does.
It matched exactly the four known patchers when it was written, and again
after each widening #494's review asked for. **The trade**: a file that has ``"send"`` or a
``send=`` keyword for an unrelated reason, assigns to some other object's
``send``, or defines a ``send`` method of its own is asked to state
``capture_attempts=`` too. That costs one keyword and never a permission.
**The boundary is stated the same way**: ``send`` is read where the file spells
it whole, in these forms and no others — an attribute named ``send`` bound by
any statement (``=``, annotated, augmented, a ``for`` or ``with ... as``
target), on any receiver; a ``send=`` keyword; any binding of the name
``send`` in a class body (``def``, ``class``, assignment, ``for``,
``with ... as``, ``except ... as``, ``import``, a walrus, a ``match``
capture), in its ``if``, ``try`` and ``with`` blocks too, never in a nested
definition or a comprehension, whose names are their own; and a string that
is ``"send"`` or ends in ``".send"``, whatever precedes it, so the literal part
of ``f"{base}.send"`` is read. A name built at run time
(``"se" + "nd"``) is outside, by that rule. ``SEND_SHAPES`` pins the trades,
and pins the measured evasion as an example and not as the boundary.
"""
import ast
import asyncio
import os
import pkgutil
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git_ls_files(root: Path) -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "src/*.py", "scripts/*.py"],
        cwd=root, capture_output=True, check=True,
    )
    # NUL-separated, so a tracked path with a space in it is one path. Bytes,
    # decoded as the filesystem decodes them: a tracked name that is not UTF-8
    # (`caf\xe9.py`) round-trips to the file it names instead of raising.
    return [os.fsdecode(path) for path in listed.stdout.split(b"\0") if path]


def _enumerate(
    root: Path, lister: Callable[[Path], list[str]] = _git_ls_files,
) -> tuple[dict[str, ast.Module], list[str]]:
    """
    ``(trees of the entry points, errors)``, sorted by path. Never raises: it
    runs at import, where an exception is a collection error and not a failing
    test, so git's failure, a listing with nothing in it, and each file that
    cannot be read or parsed become an error string, and
    ``test_the_enumeration_read_every_tracked_file`` fails on them by name.
    Both ``except`` clauses take ``Exception``, because the claim is "never",
    and a tuple of the types somebody thought of is narrower than that: the
    tuple this replaced missed the ``UnicodeDecodeError`` a non-UTF-8 tracked
    name raised out of the lister (#494 review round 1, N1). A source file is
    parsed from its bytes, as the interpreter reads it, coding cookie included,
    and not decoded with the locale's encoding first.
    """
    try:
        # Sorted inside the guard: a lister is a parameter, and one that hands
        # back a mix of types raises in `sorted` (#494 review round 5, N12).
        listed = sorted(lister(root))
    except subprocess.CalledProcessError as error:
        # Bytes from the real lister; anything else through `str`, so no type a
        # lister hands back can raise here (#494 review round 2, N7).
        stderr = error.stderr or b""
        stderr = (stderr.decode(errors="replace") if isinstance(stderr, bytes) else str(stderr)).strip()
        return {}, [f"`git ls-files` exited {error.returncode}: {stderr}"]
    except Exception as error:
        return {}, [f"listing with `git ls-files` failed: {type(error).__name__}: {error}"]
    if not listed:
        # Empty is not success: every floor below would go red and blame the
        # files themselves (#494 review round 1, N4).
        return {}, ["`git ls-files` listed no tracked `.py` file under src/ or scripts/"]
    trees, errors = {}, []
    for path in listed:
        try:
            tree = ast.parse((root / path).read_bytes(), filename=path)
        except Exception as error:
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


_LOOP_LIBRARIES = {"anyio", "trio", "uvloop"}
_LOOP_NAMES = {"run_until_complete", "run_forever", "Runner"}
_IMPORTERS = {"import_module", "__import__"}


def _name_of(node: ast.AST) -> str | None:
    """The name a ``Name`` or ``Attribute`` spells, called or not."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _rooted_at_asyncio(node: ast.AST) -> bool:
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name) and node.id == "asyncio"


def _dotted(node: ast.AST) -> str | None:
    """``a.b.c`` for a chain of attributes on a name, else ``None``."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


# Derived from the installed asyncio, not listed: `asyncio.runners` held as an
# object reaches `run` by a name this test never sees, exactly as `asyncio` does.
_ASYNCIO_MODULES = {"asyncio"} | {
    f"asyncio.{module.name}" for module in pkgutil.iter_modules(asyncio.__path__)
}


def _name_advice(name: str) -> str:
    """The edit that removes a loop name or an importer, however it was spelled."""
    if name in _IMPORTERS:
        return "a module imported by a name this test cannot read; import it with an `import` statement"
    return (
        f"run the loop as `asyncio.run(...)`; if this `{name}` is a name of your own "
        "and not asyncio's, rename it"
    )


def _string_marker(value: str) -> str | None:
    """
    A string that names a loop name or an importer, bare or as the last part
    of a dotted name (``getattr(loop, "run_until_complete")``), or names
    asyncio's ``run`` by a dotted path; ``module:attr``, the form
    ``pkgutil.resolve_name`` takes, is a dotted path too. A bare ``"run"`` is not read: it is an
    argparse choice and a mode name far more often than a loop.
    """
    parts = re.split(r"[.:]", value)
    if not all(part.isidentifier() for part in parts):
        return None
    if parts[-1] in _LOOP_NAMES | _IMPORTERS:
        return f"the string {value!r} names `{parts[-1]}`: " + _name_advice(parts[-1])
    if parts[0] == "asyncio" and parts[-1] == "run":
        return (
            f"the string {value!r} names asyncio's `run` other than in the call "
            "`asyncio.run(...)`: call `asyncio.run(...)` itself"
        )
    return None


def _unreadable_loop_markers(tree: ast.Module) -> list[str]:
    """
    What in the file could run a loop by some spelling other than the literal
    ``asyncio.run(...)`` through ``import asyncio``, each with the edit that
    removes it. Imports, names, strings and references, never a call named
    ``run`` on some other receiver, which ``chunker.run(...)`` is. A name is a
    marker whether it is called, only referenced (``r = asyncio.run`` then
    ``r(main())`` runs the same loop; #494 review round 1, G2's sweep), or held
    in a string (``getattr(loop, "run_until_complete")``; round 2, G3).
    """
    attribute_values = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    markers = []
    for node in ast.walk(tree):
        name = _name_of(node)
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top == "asyncio" and alias.asname not in (None, "asyncio"):
                    fix = "import it as `asyncio`, no alias" if alias.name == "asyncio" else (
                        f"`import asyncio`, then spell each use `{alias.name}.<name>`"
                    )
                    markers.append((node.lineno, f"`import {alias.name} as {alias.asname}`: {fix}"))
                elif top in _LOOP_LIBRARIES:
                    markers.append((node.lineno, _library_marker(f"import {alias.name}", top)))
                elif alias.name == "sys" and alias.asname not in (None, "sys"):
                    markers.append((node.lineno, (
                        f"`import sys as {alias.asname}`: import it as `sys`, no alias, "
                        "so a `sys.modules` in the file is spelled whole"
                    )))
        elif isinstance(node, ast.ImportFrom):
            source = "." * node.level + (node.module or "")
            top = source.split(".")[0]
            if top == "asyncio":
                markers.append((node.lineno, (
                    f"`from {source} import ...`: spell each name `asyncio.<name>` instead"
                )))
            elif top in _LOOP_LIBRARIES:
                markers.append((node.lineno, _library_marker(f"from {source} import ...", top)))
            # An imported name is spelled whole in the file, aliased or not, so
            # `from importlib import import_module as load` is read; a relative
            # import is read too, since the name is the same name.
            for alias in node.names:
                if alias.name in _LOOP_NAMES | _IMPORTERS:
                    markers.append((node.lineno, f"`from {source} import {alias.name}`: "
                                    + _name_advice(alias.name)))
                elif source == "sys" and alias.name == "modules":
                    markers.append((node.lineno, (
                        "`from sys import modules`: a module reached by a name this test "
                        "cannot read; import it with an `import` statement"
                    )))
        elif name in _LOOP_NAMES | _IMPORTERS:
            markers.append((node.lineno, f"`{name}`: " + _name_advice(name)))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and _string_marker(node.value):
            markers.append((node.lineno, _string_marker(node.value)))
        elif _dotted(node) == "sys.modules":
            markers.append((node.lineno, (
                "`sys.modules`: a module reached by a name this test cannot read; "
                "import it with an `import` statement"
            )))
        elif isinstance(node, ast.Attribute) and name.startswith("__") and _rooted_at_asyncio(node):
            markers.append((node.lineno, (
                f"`{ast.unparse(node)}`: asyncio's namespace reached by a name this test "
                "cannot read; spell the use `asyncio.<name>`"
            )))
        elif _dotted(node) in _ASYNCIO_MODULES and id(node) not in attribute_values:
            module = _dotted(node)
            markers.append((node.lineno, (
                f"`{module}` used as an object, not as `{module}.<name>`: spell the use "
                f"`{module}.<name>`, or patch it by its string, `mock.patch(\"{module}.<name>\")`"
            )))
        elif name == "run" and isinstance(node, ast.Attribute) and _rooted_at_asyncio(node) and not (
            isinstance(node.value, ast.Name) and id(node) in called
        ):
            markers.append((node.lineno, (
                f"`{ast.unparse(node)}` other than as the call `asyncio.run(...)`: call "
                "`asyncio.run(...)` itself"
            )))
    return [f"line {line}: {what}" for line, what in sorted(set(markers))]


def _library_marker(statement: str, library: str) -> str:
    return (
        f"`{statement}`: if {library} runs the loop, run it with `asyncio.run(...)` "
        f"instead; if it does not, use {library} from a module this file imports, "
        "because this test reads only the entry point's own file"
    )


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


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_DEFINITIONS = (*_FUNCTIONS, ast.Lambda, ast.ClassDef)


def _runs_with(node: ast.AST) -> list[ast.AST]:
    """
    The children of ``node`` that run when it does. A definition runs its
    definition-time parts — a function its decorators, defaults and
    annotations, a lambda its defaults, a class its decorators, bases,
    keywords and body — and not a function's or a lambda's own body, which
    runs only if something calls it. Annotations are read as running, as they
    do on 3.13; under ``from __future__ import annotations`` they do not, and a
    call written in one is read anyway. Every other node runs all its children.
    """
    if isinstance(node, _FUNCTIONS):
        return [*node.decorator_list, node.args, *([node.returns] if node.returns else [])]
    if isinstance(node, ast.Lambda):
        return [node.args]
    if isinstance(node, ast.ClassDef):
        return [*node.decorator_list, *node.bases, *node.keywords, *node.body]
    return list(ast.iter_child_nodes(node))


def _executed(nodes: list[ast.AST]):
    """
    The nodes that run when ``nodes`` do, by ``_runs_with``. A definition is
    read the same wherever it stands — a statement of a body, or under an
    ``if``, a ``try`` or a ``with`` — and its body is reached only through a
    call (#462 review round 1, B: a ``def`` that was a direct statement of a
    reached function had its body walked, and one under an ``if`` did not).
    So a caller that reaches a function hands in its body, not the function.
    """
    stack = list(nodes)
    while stack:
        node = stack.pop()
        yield node
        stack.extend(_runs_with(node))


def _bound_functions(scope: ast.AST) -> dict[str, list[ast.AST]]:
    """
    The functions a ``def`` binds by name in ``scope``'s own namespace —
    wherever the statement stands in it, under an ``if``, a ``try`` or a
    ``with`` included — and not those of a class body or of a nested function,
    which bind in their own. A name bound twice, in two branches, maps to both,
    since either may be the one bound when it is called.
    """
    found: dict[str, list[ast.AST]] = {}
    stack = list(scope.body) if isinstance(scope, _FUNCTIONS) else [scope]
    while stack:
        node = stack.pop()
        if isinstance(node, _FUNCTIONS):
            found.setdefault(node.name, []).append(node)
        if not isinstance(node, _DEFINITIONS):
            stack.extend(ast.iter_child_nodes(node))
    return found


_Scope = dict[str, list[ast.AST]]


def _scopes(tree: ast.Module) -> tuple[_Scope, dict[ast.AST, _Scope]]:
    """
    The functions visible by a bare name at module level, and in the body of
    each function reachability follows: its own, then those of the functions
    around it, then the module's. A method is in no scope, so it is never
    reached (#503).
    """
    module = _bound_functions(tree)
    inside: dict[ast.AST, _Scope] = {}
    pending = [(function, module) for functions in module.values() for function in functions]
    while pending:
        function, around = pending.pop()
        own = _bound_functions(function)
        here = {**around, **own}
        inside[function] = here
        pending.extend((inner, here) for inners in own.values() for inner in inners)
    return module, inside


def _calls_into(nodes: list[ast.AST], scope: _Scope) -> set[str]:
    """The file's own functions, visible in ``scope``, called wherever ``nodes`` run."""
    return {
        node.func.id
        for node in _executed(nodes)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in scope
    }


def _reach(
    start: list[ast.AST], scope: _Scope, inside: dict[ast.AST, _Scope]
) -> list[tuple[ast.AST | None, list[ast.AST], _Scope]]:
    """
    ``start``, which runs in ``scope``, and every function of the file's own it
    reaches, transitively, as ``(function, what runs, its scope)``: the function
    is ``None`` for ``start``, and a function runs its body, in its own scope.
    """
    reached: list[tuple[ast.AST | None, list[ast.AST], _Scope]] = [(None, start, scope)]
    seen: set[ast.AST] = set()
    index = 0
    while index < len(reached):
        _, nodes, visible = reached[index]
        index += 1
        for name in sorted(_calls_into(nodes, visible)):
            for function in visible[name]:
                if function not in seen:
                    seen.add(function)
                    reached.append((function, function.body, inside[function]))
    return reached


def _seam_statements(tree: ast.Module) -> list[tuple[ast.With | ast.AsyncWith, ast.withitem, _Scope]]:
    """
    ``(statement, item, scope)`` for every ``with`` item naming a seam that is
    reached from the ``__main__`` block and whose body calls into the file,
    with the scope that body runs in.
    """
    module, inside = _scopes(tree)
    found = []
    for _, nodes, visible in _reach([_main_block(tree)], module, inside):
        for node in _executed(nodes):
            if not isinstance(node, (ast.With, ast.AsyncWith)):
                continue
            if not _calls_into(node.body, visible):
                continue
            for item in node.items:
                if _called_name(item.context_expr) in SEAMS:
                    found.append((node, item, visible))
    return found


def _seams_entered(tree: ast.Module) -> list[tuple[str, str, ast.AST]]:
    """
    ``(statement, called, call)`` for every ``with`` item naming a seam that is
    reached from the ``__main__`` block and whose body calls into the file.
    """
    return [
        (
            "async with" if isinstance(node, ast.AsyncWith) else "with",
            _called_name(item.context_expr),
            item.context_expr,
        )
        for node, item, _ in _seam_statements(tree)
    ]


# The methods of an argument parser that leave by raising `SystemExit`: the
# four parsing methods on `--help` or an argument they refuse, and `error` and
# `exit` themselves.
_PARSE_METHODS = {"parse_args", "parse_known_args", "parse_intermixed_args", "parse_known_intermixed_args"}
_PARSER_EXITS = {"error", "exit"}
_PARSER_MAKERS = {"ArgumentParser", "add_parser"}


def _parser_makers(tree: ast.Module) -> set[str]:
    """
    ``ArgumentParser`` and ``add_parser``, and every class the file defines on
    one of them, by the last name of a base, transitively.
    """
    makers = set(_PARSER_MAKERS)
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    while True:
        more = {
            node.name for node in classes
            if any(_name_of(base) in makers for base in node.bases)
        } - makers
        if not more:
            return makers
        makers |= more


def _own_returns(function: ast.AST) -> list[ast.Return]:
    """The ``return`` statements of ``function`` itself, not of one nested in it."""
    found = []
    stack = list(function.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Return) and node.value is not None:
            found.append(node)
        if not isinstance(node, _DEFINITIONS):
            stack.extend(ast.iter_child_nodes(node))
    return found


def _handed(arguments: ast.arguments, call: ast.Call) -> list[tuple[str, ast.AST]]:
    """
    ``(parameter, value)`` for each parameter ``call`` hands a value by
    position or by keyword. A position after a ``*`` splat, and a ``**``
    splat, hand nothing that can be read.
    """
    positional = [*arguments.posonlyargs, *arguments.args]
    handed = []
    for parameter, value in zip(positional, call.args):
        if isinstance(value, ast.Starred):
            break
        handed.append((parameter.arg, value))
    by_keyword = {parameter.arg for parameter in [*arguments.args, *arguments.kwonlyargs]}
    handed += [
        (keyword.arg, keyword.value) for keyword in call.keywords if keyword.arg in by_keyword
    ]
    return handed


def _defaulted(arguments: ast.arguments) -> list[tuple[str, ast.AST]]:
    """``(parameter, default)`` for each parameter with a default."""
    positional = [*arguments.posonlyargs, *arguments.args]
    pairs = list(zip(positional[len(positional) - len(arguments.defaults):], arguments.defaults))
    pairs += [
        (parameter, default)
        for parameter, default in zip(arguments.kwonlyargs, arguments.kw_defaults)
        if default is not None
    ]
    return [(parameter.arg, default) for parameter, default in pairs]


def _parser_reader(tree: ast.Module) -> Callable[[ast.AST], bool]:
    """
    Whether an expression is read as an argument parser: a call of a maker
    (``_parser_makers``); a name the file binds to a parser anywhere; a call of
    a function of the file's own that returns one; or a walrus of one.

    A name is bound to a parser by ``=``, an annotated assignment or a walrus,
    a tuple's element by position included, one level deep; as a parameter, by
    a call of a function of the file's own that hands it one, by position or by
    keyword, or by its default; and a function returns one when a ``return`` of
    its own hands back a parser, whole or as a tuple's element, one level deep
    (#462 review round 1, A: a parser handed to a validator under another name,
    ``parser``, was not read). Read to a fixed point, since each route can
    feed another.

    Names and returns are file-wide, not per scope: a name that is a parser
    anywhere is read as one everywhere, and a function is matched to a call by
    its name, whichever of the file's functions of that name it is.
    """
    makers = _parser_makers(tree)
    functions: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, _FUNCTIONS):
            functions.setdefault(node.name, []).append(node)
    names: set[str] = set()
    returns: dict[str, set[int | None]] = {}

    def is_parser(expression: ast.AST) -> bool:
        if isinstance(expression, ast.Name):
            return expression.id in names
        if isinstance(expression, ast.NamedExpr):
            return is_parser(expression.value)
        if isinstance(expression, ast.Call):
            if _called_name(expression) in makers:
                return True
            return isinstance(expression.func, ast.Name) and None in returns.get(expression.func.id, ())
        return False

    def element_is_parser(expression: ast.AST, position: int) -> bool:
        if isinstance(expression, (ast.Tuple, ast.List)):
            elements = expression.elts
            if any(isinstance(element, ast.Starred) for element in elements):
                return False
            return position < len(elements) and is_parser(elements[position])
        if isinstance(expression, ast.Call) and isinstance(expression.func, ast.Name):
            return position in returns.get(expression.func.id, ())
        return False

    def bind(target: ast.AST, value: ast.AST) -> None:
        if isinstance(target, ast.Name):
            if is_parser(value):
                names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            if any(isinstance(element, ast.Starred) for element in target.elts):
                return
            names.update(
                element.id
                for position, element in enumerate(target.elts)
                if isinstance(element, ast.Name) and element_is_parser(value, position)
            )

    def handed_back(value: ast.AST) -> set[int | None]:
        if is_parser(value):
            return {None}
        if isinstance(value, (ast.Tuple, ast.List)):
            return {position for position in range(len(value.elts)) if element_is_parser(value, position)}
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            return set(returns.get(value.func.id, ()))
        return set()

    while True:
        before = (len(names), sum(len(positions) for positions in returns.values()))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    bind(target, node.value)
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                bind(node.target, node.value)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                for function in functions.get(node.func.id, ()):
                    names.update(
                        parameter for parameter, value in _handed(function.args, node) if is_parser(value)
                    )
            elif isinstance(node, _FUNCTIONS):
                names.update(parameter for parameter, default in _defaulted(node.args) if is_parser(default))
                for statement in _own_returns(node):
                    returns.setdefault(node.name, set()).update(handed_back(statement.value))
        if (len(names), sum(len(positions) for positions in returns.values())) == before:
            return is_parser


def _exits_inside_the_seam(tree: ast.Module) -> list[str]:
    """
    Every argument-parser call that can raise ``SystemExit`` and is reached
    from inside a seam's body, by line: a call of a parsing method by its name
    on any receiver, or bare (a helper of the file's own named ``parse_args``
    included), and a call of ``error`` or ``exit`` on a receiver
    ``_parser_reader`` reads as a parser. Reached as ``_seam_statements``
    reaches the seam itself: the body, and the file's own functions it calls,
    transitively, a nested one included where its name is in scope; and any
    ``with`` item listed after the seam's, which runs after the seam is entered.
    """
    _, inside = _scopes(tree)
    is_parser = _parser_reader(tree)
    found = []
    for statement, item, visible in _seam_statements(tree):
        # A `with` item after the seam's is evaluated after the seam is entered.
        later = [each.context_expr for each in statement.items[statement.items.index(item) + 1:]]
        for function, nodes, _ in _reach([*later, *statement.body], visible, inside):
            for node in _executed(nodes):
                if not isinstance(node, ast.Call):
                    continue
                name = _called_name(node)
                if name in _PARSE_METHODS or (
                    name in _PARSER_EXITS
                    and isinstance(node.func, ast.Attribute)
                    and is_parser(node.func.value)
                ):
                    where = f"in `{function.name}`" if function is not None else "in the seam's body"
                    found.append((node.lineno, f"`{ast.unparse(node.func)}(...)` {where}"))
    return [f"line {line}: {what}" for line, what in sorted(set(found))]


def _names_send(value: object) -> bool:
    return isinstance(value, str) and (value == "send" or value.endswith(".send"))


def _binds_send(node: ast.AST) -> bool:
    """Whether ``node`` binds the name ``send``, by any statement that binds a name."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name == "send"
    if isinstance(node, ast.Name):
        return node.id == "send" and isinstance(node.ctx, ast.Store)
    if isinstance(node, ast.alias):
        return (node.asname or node.name.split(".")[0]) == "send"
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
        return node.name == "send"
    if isinstance(node, ast.MatchMapping):
        return node.rest == "send"
    return False


# A comprehension's names are its own, as a nested definition's are.
_OWN_SCOPES = (*_DEFINITIONS, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _defines_send(body: list[ast.stmt]) -> bool:
    """
    Whether a class body binds ``send``, by any binding: ``def``, ``class``,
    assignment, ``for``, ``with ... as``, ``except ... as``, ``import``, a
    walrus, a ``match`` capture (#494 review round 4, G5). Anywhere in the
    body, under an ``if``, ``try`` or ``with`` too, since those run when the
    class body does (#495's second shape); never inside a nested definition or
    a comprehension, whose names are not the class's.
    """
    stack = list(body)
    while stack:
        node = stack.pop()
        if _binds_send(node):
            return True
        if not isinstance(node, _OWN_SCOPES):
            stack.extend(ast.iter_child_nodes(node))
    return False


def _send_writes(tree: ast.Module) -> list[str]:
    """
    Every place the file may write a ``send`` attribute, by line, for the
    failure to name: any binding of an
    attribute named ``send``, on any receiver however spelled; a string
    anywhere that is ``"send"`` or ends in ``".send"`` (``setattr``,
    ``patch.object``, the dotted ``mock.patch("httpx.AsyncClient.send")``, a
    ``{"send": ...}`` key); a keyword named ``send`` (``patch.multiple``); or a
    class that defines its own ``send``, which a subclass of the client uses to
    sit outside the seam's patch exactly as a wrapper does.
    """
    writes = []
    for node in ast.walk(tree):
        # Any statement that binds an attribute named `send` stores to it: `=`,
        # annotated, augmented, a `for` or `with ... as` target, any receiver.
        if isinstance(node, ast.Attribute) and node.attr == "send" and isinstance(node.ctx, ast.Store):
            writes.append((node.lineno, f"an assignment to `{ast.unparse(node)}`"))
        if isinstance(node, ast.Constant) and _names_send(node.value):
            writes.append((node.lineno, f"the string {node.value!r}"))
        if isinstance(node, ast.keyword) and node.arg == "send":
            writes.append((node.lineno, "the keyword `send=`"))
        if isinstance(node, ast.ClassDef) and _defines_send(node.body):
            writes.append((node.lineno, f"class `{node.name}` defines `send`"))
    return [f"line {line}: {what}" for line, what in sorted(set(writes))]


def _patches_send(tree: ast.Module) -> bool:
    return bool(_send_writes(tree))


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


def _send_patchers(trees: dict[str, ast.Module]) -> tuple[list[str], list[str]]:
    """
    ``(the files that may write send, errors)``. Runs at import, like the
    enumeration, so it never raises either: ``_send_writes`` builds its texts
    with ``ast.unparse``, which recurses, and a target the parser accepts can
    be deep enough to exceed the recursion limit (#494 review round 4, N11).
    """
    patchers, errors = [], []
    for path, tree in trees.items():
        try:
            if _patches_send(tree):
                patchers.append(path)
        except Exception as error:
            errors.append(f"{path}: {type(error).__name__} while reading its writes to `send`: {error}")
    return patchers, errors


def _read_the_tree(
    root: Path, lister: Callable[[Path], list[str]] = _git_ls_files,
) -> tuple[dict[str, ast.Module], list[str], list[str]]:
    """
    ``(trees, send patchers, errors)``: everything this module computes over
    the trees at import, in one place, so that "never raises at import" is a property of one
    function and a test can drive it.
    """
    trees, errors = _enumerate(root, lister)
    patchers, send_errors = _send_patchers(trees)
    return trees, patchers, errors + send_errors


TREES, SEND_PATCHERS, ENUMERATION_ERRORS = _read_the_tree(REPO_ROOT)
ENTRY_POINTS = list(TREES)


def _unless_the_enumeration_failed() -> str:
    """A floor's failure message, naming the enumeration's error if it had one."""
    if not ENUMERATION_ERRORS:
        return (
            "The enumeration reported no error, so the files themselves changed: "
            "compare this floor with `git ls-files`."
        )
    return "The enumeration had errors, which may explain this:\n" + "\n".join(ENUMERATION_ERRORS)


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
            128, ["git", "ls-files"], stderr=b"fatal: not a git repository: '/nonexistent'\n",
        )

    trees, errors = _enumerate(tmp_path, failing_git)

    assert trees == {}
    assert errors == [
        "`git ls-files` exited 128: fatal: not a git repository: '/nonexistent'",
    ]


@pytest.mark.parametrize(("stderr", "expected"), [
    ("boom\n", "`git ls-files` exited 1: boom"),
    (None, "`git ls-files` exited 1: "),
    (42, "`git ls-files` exited 1: 42"),
])
def test_a_failing_git_with_text_or_no_stderr_is_reported(tmp_path, stderr, expected):
    """
    N7 of #494's review: a ``str`` stderr raised ``AttributeError`` out of the
    ``except`` that reported it. The real lister gives bytes; a lister is a
    parameter, and the claim is "never".
    """
    def failing_git(root):
        raise subprocess.CalledProcessError(1, ["git", "ls-files"], stderr=stderr)

    trees, errors = _enumerate(tmp_path, failing_git)

    assert trees == {}
    assert errors == [expected]


def test_a_missing_git_is_reported(tmp_path):
    def no_git(root):
        raise FileNotFoundError(2, "No such file or directory", "git")

    trees, errors = _enumerate(tmp_path, no_git)

    assert trees == {}
    assert errors == [
        "listing with `git ls-files` failed: FileNotFoundError: [Errno 2] No such file or directory: 'git'",
    ]


def test_a_lister_that_raises_anything_is_reported(tmp_path):
    """
    N1 of #494's review: a non-UTF-8 tracked name raised ``UnicodeDecodeError``
    out of the lister, which the ``except`` did not name, and collection
    stopped. The clause is ``Exception`` now; this drives it with that error.
    """
    def undecodable(root):
        raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")

    trees, errors = _enumerate(tmp_path, undecodable)

    assert trees == {}
    assert errors == [
        "listing with `git ls-files` failed: UnicodeDecodeError: 'utf-8' codec can't decode "
        "byte 0xe9 in position 0: invalid continuation byte",
    ]


def test_a_file_whose_send_writes_cannot_be_read_is_reported(tmp_path):
    """
    N11 of #494's review: a ``….send = 1`` target 1,000 attributes deep parses,
    and then ``ast.unparse`` raises ``RecursionError``. At import that was a
    collection error, which ``79aaf8a`` did not have; it is an error string now.
    """
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "deep.py").write_text(
        "x" + ".a" * 1_000 + ".send = 1\nif __name__ == '__main__':\n    main()\n",
    )

    trees, patchers, errors = _read_the_tree(tmp_path, lambda root: ["scripts/deep.py"])

    assert list(trees) == ["scripts/deep.py"]
    assert patchers == []
    assert errors == [
        "scripts/deep.py: RecursionError while reading its writes to `send`: "
        "maximum recursion depth exceeded",
    ]


def test_a_lister_whose_paths_cannot_be_sorted_is_reported(tmp_path):
    """
    N12 of #494's review: ``sorted`` stood between the two guards, so a lister
    that handed back a mix of ``bytes`` and ``str`` raised out of the
    enumeration. The real lister gives ``str``; the claim is "never".
    """
    trees, errors = _enumerate(tmp_path, lambda root: [b"scripts/a.py", "scripts/b.py"])

    assert trees == {}
    assert errors == [
        "listing with `git ls-files` failed: TypeError: '<' not supported between "
        "instances of 'str' and 'bytes'",
    ]


def test_a_lister_that_lists_nothing_is_reported(tmp_path):
    trees, errors = _enumerate(tmp_path, lambda root: [])

    assert trees == {}
    assert errors == ["`git ls-files` listed no tracked `.py` file under src/ or scripts/"]


def test_a_tracked_name_that_is_not_utf8_is_read(tmp_path, monkeypatch):
    """
    The real lister, on a git repository of one file named ``caf\\xe9.py`` —
    the Latin-1 byte that interrupted collection at ``5b4789b``. It must be
    read, not reported: the name is decoded as the filesystem decodes it.
    ``GIT_*`` is cleared so a hook's ``GIT_INDEX_FILE``, or the git-less
    run's ``GIT_DIR``, does not point this at another repository.
    """
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    (tmp_path / "scripts").mkdir()
    (tmp_path / os.fsdecode(b"scripts/caf\xe9.py")).write_text(
        "if __name__ == '__main__':\n    main()\n",
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    trees, errors = _enumerate(tmp_path)

    assert errors == []
    assert list(trees) == ["scripts/caf\udce9.py"]


def test_a_file_whose_bytes_are_not_utf8_is_reported(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "latin.py").write_bytes(
        b"if __name__ == '__main__':\n    x = '\xe9'\n",
    )

    trees, errors = _enumerate(tmp_path, lambda root: ["scripts/latin.py"])

    assert trees == {}
    assert errors == [
        "scripts/latin.py: SyntaxError: (unicode error) 'utf-8' codec can't decode "
        "byte 0xe9 in position 0: unexpected end of data (latin.py, line 2)",
    ]


def test_a_file_too_deep_to_parse_is_reported(tmp_path):
    """
    ``RecursionError`` is neither of the types the ``except`` once named, and a
    tracked file can raise it: a chain of 200,000 ``+1`` did, measured on
    Python 3.13.15, the version ``.python-version`` pins. This is the row that drives the per-file ``Exception``.
    """
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "deep.py").write_text("x = 1" + "+1" * 200_000 + "\n")

    trees, errors = _enumerate(tmp_path, lambda root: ["scripts/deep.py"])

    assert trees == {}
    assert errors == [
        "scripts/deep.py: RecursionError: maximum recursion depth exceeded during ast construction",
    ]


def test_a_file_with_a_coding_cookie_is_read_as_python_reads_it(tmp_path):
    """Parsed from bytes, so the cookie decides, not the locale."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "latin.py").write_bytes(
        b"# -*- coding: latin-1 -*-\nif __name__ == '__main__':\n    x = '\xe9'\n",
    )

    trees, errors = _enumerate(tmp_path, lambda root: ["scripts/latin.py"])

    assert errors == []
    assert list(trees) == ["scripts/latin.py"]


def test_a_floor_names_the_errors_that_may_explain_it(monkeypatch):
    """N3 of #494's review: an error is a possible cause, not a certain one."""
    monkeypatch.setattr(sys.modules[__name__], "ENUMERATION_ERRORS", ["scripts/x.py: SyntaxError: e"])

    assert _unless_the_enumeration_failed() == (
        "The enumeration had errors, which may explain this:\nscripts/x.py: SyntaxError: e"
    )


def test_a_floor_with_no_errors_blames_the_files(monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "ENUMERATION_ERRORS", [])

    assert _unless_the_enumeration_failed() == (
        "The enumeration reported no error, so the files themselves changed: "
        "compare this floor with `git ls-files`."
    )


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
        "cannot say which seam the file needs. Each line says what to change; "
        "see this test's docstring.\n" + "\n".join(markers)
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
    # A function defined in the block is a module-level function, wherever its
    # `def` stands; refused until #462 review round 1, as a stated trade.
    "a seam in a function defined in the block, called": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    def _go():\n        with call_log_run_sync():\n            main()\n"
        "    _go()\n",
        True,
    ),
    "a seam in a function defined under a module-level if, called": (
        "def main():\n    pass\n"
        "if True:\n    def _go():\n        with call_log_run_sync():\n            main()\n"
        "if __name__ == '__main__':\n    _go()\n",
        True,
    ),
    "a seam in a function nested in main, called": (
        "def work():\n    pass\n"
        "def main():\n    def _go():\n        with call_log_run_sync():\n            work()\n"
        "    _go()\n"
        "if __name__ == '__main__':\n    main()\n",
        True,
    ),
    # A nested definition is reached only through a call, wherever it stands:
    # both of these counted as entered before #462 review round 1, because a
    # `def` that was a direct statement of a walked body had its body walked.
    "a seam in a function nested in main, never called": (
        "def work():\n    pass\n"
        "def main():\n    def _go():\n        with call_log_run_sync():\n            work()\n"
        "    return 0\n"
        "if __name__ == '__main__':\n    main()\n",
        False,
    ),
    "a seam whose body only defines a function that calls into the file": (
        "def main():\n    pass\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        def _later():\n            main()\n",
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
    "uvloop.run": (
        "import uvloop\nuvloop.run(f())\n",
        "unrecognised",
    ),
    # G2 of #494's review and its sweep: a loop reached through a name rooted
    # at `asyncio` that is not the call `asyncio.run(...)` itself.
    "asyncio.runners.run, through the submodule": (
        "import asyncio\nasyncio.runners.run(f())\n",
        "unrecognised",
    ),
    "import asyncio.runners, then asyncio.runners.run": (
        "import asyncio.runners\nasyncio.runners.run(f())\n",
        "unrecognised",
    ),
    "asyncio.run referenced, called by another name": (
        "import asyncio\nr = asyncio.run\nr(f())\n",
        "unrecognised",
    ),
    "asyncio.run handed to another call": (
        "import asyncio, functools\nfunctools.partial(asyncio.run, f())()\n",
        "unrecognised",
    ),
    "getattr on the asyncio module": (
        "import asyncio\ngetattr(asyncio, 'run')(f())\n",
        "unrecognised",
    ),
    "asyncio.Runner referenced, called by another name": (
        "import asyncio\nR = asyncio.Runner\nwith R() as r:\n    r.run(f())\n",
        "unrecognised",
    ),
    "run_until_complete referenced, called by another name": (
        "import asyncio\nruc = asyncio.new_event_loop().run_until_complete\nruc(f())\n",
        "unrecognised",
    ),
    "importlib.import_module": (
        "import importlib\nimportlib.import_module('asyncio').run(f())\n",
        "unrecognised",
    ),
    "__import__": (
        "__import__('asyncio').run(f())\n",
        "unrecognised",
    ),
    # The guard on the rules above: asyncio's other names, used as names, are
    # read, so an `except asyncio.TimeoutError` beside the literal is a loop.
    "asyncio's other names beside asyncio.run": (
        "import asyncio\nasync def f():\n    try:\n        await asyncio.sleep(1)\n"
        "    except asyncio.TimeoutError:\n        pass\nasyncio.run(f())\n",
        "loop",
    ),
    # The trade: any `from asyncio import` is unreadable, even beside a literal
    # `asyncio.run`, because the rule is on the import and not on what the
    # imported name is used for. The fix is one edit: `asyncio.Semaphore`.
    "TRADE: from asyncio import anything, beside asyncio.run": (
        "import asyncio\nfrom asyncio import Semaphore\nasync def f():\n    pass\n"
        "asyncio.run(f())\n",
        "unrecognised",
    ),
    # The trade: `Runner` is read as asyncio's whoever defined it, so a class of
    # the caller's own named so is refused. The fix is a rename.
    "TRADE: a class of the caller's own named Runner": (
        "from src.eval.batch import Runner\nRunner().go()\n",
        "unrecognised",
    ),
    # The trade: a loop library imported for something else is refused, since
    # the import cannot say what it is for. The fix is to use it from a module
    # the entry point imports.
    "TRADE: anyio imported for something other than a loop": (
        "import anyio\npath = anyio.Path('x')\n",
        "unrecognised",
    ),
    # The trade: `asyncio` as an object, not `asyncio.<name>`, is refused
    # whatever it is handed to, `patch.object` included. The fix is
    # `mock.patch("asyncio.sleep")`.
    "TRADE: asyncio patched by object": (
        "import asyncio\nfrom unittest import mock\nasync def f():\n    pass\n"
        "with mock.patch.object(asyncio, 'sleep'):\n    asyncio.run(f())\n",
        "unrecognised",
    ),
    # The trade: `import_module` is read whatever it imports. The fix is an
    # `import` statement (N5 of #494's review).
    "TRADE: import_module of an unrelated module": (
        "import importlib\njson = importlib.import_module('json')\n",
        "unrecognised",
    ),
    # The trade: the loop names are read on any receiver, so an object of the
    # caller's own with a `run_forever` is refused. The fix is a rename (N5).
    "TRADE: an unrelated object's run_forever": (
        "class Server:\n    def run_forever(self):\n        pass\nServer().run_forever()\n",
        "unrecognised",
    ),
    # The trade: a dotted string whose last part is a loop name is read,
    # whatever the string is for. The fix is to say it some other way.
    "TRADE: a string naming Runner for another reason": (
        "import logging\nlogging.getLogger('batch.Runner').info('start')\n",
        "unrecognised",
    ),
    # The trade: any dunder reached on asyncio is refused, the harmless ones
    # included. The fix is to read it some other way, or not at all.
    "TRADE: a harmless dunder on asyncio": (
        "import asyncio\nname = asyncio.__name__\n",
        "unrecognised",
    ),
    # The trade: an asyncio submodule held as an object is refused whatever it
    # is held for. The fix is `asyncio.events.<name>` at each use.
    "TRADE: an asyncio submodule bound for another reason": (
        "import asyncio\nevents = asyncio.events\nloop_policy = events.get_event_loop_policy()\n",
        "unrecognised",
    ),
    # The trade: `sys.modules` is refused whatever it is read for. The fix is
    # to do the check from a module the entry point imports.
    "TRADE: sys.modules read for another reason": (
        "import sys\nloaded = 'torch' in sys.modules\n",
        "unrecognised",
    ),
    # G3 of #494's review and its sweep: a loop name, an importer or
    # asyncio's `run` named by a string, and asyncio's namespace or one of its
    # submodules reached as an object.
    "getattr with a loop name as a string": (
        "import asyncio\ngetattr(asyncio.new_event_loop(), 'run_until_complete')(f())\n",
        "unrecognised",
    ),
    "operator.attrgetter with a loop name": (
        "import asyncio, operator\noperator.attrgetter('run_forever')(asyncio.new_event_loop())()\n",
        "unrecognised",
    ),
    "pydoc.locate with asyncio's run by its dotted path": (
        "import pydoc\npydoc.locate('asyncio.runners.run')(f())\n",
        "unrecognised",
    ),
    "asyncio.__dict__ by a string key": (
        "import asyncio\nasyncio.__dict__['run'](f())\n",
        "unrecognised",
    ),
    "asyncio reached through sys.modules": (
        "import sys\nsys.modules['asyncio'].run(f())\n",
        "unrecognised",
    ),
    "getattr on an asyncio submodule": (
        "import asyncio\ngetattr(asyncio.runners, 'run')(f())\n",
        "unrecognised",
    ),
    "an asyncio submodule bound to another name": (
        "import asyncio\nrunners = asyncio.runners\nrunners.run(f())\n",
        "unrecognised",
    ),
    # The guard on the string rule: a bare "run" is not read, because an
    # argparse choice or a mode name is far more often "run" than a loop is.
    "the bare string run, as an argparse choice": (
        "import argparse\nargparse.ArgumentParser().add_argument('mode', choices=['run', 'dry'])\n",
        "sync",
    ),
    # The guard on the string rule's shape: prose that ends in a loop name is
    # not a dotted name, so it is not read.
    "prose that ends in a loop name": (
        "import logging\nlogging.getLogger(__name__).info('then loop.run_forever')\n",
        "sync",
    ),
    # The guard on the submodule rule: a submodule's names, used as names.
    "a name inside an asyncio submodule": (
        "import asyncio\nasync def f():\n    try:\n        pass\n"
        "    except asyncio.exceptions.TimeoutError:\n        pass\nasyncio.run(f())\n",
        "loop",
    ),
    # G4 of #494's review: the four evasions it measured. The first three spell
    # the name whole, in an import or a `module:attr` string, so they are read
    # by the boundary rule; `exec` is pinned below as outside it.
    "an importer from-imported under an alias": (
        "from importlib import import_module as load\nload('asyncio').run(f())\n",
        "unrecognised",
    ),
    "sys.modules from-imported": (
        "from sys import modules\nmodules['asyncio'].run(f())\n",
        "unrecognised",
    ),
    "a module:attr string naming asyncio's run": (
        "import pkgutil\npkgutil.resolve_name('asyncio:run')(f())\n",
        "unrecognised",
    ),
    # The sweep of G4's widening: the same name reached by the same routes.
    "sys imported under an alias": (
        "import sys as s\ns.modules['asyncio'].run(f())\n",
        "unrecognised",
    ),
    # N10 of #494's review: a relative import of a local module named asyncio
    # is not asyncio, so it is not read as `from asyncio`.
    "a local module named asyncio, imported relatively": (
        "from .asyncio import Semaphore\nSemaphore()\n",
        "sync",
    ),
    # Not from asyncio, which the `from asyncio` rule reads on its own: this
    # row is the only one that reaches the aliased-name rule by itself.
    "a loop name from-imported under an alias": (
        "from loops.compat import Runner as R\nwith R() as r:\n    r.run(f())\n",
        "unrecognised",
    ),
    "a loop name from a relative import": (
        "from .loops import run_forever as forever\nforever()\n",
        "unrecognised",
    ),
    # Examples of the boundary, not the boundary itself: each is a loop read
    # as sync, by the rule the docstring states — a name not spelled whole in
    # the file, code held in a string, or a library not named. The next
    # evasion found is covered by that rule whether or not it gets a row.
    # The deliberate non-read: a string naming asyncio is not read, because
    # this is how a probe quiets asyncio's logging (round 4, G5).
    "a logger named asyncio beside asyncio.run": (
        "import asyncio, logging\nlogging.getLogger('asyncio').setLevel(logging.WARNING)\n"
        "async def f():\n    pass\nasyncio.run(f())\n",
        "loop",
    ),
    "UNREADABLE: asyncio reached through a string naming it": (
        "import pkgutil\npkgutil.resolve_name('asyncio').run(f())\n",
        "sync",
    ),
    "UNREADABLE: sys.modules reached through getattr on sys": (
        "import sys\ngetattr(sys, 'modules')['asyncio'].run(f())\n",
        "sync",
    ),
    "UNREADABLE: a loop library not named here": (
        "import curio\ncurio.run(f)\n",
        "sync",
    ),
    "UNREADABLE: a loop name built at run time": (
        "import asyncio\ngetattr(asyncio.new_event_loop(), 'run_' + 'forever')()\n",
        "sync",
    ),
    "UNREADABLE: code held in a string": (
        "import asyncio\nexec('asyncio.get_event_loop().run_until_complete(main())')\n",
        "sync",
    ),
    "UNREADABLE: sys.modules reached through another object": (
        "import sys\nvars(sys)['modules']['asyncio'].run(f())\n",
        "sync",
    ),
}


@pytest.mark.parametrize("shape", LOOP_SHAPES)
def test_a_loop_is_read_only_through_the_literal_asyncio_run(shape):
    source, expected = LOOP_SHAPES[shape]
    assert _loop_shape(ast.parse(source))[0] == expected


def test_each_unreadable_marker_says_what_to_change():
    """
    N3 of #494's review: the failure once told every unrecognised file to
    "import nothing from asyncio by name", which is the wrong advice for an
    ``anyio`` import or a class of the caller's own named ``Runner``. Each
    marker now carries its own edit, and each kind's text is pinned here.
    """
    source = (
        "import asyncio as aio\n"
        "from asyncio import sleep\n"
        "import anyio\n"
        "from trio import run\n"
        "Runner()\n"
        "importlib.import_module('m')\n"
        "getattr(asyncio, 'x')\n"
        "r = asyncio.runners.run\n"
        "import asyncio.runners as r\n"
        "getattr(loop, 'run_until_complete')\n"
        "x = 'asyncio.runners.run'\n"
        "loaded = sys.modules\n"
        "asyncio.__dict__\n"
        "events = asyncio.events\n"
        "from importlib import import_module as load\n"
        "import sys as s\n"
        "from sys import modules\n"
    )

    assert _unreadable_loop_markers(ast.parse(source)) == [
        "line 1: `import asyncio as aio`: import it as `asyncio`, no alias",
        "line 2: `from asyncio import ...`: spell each name `asyncio.<name>` instead",
        "line 3: `import anyio`: if anyio runs the loop, run it with `asyncio.run(...)` "
        "instead; if it does not, use anyio from a module this file imports, because "
        "this test reads only the entry point's own file",
        "line 4: `from trio import ...`: if trio runs the loop, run it with `asyncio.run(...)` "
        "instead; if it does not, use trio from a module this file imports, because "
        "this test reads only the entry point's own file",
        "line 5: `Runner`: run the loop as `asyncio.run(...)`; if this `Runner` is a "
        "name of your own and not asyncio's, rename it",
        "line 6: `import_module`: a module imported by a name this test cannot read; "
        "import it with an `import` statement",
        "line 7: `asyncio` used as an object, not as `asyncio.<name>`: spell the use "
        "`asyncio.<name>`, or patch it by its string, `mock.patch(\"asyncio.<name>\")`",
        "line 8: `asyncio.runners.run` other than as the call `asyncio.run(...)`: call "
        "`asyncio.run(...)` itself",
        "line 9: `import asyncio.runners as r`: `import asyncio`, then spell each use "
        "`asyncio.runners.<name>`",
        "line 10: the string 'run_until_complete' names `run_until_complete`: run the loop "
        "as `asyncio.run(...)`; if this `run_until_complete` is a name of your own and not "
        "asyncio's, rename it",
        "line 11: the string 'asyncio.runners.run' names asyncio's `run` other than in the "
        "call `asyncio.run(...)`: call `asyncio.run(...)` itself",
        "line 12: `sys.modules`: a module reached by a name this test cannot read; import "
        "it with an `import` statement",
        "line 13: `asyncio.__dict__`: asyncio's namespace reached by a name this test cannot "
        "read; spell the use `asyncio.<name>`",
        "line 14: `asyncio.events` used as an object, not as `asyncio.events.<name>`: spell "
        "the use `asyncio.events.<name>`, or patch it by its string, "
        "`mock.patch(\"asyncio.events.<name>\")`",
        "line 15: `from importlib import import_module`: a module imported by a name this "
        "test cannot read; import it with an `import` statement",
        "line 16: `import sys as s`: import it as `sys`, no alias, so a `sys.modules` in "
        "the file is spelled whole",
        "line 17: `from sys import modules`: a module reached by a name this test cannot "
        "read; import it with an `import` statement",
    ]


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
    # G5's sweep: every statement that binds an attribute, not only `=`.
    "a for target": (
        "import httpx\nfor httpx.Client.send in [wrapped]:\n    pass\n",
        True,
    ),
    "a with-as target": (
        "import httpx\nwith wrapping() as httpx.AsyncClient.send:\n    main()\n",
        True,
    ),
    # The guard: deleting `send` is not writing it.
    "a del of send": (
        "import httpx\ndel httpx.Client.send\n",
        False,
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
    # G1 of #494's review and its sweep: `send` named by a string other than
    # the bare word, by a keyword, or by a definition in a class body.
    "mock.patch with the dotted target": (
        "from unittest import mock\n"
        "with mock.patch('httpx.AsyncClient.send', new=wrapped):\n    main()\n",
        True,
    ),
    "mock.patch as a decorator": (
        "from unittest import mock\n@mock.patch('httpx.Client.send')\ndef main(m):\n    pass\n",
        True,
    ),
    "monkeypatch.setattr with the dotted target": (
        "import pytest\npytest.MonkeyPatch().setattr('httpx.AsyncClient.send', wrapped)\n",
        True,
    ),
    "patch.multiple with send as a keyword": (
        "import httpx\nfrom unittest import mock\n"
        "with mock.patch.multiple(httpx.AsyncClient, send=wrapped):\n    main()\n",
        True,
    ),
    "the name held in a variable before setattr": (
        "import httpx\nattribute = 'send'\nsetattr(httpx.AsyncClient, attribute, wrapped)\n",
        True,
    ),
    "a send key in a dict of attributes": (
        "import httpx\nClient = type('Client', (httpx.AsyncClient,), {'send': wrapped})\n",
        True,
    ),
    "a subclass that defines its own send": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n"
        "    async def send(self, request, **kwargs):\n"
        "        return await super().send(request, **kwargs)\n",
        True,
    ),
    # #495's second shape: the class body's own blocks run with it.
    "a subclass that defines send under an if in its body": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    if True:\n"
        "        async def send(self, request, **kwargs):\n"
        "            return await super().send(request, **kwargs)\n",
        True,
    ),
    "a subclass that assigns send in a try in its body": (
        "import httpx\nclass Timed(httpx.Client):\n    try:\n        pass\n"
        "    except ImportError:\n        send = wrapped\n",
        True,
    ),
    # G5 of #494's review: the class body binds `send` by any binding, not
    # only by `def` and assignment.
    "a class body that binds send by from-import": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    from wrappers import timed_send as send\n",
        True,
    ),
    "a class body that binds send in a for": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    for send in [wrapped]:\n        pass\n",
        True,
    ),
    "a class body that binds send by walrus": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    (send := wrapped)\n",
        True,
    ),
    "a class body that binds send by with-as": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    with wrapping() as send:\n        pass\n",
        True,
    ),
    "a class body that binds send by except-as": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    try:\n        pass\n    except Exception as send:\n        pass\n",
        True,
    ),
    "a class body that binds send by a match capture": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    match wrapped:\n        case send:\n            pass\n",
        True,
    ),
    "a class body that binds send by a match star": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    match wrapped:\n"
        "        case [*send]:\n            pass\n",
        True,
    ),
    "a class body that binds send by a match mapping rest": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    match wrapped:\n"
        "        case {**send}:\n            pass\n",
        True,
    ),
    "a class body that binds send by a dotted import": (
        "import httpx\nclass Timed(httpx.AsyncClient):\n    import send.helpers\n",
        True,
    ),
    # The guard: reading `send` in a class body is not binding it.
    "a class body that reads a send it does not bind": (
        "class Mailer:\n    handler = send\n",
        False,
    ),
    # The guard: a comprehension's variable is the comprehension's, not the class's.
    "a comprehension variable named send in a class body": (
        "class Mailer:\n    names = [send for send in ('a', 'b')]\n",
        False,
    ),
    # The guard: a `send` local to one of the class's methods is not the class's.
    "a send local to a method is not the class's": (
        "class Mailer:\n    def deliver(self):\n        send = print\n        send('x')\n",
        False,
    ),
    "a subclass that assigns send in its body": (
        "import httpx\nclass Timed(httpx.Client):\n    send = wrapped\n",
        True,
    ),
    # The guard on the string rule: a word that merely contains send is not one.
    "the literal part of an f-string target": (
        "from unittest import mock\nwith mock.patch(f'{base}.send'):\n    main()\n",
        True,
    ),
    "prose that mentions send": (
        "\"\"\"Times each send.\"\"\"\nimport logging\n"
        "logging.getLogger(__name__).info('sending %s', 'resend')\n",
        False,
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
    "TRADE: a string ending in .send for another reason": (
        "events = ['request.send']\n",
        True,
    ),
    "TRADE: a keyword named send for another reason": (
        "notify(send=True)\n",
        True,
    ),
    "TRADE: some other object's send attribute": (
        "class Relay:\n    def __init__(self, callback):\n        self.send = callback\n",
        True,
    ),
    "TRADE: a class with an unrelated send method": (
        "class Mailer:\n    def send(self, message):\n        pass\n",
        True,
    ),
    # What it cannot read: a name built at run time, which no string in the
    # file spells. Every patcher measured spells it whole.
    "UNREADABLE: the name built from pieces": (
        "import httpx\nsetattr(httpx.AsyncClient, 'se' + 'nd', wrapped)\n",
        False,
    ),
}


@pytest.mark.parametrize("shape", SEND_SHAPES)
def test_a_write_to_send_is_found_by_any_spelling_that_names_it(shape):
    source, expected = SEND_SHAPES[shape]
    assert _patches_send(ast.parse(source)) is expected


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
        f"{path} may write httpx's `send` and enters the seam without a literal "
        "`capture_attempts=`. Say True or False; see this test's docstring. If "
        "none of the lines below wraps `send`, this is the trade the docstring "
        "states: say `True`, which is the default and changes nothing.\n"
        + "\n".join(_send_writes(TREES[path]))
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

    with pytest.raises(AssertionError, match="may run an event loop in a way this test cannot read") as failure:
        test_every_entry_point_enters_the_seam_of_its_shape("scripts/probe_zz_witness.py")
    assert (
        "line 1: `from asyncio import ...`: spell each name `asyncio.<name>` instead"
        in str(failure.value)
    )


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
    with pytest.raises(AssertionError, match="may write httpx's `send`") as failure:
        test_a_probe_that_wraps_send_says_which_side_of_the_patch_it_wants(
            "scripts/probe_zz_witness.py",
        )
    message = str(failure.value)
    assert "without a literal `capture_attempts=`" in message
    assert "say `True`, which is the default and changes nothing" in message
    assert "line 6: the string 'send'" in message


def test_each_send_write_is_named():
    """
    N6 of #494's review: the failure said a file "wraps httpx's `send`" when
    most of the trades wrap nothing. It says "may write" now and names each
    line it matched, so the author can tell a patch from a trade.
    """
    source = (
        "httpx.AsyncClient.send = wrapped\n"
        "mock.patch('httpx.Client.send')\n"
        "mock.patch.multiple(httpx.AsyncClient, send=wrapped)\n"
        "class Timed(httpx.AsyncClient):\n"
        "    async def send(self, request):\n"
        "        pass\n"
    )

    assert _send_writes(ast.parse(source)) == [
        "line 1: an assignment to `httpx.AsyncClient.send`",
        "line 2: the string 'httpx.Client.send'",
        "line 3: the keyword `send=`",
        "line 4: class `Timed` defines `send`",
    ]


# --------------------------------------------------------------------------
# Arguments are parsed before the seam (#462)
# --------------------------------------------------------------------------


def _parses_arguments(tree: ast.Module) -> bool:
    """Whether the file calls a parsing method anywhere, inside a seam or not."""
    return any(_called_name(node) in _PARSE_METHODS for node in ast.walk(tree))


def test_the_entry_points_that_parse_arguments_are_found():
    """
    A floor, so the next test cannot pass by reading no parse at all: the ten
    entry points that took arguments when #462 moved their parsing out of the
    seam, read as parsing — before the seam now, but parsing.
    """
    assert {
        "scripts/probe_catalogue_vs_pool.py",
        "scripts/probe_header_ab.py",
        "scripts/probe_three_shape_pool.py",
        "scripts/score_retrieval.py",
        "src/scripts/enrichment_sweep.py",
        "src/scripts/export_docling_json.py",
        "src/scripts/export_docling_markdown.py",
        "src/scripts/generate_chunks.py",
        "src/scripts/generate_gdpr_articles.py",
        "src/scripts/index_documents.py",
    } <= {path for path in ENTRY_POINTS if _parses_arguments(TREES[path])}, (
        _unless_the_enumeration_failed()
    )


@pytest.mark.parametrize("path", ENTRY_POINTS)
def test_no_entry_point_parses_its_arguments_inside_the_seam(path):
    exits = _exits_inside_the_seam(TREES[path])

    assert exits == [], (
        f"{path} can leave through argparse's `SystemExit` from inside the "
        "call-log seam: on `--help`, an argument it refuses, or its own "
        "`.error(...)`. Parse and validate before the seam is entered and hand "
        "the namespace in; see this test's docstring.\n" + "\n".join(exits)
    )


PARSE_SHAPES = {
    "parsed in the block, before the seam": (
        "def parse_args(argv=None):\n    ap = argparse.ArgumentParser()\n"
        "    args = ap.parse_args(argv)\n    if args.n < 1:\n        ap.error('n')\n"
        "    return args\n"
        "def main(args):\n    return 0\n"
        "if __name__ == '__main__':\n    args = parse_args()\n"
        "    with call_log_run_sync():\n        code = main(args)\n    sys.exit(code)\n",
        False,
    ),
    "parsed in main, inside the seam": (
        "def main(argv=None):\n    ap = argparse.ArgumentParser()\n"
        "    args = ap.parse_args(argv)\n    return 0\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        code = main()\n    sys.exit(code)\n",
        True,
    ),
    "parsed in the seam's body itself": (
        "def main(args):\n    return 0\n"
        "if __name__ == '__main__':\n    ap = argparse.ArgumentParser()\n"
        "    with call_log_run_sync():\n        code = main(ap.parse_args())\n",
        True,
    ),
    "a parse step of the file's own called inside the seam": (
        "def parse_args(argv=None):\n    return argparse.ArgumentParser().parse_args(argv)\n"
        "def main(args):\n    return 0\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        code = main(parse_args())\n",
        True,
    ),
    "parsed two calls deep": (
        "def _parse():\n    return argparse.ArgumentParser().parse_args()\n"
        "def _setup():\n    return _parse()\n"
        "def main():\n    args = _setup()\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n",
        True,
    ),
    "only the validation inside the seam": (
        "def parse_args(argv=None):\n    ap = argparse.ArgumentParser()\n"
        "    return ap, ap.parse_args(argv)\n"
        "def main(ap, args):\n    if args.n < 1:\n        ap.error('n')\n    return 0\n"
        "if __name__ == '__main__':\n    ap, args = parse_args()\n"
        "    with call_log_run_sync():\n        code = main(ap, args)\n",
        True,
    ),
    "a parser's exit inside the seam": (
        "parser = ArgumentParser()\n"
        "def main(args):\n    parser.exit(2, 'no')\n"
        "if __name__ == '__main__':\n    args = parser.parse_args()\n"
        "    with call_log_run_sync():\n        main(args)\n",
        True,
    ),
    "a subparser's error inside the seam": (
        "def main(sub, args):\n    child = sub.add_parser('x')\n    child.error('no')\n"
        "if __name__ == '__main__':\n    ap = argparse.ArgumentParser()\n"
        "    sub = ap.add_subparsers()\n    args = ap.parse_args()\n"
        "    with call_log_run_sync():\n        main(sub, args)\n",
        True,
    ),
    "a parser bound by an annotated assignment, its error inside the seam": (
        "def main(args):\n    ap: argparse.ArgumentParser = argparse.ArgumentParser()\n"
        "    ap.error('no')\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main(None)\n",
        True,
    ),
    "a parser bound by a walrus, its error inside the seam": (
        "def main(args):\n    if (ap := argparse.ArgumentParser()):\n        ap.error('no')\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main(None)\n",
        True,
    ),
    "parse_known_args inside the seam": (
        "def main():\n    args, rest = argparse.ArgumentParser().parse_known_args()\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n",
        True,
    ),
    "the async probe, parsed before asyncio.run": (
        "async def main(args):\n    pass\n"
        "async def _run(args):\n    async with call_log_run(capture_attempts=False):\n"
        "        await main(args)\n"
        "def parse_args(argv=None):\n    return argparse.ArgumentParser().parse_args(argv)\n"
        "if __name__ == '__main__':\n    asyncio.run(_run(parse_args()))\n",
        False,
    ),
    "the async probe, parsed in the coroutine the seam awaits": (
        "async def main():\n    args = argparse.ArgumentParser().parse_args()\n"
        "async def _run():\n    async with call_log_run(capture_attempts=False):\n"
        "        await main()\n"
        "if __name__ == '__main__':\n    asyncio.run(_run())\n",
        True,
    ),
    # Class A of #462 review round 1: a parser is followed to where it goes,
    # not read by the name it was made under.
    "a parser handed to a validator under another name": (
        "def _validate(parser, args):\n    if args.n < 1:\n        parser.error('n')\n"
        "def parse_args(argv=None):\n    ap = argparse.ArgumentParser()\n"
        "    return ap.parse_args(argv), ap\n"
        "def main(args, ap):\n    _validate(ap, args)\n"
        "if __name__ == '__main__':\n    args, ap = parse_args()\n"
        "    with call_log_run_sync():\n        main(args, ap)\n",
        True,
    ),
    "a parser handed by keyword": (
        "def _validate(args, parser=None):\n    parser.error('n')\n"
        "def main(args, ap):\n    _validate(args, parser=ap)\n"
        "ap = argparse.ArgumentParser()\n"
        "if __name__ == '__main__':\n    args = ap.parse_args()\n"
        "    with call_log_run_sync():\n        main(args, ap)\n",
        True,
    ),
    "a parser as a parameter's default": (
        "PARSER = argparse.ArgumentParser()\n"
        "def main(args, cli=PARSER):\n    cli.error('n')\n"
        "if __name__ == '__main__':\n    args = PARSER.parse_args()\n"
        "    with call_log_run_sync():\n        main(args)\n",
        True,
    ),
    "a parser returned under another name": (
        "def _make():\n    ap = argparse.ArgumentParser()\n    return ap\n"
        "def main(args):\n    cli = _make()\n    cli.error('n')\n"
        "if __name__ == '__main__':\n    args = _make().parse_args()\n"
        "    with call_log_run_sync():\n        main(args)\n",
        True,
    ),
    "a parser returned as a tuple's element, unpacked": (
        "def _make():\n    ap = argparse.ArgumentParser()\n    return 1, ap\n"
        "def main():\n    return 0\n"
        "if __name__ == '__main__':\n    n, cli = _make()\n"
        "    with call_log_run_sync():\n        main()\n        cli.error('n')\n",
        True,
    ),
    "a parser through an alias": (
        "def main(args):\n    ap = argparse.ArgumentParser()\n    cli = ap\n    cli.error('n')\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main(None)\n",
        True,
    ),
    "a parser bound as a tuple's element": (
        "def main(args):\n    cli, n = argparse.ArgumentParser(), 1\n    cli.error('n')\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main(None)\n",
        True,
    ),
    "a parser of a class the file derives from ArgumentParser": (
        "class Cli(argparse.ArgumentParser):\n    pass\n"
        "def main(args):\n    cli = Cli()\n    cli.error('n')\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main(None)\n",
        True,
    ),
    "error on a parser made in place": (
        "def main(args):\n    argparse.ArgumentParser().error('n')\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main(None)\n",
        True,
    ),
    "error on a parser made by a factory of the file's own": (
        "def make_parser():\n    return argparse.ArgumentParser()\n"
        "def main(args):\n    make_parser().error('n')\n"
        "if __name__ == '__main__':\n    args = make_parser().parse_args()\n"
        "    with call_log_run_sync():\n        main(args)\n",
        True,
    ),
    "a parse in a with item after the seam's": (
        "def main(f):\n    return 0\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync(), open(parse_args().out) as f:\n        main(f)\n",
        True,
    ),
    # Class B of #462 review round 1: a nested definition is reached only by a
    # call, wherever its `def` stands. The first was green before, the second
    # red, the third green: the same construct read three ways by indentation.
    "a parse in a nested function under an if, called": (
        "def parse_args():\n    return argparse.ArgumentParser().parse_args()\n"
        "def main(args):\n    if args is None:\n"
        "        def _cli():\n            return parse_args()\n        args = _cli()\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main(None)\n",
        True,
    ),
    "a parse in a nested function, never called": (
        "def parse_args():\n    return argparse.ArgumentParser().parse_args()\n"
        "def main(args):\n    def _cli():\n        return parse_args()\n    return 0\n"
        "if __name__ == '__main__':\n    args = parse_args()\n"
        "    with call_log_run_sync():\n        main(args)\n",
        False,
    ),
    "a parse in a function defined under a module-level try, called": (
        "try:\n    def _setup():\n        return argparse.ArgumentParser().parse_args()\n"
        "except ImportError:\n    pass\n"
        "def main():\n    _setup()\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n",
        True,
    ),
    # A definition runs its definition-time parts where it stands, and a
    # class its body.
    "a parse in a default of a function defined in the seam's body": (
        "def main():\n    return 0\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n"
        "        def _later(args=argparse.ArgumentParser().parse_args()):\n            pass\n"
        "        main()\n",
        True,
    ),
    "a parse in a decorator of a nested function": (
        "def main():\n"
        "    @register(argparse.ArgumentParser().parse_args())\n    def _later():\n        pass\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n",
        True,
    ),
    "a parse in a class body defined inside the seam": (
        "def main():\n    return 0\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n"
        "        class Settings:\n            args = argparse.ArgumentParser().parse_args()\n"
        "        main()\n",
        True,
    ),
    # The guard: `error` is read only on a name bound to a parser, so the
    # `logger.error(...)` every entry point writes inside its seam is not one.
    "a logger's error inside the seam": (
        "logger = logging.getLogger(__name__)\n"
        "def main(args):\n    logger.error('no snapshot')\n    return 1\n"
        "if __name__ == '__main__':\n    args = argparse.ArgumentParser().parse_args()\n"
        "    with call_log_run_sync():\n        code = main(args)\n",
        False,
    ),
    # The guard: a parse reached only after the seam has closed is not inside it.
    "parsed after the seam": (
        "def main():\n    return 0\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n"
        "    argparse.ArgumentParser().parse_args()\n",
        False,
    ),
    # The guard: a function defined in the seam's body runs only if called.
    "a parse in a function defined in the seam's body and never called": (
        "def main():\n    return 0\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n"
        "        def _later():\n            argparse.ArgumentParser().parse_args()\n"
        "        main()\n",
        False,
    ),
    # The trade: a parsing method is read by its name on any receiver, so an
    # object of the caller's own with a `parse_args` is refused. Rename it.
    "TRADE: an unrelated object's parse_args inside the seam": (
        "def main():\n    Config().parse_args(['x'])\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n",
        True,
    ),
    # The trade: parser names are read file-wide, so a name that is a parser in
    # one function and something else in another is read as a parser in both.
    "TRADE: a name that is a parser elsewhere, used for something else": (
        "def parse_args():\n    ap = argparse.ArgumentParser()\n    return ap.parse_args()\n"
        "def main(args):\n    ap = AccessPoint()\n    ap.exit()\n"
        "if __name__ == '__main__':\n    args = parse_args()\n"
        "    with call_log_run_sync():\n        main(args)\n",
        True,
    ),
    # Examples of the boundary, not the boundary itself: a parser this file
    # does not bind by a name to a call of `ArgumentParser` or `add_parser`, and
    # a parse reached through a module the file imports, where reachability
    # stops at the file's edge.
    "UNREADABLE: error on a parser made by a factory the file imports": (
        "from src.cli import make_parser\n"
        "def main(args):\n    make_parser().error('no')\n"
        "if __name__ == '__main__':\n    args = make_parser().parse_args()\n"
        "    with call_log_run_sync():\n        main(args)\n",
        False,
    ),
    "UNREADABLE: error on a parser handed through a splat": (
        "def _validate(parser, args):\n    parser.error('n')\n"
        "def main(args):\n    ap = argparse.ArgumentParser()\n    _validate(*(ap, args))\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main(None)\n",
        False,
    ),
    "UNREADABLE: a parse in a lambda called through its name": (
        "def main():\n    read = lambda: argparse.ArgumentParser().parse_args()\n    read()\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n",
        False,
    ),
    "UNREADABLE: a parse in a method of the file's own class": (
        "class Cli:\n    def read(self):\n        return argparse.ArgumentParser().parse_args()\n"
        "def main():\n    Cli().read()\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n",
        False,
    ),
    "UNREADABLE: a parse in a function handed on by reference": (
        "def _parse():\n    return argparse.ArgumentParser().parse_args()\n"
        "async def main():\n    await asyncio.to_thread(_parse)\n"
        "async def _run():\n    async with call_log_run():\n        await main()\n"
        "if __name__ == '__main__':\n    asyncio.run(_run())\n",
        False,
    ),
    "UNREADABLE: error on a parser held in an attribute": (
        "def main(cli):\n    cli.parser.error('no')\n"
        "if __name__ == '__main__':\n    cli = Cli()\n"
        "    with call_log_run_sync():\n        main(cli)\n",
        False,
    ),
    "UNREADABLE: a seam that parses inline and calls none of the file's own": (
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n"
        "        args = argparse.ArgumentParser().parse_args()\n        run(args)\n",
        False,
    ),
    "UNREADABLE: a parse reached through an imported function": (
        "from src.cli import read_arguments\n"
        "def main():\n    args = read_arguments()\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        main()\n",
        False,
    ),
}


@pytest.mark.parametrize("shape", PARSE_SHAPES)
def test_a_parse_reached_inside_the_seam_is_found(shape):
    source, inside = PARSE_SHAPES[shape]
    assert bool(_exits_inside_the_seam(ast.parse(source))) is inside


def test_each_exit_inside_the_seam_is_named():
    source = (
        "def _validate(ap, args):\n"
        "    if args.n < 1:\n"
        "        ap.error('n')\n"
        "def main(argv=None):\n"
        "    ap = argparse.ArgumentParser()\n"
        "    args = ap.parse_args(argv)\n"
        "    _validate(ap, args)\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n"
        "        code = main(argparse.ArgumentParser().parse_known_args()[0])\n"
    )

    assert _exits_inside_the_seam(ast.parse(source)) == [
        "line 3: `ap.error(...)` in `_validate`",
        "line 6: `ap.parse_args(...)` in `main`",
        "line 10: `argparse.ArgumentParser().parse_known_args(...)` in the seam's body",
    ]


def test_a_parse_inside_the_seam_fails_its_entry_point(monkeypatch):
    """
    The per-file test itself, on a planted entry point in the shape every
    entry point that took arguments had before #462: ``main(argv)`` parsing,
    called from the seam's body.
    """
    monkeypatch.setitem(TREES, "scripts/probe_zz_witness.py", ast.parse(
        "import argparse\n"
        "def main(argv=None):\n"
        "    ap = argparse.ArgumentParser()\n"
        "    args = ap.parse_args(argv)\n"
        "    return 0\n"
        "if __name__ == '__main__':\n"
        "    with call_log_run_sync():\n        code = main()\n"
        "    sys.exit(code)\n"
    ))

    with pytest.raises(AssertionError, match="from inside the call-log seam") as failure:
        test_no_entry_point_parses_its_arguments_inside_the_seam("scripts/probe_zz_witness.py")
    message = str(failure.value)
    assert message.startswith("scripts/probe_zz_witness.py can leave through argparse's `SystemExit`")
    assert "line 4: `ap.parse_args(...)` in `main`" in message
