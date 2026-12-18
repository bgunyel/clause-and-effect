# An unknown regime withholds the positive control's verdict

This decision supersedes one consequence of ADR 0009, *"Neither count decides
its outcome"*, for `n_unknown_regime` only. `n_other_routing` still decides
nothing, and the rest of ADR 0009 stands. Its decision (d), *"Nothing new
refuses a whole read"*, describes what #473 itself changed, and is not
superseded.

## Decision

Where the positive control would return `AGREES` or `DISAGREES`, it returns
`ControlOutcome.REGIME_UNKNOWN` if its `(model, channel)` family holds any
attempt of an unknown regime. Bertan decided this, relayed on #477 on
2026-12-18:

- **It is read last.** `ATTRIBUTION_BROKEN`, `ATTRIBUTION_UNCHECKED` and
  `NOT_RUN` keep their precedence, with an unknown regime present or not.
- **The scope is the whole family**, as it is for the pin read's
  `no_unknown_regime`. The provider that served the row does not matter.

The rates and both counts are returned unchanged, so a reader can see what was
withheld and why. #477's brief asks for that as behaviour.

§8 of the provider-acceptance pre-registration fixes what each control outcome
means, so this is also a dated amendment to that file (2026-12-18). It was
committed before the code.

## Why

The control compares rank and direction only, and it leaves an unknown-regime
row out of its rates. Such a row may have been an organic call. Measured at
`3af84fd`, before the change, over the suite's fixtures: one unread Parasail
failure made the control return `DISAGREES` where the same row sent as organic
gave `AGREES`, and two unread CoreWeave failures did the reverse. So the
verdict could be decided by rows the control never read.

The pin read already declined such a family. The two reads agreed on which rows
are of an unknown regime, and not on what follows from one. The control is what
shows that the log can be trusted for the pin query, so it should not pass
where the pin read may not.

## The trade

An unknown-regime call that did not end on a named provider also withholds the
verdict, though it could not have changed the rates: a rate counts a call under
the provider that served its last attempt. Either a provider outside the
comparison served that attempt, or no provider did, as after a transport
failure or a timeout. Narrowing the rule to calls that ended on a named
provider would keep that verdict. It would also give the control a scope of its
own, different from the pin read's.

## What was rejected, and why

- **Keep the verdict and report the count beside it**, which was the state
  before this decision. The verdict is what gets quoted, and a count beside it
  does not say that the verdict could have been the other one.
- **Reuse `ATTRIBUTION_UNCHECKED`.** Attribution can still be checked in such a
  family, and it was. What could not be read is the routing request.

## Consequences

- One unreadable request makes the control give no verdict for as long as the
  row is in the runs it is given. What follows a withheld verdict is not
  decided here.
- An empty `only` counts as an unknown regime because what OpenRouter does with
  it has not been observed (#439). Observing it could relax this rule too.
- The control still counts neither bypassed nor orphaned attempts. #540 owns
  that, and this decision is a precedent for it, not an answer to it.
