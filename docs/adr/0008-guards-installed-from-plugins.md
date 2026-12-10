# The guards are installed from two plugins, not kept in this repository

The hooks that keep an unattended agent inside its boundary, their check suite,
their mutation harness and the skills beside them were built here, in
`.claude/hooks/` and `.claude/skills/`. They now come from two Claude Code
plugins, enabled in `.claude/settings.json` (#528):

- **agent-guards** (`bgunyel/agent-guards`): the hooks, the `branch-hygiene`
  and `housekeeping` skills, the written rules for an agent
  (`docs/agent-rules.md`), and the reusable `config-check` and `version-check`
  workflows.
- **supply-chain-guards** (`bgunyel/supply-chain-guards`): the `waiver-review`
  skill, the `supply-chain-guards` command the Makefile's gate targets run,
  and the reusable `supply-chain` workflow. It depends on agent-guards.

What stays here is this repository's own: `.claude/agent-guards.json` (the
protected folders and the uv groups), CLAUDE.md's short section on what this
repository adds to the rules, and this decision.

## Why

The guards were never about this repository's product. They hold for any
repository an agent works in, and the next ones (`text-to-sql-eval`,
`ai-common`) need them too. Copying them would give each repository its own
copy to drift, each tested only where it was written. One plugin, released
under a tag, is tested once, in its own CI, and each repository runs a version
it can name.

Keeping them here also cost this repository directly. Its CI ran the whole hook
suite, about ten minutes, and the mutation passes ran by hand for most of a
day. And while the guards were being moved, everything under `.claude/hooks/`,
`.claude/skills/` and `.github/` was frozen here.

## What was rejected

- **A copy in each repository**, kept in step by hand. That is the drift this
  decision exists to end.
- **A git submodule or subtree.** The hooks would still sit in each
  repository, and their suite would still run in each repository's CI. A
  submodule pins a commit, not a version range that a release can satisfy.
- **This repository as the source, with others copying from it.** Its CI would
  keep carrying a suite that is not about its product, and a fix for another
  repository would land here first.

## Consequences

- **A guard is fixed in agent-guards or supply-chain-guards**, with a check
  that fails without the fix, and reaches this repository as a release. The
  guard issues filed here move to agent-guards.
- **ADRs 0002, 0004, 0005 and 0006 stay as written.** They record decisions
  taken here about the boundary and the check suite. The files they name are
  in agent-guards now; up to `clause-and-effect--v0.1.0` they were here, and
  the history before the move is this repository's.
- **ADR 0001 still holds.** The boundary rests on hooks, not on a ruleset, for
  the reason it gives. Only where the hooks come from has changed.
- **A session loads the plugins from the person's local copy of each
  marketplace.** After a release, that copy has to be updated before a
  session, or an older agent-guards can resolve and supply-chain-guards does
  not load, though its install reported success.
- **`.claude/agent-guards.json` is a person's edit.** The plugin refuses an
  agent writing it, creating it included, so emptying the protected folders is
  never one agent edit away.
- **CI calls the plugins' workflows, pinned to a release tag.** The `supply-chain`
  check waits until supply-chain-guards can read reviewed waivers committed to
  the repository. Until then 11 of the locked packages would fail it on
  findings already reviewed on a laptop.
