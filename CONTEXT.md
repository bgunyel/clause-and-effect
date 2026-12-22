# Clause and Effect

A question-answering system over regulatory text, built evaluation-first: an
architecture decision is measured before it is kept. A check asserts, a probe
asks, and the two must not borrow each other's name. This glossary is written
lazily — a term is added when a collision has actually been resolved in the
repository, not in advance of one.

## Language

**Acceptance cell**:
One `(model, channel, provider)` triple, the unit a rule-in or rule-out is
judged on and the thing R1 names and R6 re-tests. Each part is read from the
cell's own rows, never from configuration that may have changed since: the
model is the `ModelNames` value the rows carry, e.g. `deepseek-v4-flash-0731`,
not the OpenRouter slug that value was sent as and not the wire id the response
reports; the channel is the `structured_output` mode the rows carry. So a new
model or a new channel is a new cell, inheriting nothing from the old one,
while a change *behind* the model — a provider redeploying, an alias being
moved, a library repointing the value's slug — leaves the cell the same, and
measuring it again is a re-test (#378).
_Avoid_: pin candidate, model cell

**Acceptance rate**:
For one `(model, channel, provider)` cell, the share of the calls that provider
**served** which came back structurally clean. Its denominator is the calls the
provider served, never the calls in which it was offered — that is pool
exposure. It is the rate a rule-in or rule-out is judged on. A pool holding one
provider leaves it fully identified, because a served call can still fail; what
a one-provider pool removes is the pin's choice, not the rate.
_Avoid_: selection rate, routing propensity

**Active dev branch**:
Defined in agent-guards' [`docs/agent-rules.md`](https://github.com/bgunyel/agent-guards/blob/agent-guards--v0.2.1/docs/agent-rules.md), under Terms, with the
guards that use it; not restated here, so the two cannot drift. Here it is the highest `dev-NN`, which Bertan merges.

**Case list**:
The one ordered list of every Tier-1 case that acquisition takes prompts from.
Every cell in a family uses its first n positions, n from R2, and §4's 29 are
its head (#401).

**Case text**:
The question, gold answer and supporting quote of a Tier-1 case as the
pre-registration froze them, which is what acquisition sends and what quote
token count is measured on. The golden set goes on being corrected and the case
text does not follow it, so the same case id can name different text in the
two.
_Avoid_: golden set (for acquisition's input)

**Check**:
An assertion whose expected verdict is written out in advance, so running it can
only agree or disagree with what was already claimed. Every assertion in the
check suite agent-guards' hooks are held to, `hooks/check-hooks.sh` and the
files it sources, is a check.
_Avoid_: probe, test

**Header condition**:
Whether a request, as it was actually sent, asked OpenRouter for routing
metadata. It belongs to one request, not to a run or a date: a run that adopted
the capture seam can still send a headerless request, and a request the seam
never saw cannot be assumed to carry the header. So a comparison across
conditions reads the condition per request and never infers it from when the
request was made. It is not the **observation state**, which says where a
recorded served provider was read from — a request can carry the header and the
response still omit what the header asked for (#34).
_Avoid_: header state, request condition

**History entry**:
A file under one of the append-only directories — `docs/dev-log/`,
`docs/lessons-learned/`, `docs/eval-reports/` — that is present on the active
dev branch at the point where a branch last took that branch in: its merge base
with the active dev branch's tip, not the tip itself, since an entry merged
after a branch forked is one that branch never had and so cannot have
rewritten. It is never rewritten; a correction goes in a newer entry. Before it
is merged, the same file is a **draft**: it has not reached the active dev
branch, and correcting it — after review or at any other time — is the ordinary
case, not a breach. A directory's `README.md` describes the directory rather
than recording anything, and is neither.

What makes a file history is where it stands, not whether it exists, is
committed or is pushed. Existence was the first answer, and it froze a draft the
moment it was written. In #149 it refused two sessions correcting their own
unmerged entries: one went around the refusal with a script, the other left
four stale counts in a pushed entry. The append-only rule is also stated by
this effect rather than by the commands that could cause it: a history entry
of which the merge base's copy is no longer a byte prefix has been rewritten,
whichever tool did it. A pure append leaves that prefix intact, so it is not a
rewrite. Nor is the one exception below: an entry whose only difference from
that copy is its first line's session segment, corrected onto the file name, has
been relabelled and not rewritten, and a check built from this sentence has to
allow for it (#177).

One part of one line of a history entry is the entry's *label* rather than its
history, and may be corrected in place: the session segment of a `docs/dev-log/`
entry's `# <date> · <session> — <rest>` heading, when it disagrees with the
session the file is named for, changed only to agree with it. A label that
contradicts its own file name states nothing a reader relies on — it misfiles
the record. The date, the rest of the heading and every byte of the body remain
history and are refused as before, and a correction to anything the entry *says*
still goes in the newest entry. ADR 0003 decides this (#177) and
`append-only-docs-edit.sh` computes it. The Bash half makes no exception for it,
because a command's text cannot show what it would leave unchanged: the
spellings it refuses on an entry — `sed -i`, `rm`, `mv`, `cp`, `tee`, `truncate`
and a `>` — it refuses for the correction too, and an interpreter or another
in-place editor, which it does not refuse at all, is #246's to close.
_Avoid_: frozen entry, published entry, old entry

**Issue file**:
The checks written by the work that closed one issue, kept in one file named by
that issue, under agent-guards' `hooks/checks/` (here until the guards moved,
ADR 0008). Tags name what a check covers; an
issue file names who wrote it, so its checks may carry any requirement's tags.
It is not a section, which is a heading in the suite's output that rows from
several issue files may sit under.
_Avoid_: family, section

**Lapsed pass**:
A rule-in pass whose cell a recorded R6 cause reaches before the acceptance
read is handed off. It stands as a result and licenses no membership and no
pin; only a re-test, spending a reserve slot, can license one again (#414).
_Avoid_: revoked, stale pass, failed (a lapsed pass is not a claim about a rate)

**Mixed cell**:
An acceptance cell whose served rows carry more than one permaslug with no
recorded cause between them. It cannot be ruled in; its outcome is mixed, and
it is re-tested only from a recorded cause (#387).

**No-response attempt**:
An upstream attempt that left the client and got no HTTP response, so its
`llm_attempt.http_status` is null. It names no provider, so it is never in an
acceptance rate's denominator. It is still counted, per `(model, channel)` for
organic routing and per cell under a measurement pin, because dropping it would
let a provider that never answers read as one that never failed (#371). The
count is per `(model, channel)` under organic routing, but the no-response share
is read per cell under both regimes: under organic routing every no-response
attempt is charged to the candidate, the worst case, and under a pin the attempt
is attributed to the cell's condition by construction (#391). It is
counted per attempt, not per call: a call that got no response on its first
attempt and was served clean on its second has status `OK`. Not *timeout*: a
timeout exists only relative to a deadline, and an attempt gets no response for
other reasons too. Which one it was is read from the row's `error_type`, never
from a status: a call that raised is logged as `TRANSPORT_PROBLEM` whatever
raised it (#383). Not
*unattributed*: a 4xx or 5xx with no router metadata is also unattributed, yet
it got a response, and the count keeps it in a bucket of its own.
_Avoid_: timeout, unattributed

**Pool exposure**:
The number of calls in which a provider was among the endpoints the router
offered — the candidate pool, read per attempt. It says whether a provider
*could* have served a call, and so tells apart the two ways an acceptance cell
can have no observations: exposure zero is `NOT_IN_POOL`, never offered, and
exposure above zero with nothing served is `OFFERED_NOT_SERVED`. It does not say
whether a cell is testable — serving does (#367). It is not the denominator of
an acceptance rate: a provider offered in 100
pools and served in 3 has an exposure of 100 and three observations. The number
of distinct providers across a cell's observed pools is what decides whether a
pin is a choice at all — with one, there is no alternative to pin away from.
_Avoid_: denominator, acceptance

**Probe**:
An empirical measurement whose answer is not known until it runs. Each
`scripts/probe_*.py` is a probe — one measurement, its output landing in
`docs/eval-reports/`.
_Avoid_: check

**Re-test**:
A new acquisition of an existing acceptance cell after a recorded R6 cause,
counting only the rows that descend from the cause (R-i). Its rule-in and its
no-response share are both read on one reserve slot, α/(m·2ʲ) with j counted
across the `(model, channel)`. The slot is spent when the membership read is
decided, by R3 evaluating or by an early stop fixing the share; a mixed outcome
or an acquisition a cause ended passes it on unspent (#397, #414, #422).
_Avoid_: retry (an attempt within one call), re-run

**Reserved act**:
Defined in agent-guards' [`docs/agent-rules.md`](https://github.com/bgunyel/agent-guards/blob/agent-guards--v0.2.1/docs/agent-rules.md), under Terms, with the
guards that use it; not restated here, so the two cannot drift.

**Testable cell**:
An acceptance cell whose provider served at least one call, so that it holds
observations a rule-in or rule-out can be judged on. Being offered is not
enough: a provider offered in every pool and never selected has no observations
and cannot produce a false rule-in. The multiplicity correction is nonetheless
taken over the named set and not over testable cells: m is the named set's size,
fixed at R1, because R2 declares n before a cell's first call and the testable
count is known only once acquisition ends (#377). A named cell that is never
served costs the correction power and buys nothing, and that cost is accepted.
Testable is still reported, and the gap to the named set is always shown.
Whether a cell is testable can be seen without reading any rate, because the
router picks a provider before the response exists. That holds for structure failures, which reach the router as
ordinary responses, and not for HTTP-level failures, which can change what the
router offers or picks next — a limit the offered count shares (#367).
_Avoid_: offered, in the pool

**Worktree branch**:
Defined in agent-guards' [`docs/agent-rules.md`](https://github.com/bgunyel/agent-guards/blob/agent-guards--v0.2.1/docs/agent-rules.md), under Terms, with the
guards that use it; not restated here, so the two cannot drift.

