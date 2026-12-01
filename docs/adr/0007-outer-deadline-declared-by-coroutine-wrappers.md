# An outer deadline is declared by a coroutine wrapper, never by a block

The call log records the outer deadline a model call ran under, because the
wrapper cannot see a `wait_for` above it (#385). The caller therefore declares
it, through a contextvar the wrapper reads. This decision is about *how* the
caller declares it in `src/eval/` and `scripts/`.

**Two coroutine wrappers make every declaration:**
- `with_deadline(seconds, coro)` imposes a bound and declares it in one act.
- `without_deadline(coro)` declares that there is none. It is entered once, at each judged entry point's root.

Each declares inside the coroutine it returns. The context manager both are
built on, `deadline_in_force`, is named nowhere in that scope, and
`tests/test_case_attribution.py` refuses it there.

## Why not a block

A `with deadline_in_force(...)` block declares for the code *written* inside
it. A contextvar is read where a coroutine *runs*, and a coroutine runs where
it is awaited, or where a Task wrapping it starts. A coroutine built inside a
block and run after it runs under whatever was declared outside, and a static
check of the block cannot see that it left.

Review of #457 (#435) found three spellings of the same escape, one in each
of its first three rounds, before the wrappers replaced the blocks (a fourth
round held the root to the `asyncio.run(f(...))` that starts the process, and
a fifth found that a nested wrapper loosened an outer bound; see
*Consequences*):

1. **Round 1: a bound declared as a block around a `wait_for` of the same
   expression**, with a static clause pairing the two. Round 2 measured
   `with deadline_in_force(T): pending = asyncio.wait_for(...)`, then
   `await pending` after the block, as green. At run time that call wrote
   *declared, no bound* for a call a 120 s deadline cut short, which is the
   error #385 exists to prevent, and no runtime check noticed, since the row
   *was* declared.
2. **Round 2: `with_deadline` replaced the pairing for the bound**, and the
   root kept its `with deadline_in_force(None)` block. A static check that the
   use did not escape (assigned, returned or yielded out of the block) closed
   `pending = main()` and `return main()`.
3. **Round 3: `coros.append(main())` in the root block, then
   `gather(*coros)` after it**, measured green. A method call is not an
   assignment, so the escape check did not see it. At run time those rows
   read *undeclared*, so the runtime register would have reported it. It was
   still a static false green, and the third spelling of one class.

Widening the escape check again would have closed the third spelling and left
the next one open. A wrapper has no outside for a coroutine to escape to: the
declaration is made by the coroutine that runs the code, so it holds wherever
that coroutine is awaited.

## What was rejected, and why

- **Declaring `None` at each call site** rather than at the root (round 1's
  suggestion). When it was rejected, a site-level *none* in a reusable
  function such as `judge.probe_case` would have overwritten the bound of any
  caller that ran the function under a deadline. The rows would then have
  read *no deadline* for calls a deadline cut short. Since round 5 the
  runtime keeps the tighter bound, so that would no longer misrecord. The
  root is still the one place where *none* is a true statement about the
  whole process, though, and the one place it is needed for *undeclared* to
  mean *forgotten*. A static clause holds `without_deadline` to roots.
- **A stricter lexical rule**: "the deadline call is the operand of an `await`
  in the block", or "refuse a coroutine bound to a name" (round 2's
  suggestions). Each narrows the shapes a block admits, and none covers a Task
  created before the block and awaited inside it.
- **Keeping the blocks and leaning on the runtime register.** That register
  counts only *undeclared* calls. A bounded call that escaped into a *none*
  is declared, so the register cannot see it.

## Consequences

- **A declaration never loosens a bound already in force.** Nested, the
  tighter declared bound is recorded, because that is the one that cuts the
  call off: `with_deadline(120, ...)` inside `with_deadline(30, ...)` records
  30, and `without_deadline` inside a bound records the bound. That holds in
  `deadline_in_force`, under both wrappers, so it does not rest on the static
  clause below.
- **`without_deadline` is held to a root**: module level, or a function that
  nothing in the tree calls or names except the `asyncio.run(f(...))` that
  starts the process.
- **The static net's coverage clause asks one structural question.** Does a
  stage call reach a wrapper's coroutine argument through nothing but calls
  that only create a coroutine: a module-level `async def`, `with_case`, or
  the wrappers? Anything else on that path may run code at once, outside the
  declaration. `without_deadline(ensure_future(main()))` schedules a Task in
  the caller's context before the wrapper's coroutine starts.
- **The wrappers raise, against CLAUDE.md's "nothing in the call log
  raises", and the trade is taken knowingly.** That rule is about logging
  failures, which must never fail a judged call. A wrong argument to a
  wrapper is not one: it is the caller's mistake, found at the call on the
  first run and before a model call is paid for, as #385 asked of a bad
  bound. Swallowing it would leave the rows misattributed or misdeclared,
  and nothing else would notice. CLAUDE.md's rule carries the qualifier.
- **All three wrappers are plain functions that refuse at the call.**
  `with_case` is one of them. They refuse a Task, which copied its context
  when it was created, outside the declaration. A refusal raised only on
  await would become a list element under `gather(...,
  return_exceptions=True)`.
- **One residual is accepted, in two shapes.** A coroutine run under a
  wrapper that awaits a Task created outside that wrapper. Or an `async def`
  helper on the path that stores its argument instead of awaiting it, so
  that the coroutine runs after the wrapper has finished (#460); its rows
  read *undeclared*, which the runtime register reports. The Task copied the context it was
  created in, and no clause follows a Task from its creation to its await. A
  coroutine already handed to `create_task` is still a coroutine, so the
  wrappers cannot tell it apart either.
- **A deadline built by hand has no name to match**, such as
  `loop.call_later(t, task.cancel)`. It is left to the runtime register.
