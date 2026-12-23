# Organic routing is one closed request on OpenRouter

The acceptance reads sort every call into a routing regime. They used to read
it off `only` alone, and every other key of the `provider` object was ignored.
#471 then made a SQL NULL `requested_provider` organic as well. So one
*organic* condition pooled `{"require_parameters": true}`, `{}`,
`{"sort": "price"}`, NULL, `order` and `ignore`, and calls to any server. A
server other than OpenRouter does not apply the `provider` object at all
(#473).

That matters because of why every config sends `require_parameters`
(`src/llm_config.py`, `model_args`). Without it, OpenRouter may route to a
provider that ignores `response_format`. That provider answers in prose, and
the prose reply is a `STRUCTURE_PROBLEM`, which is the rate the pin read and
the positive control measure. A read that mixed calls with and without it
would pool two conditions into one rate. The pre-registration says
observations of different conditions never pool.

No recorded row should be affected today. Every config is
`LlmServers.OPENROUTER` and sends `{"require_parameters": true}`, and the
recorder is the column's only writer. That is derived from the code and its
history, not counted in the table. The exposure is future.

## Decision

One classifier, `reads._routing(llm_server, requested_provider)`, decides a
call's routing. Every regime read takes the regime from it alone: the pin
read, the positive control, the difficulty read, provider variance and joint
refusal. This is #439's rule, "no two reads can disagree", extended from
`only` to the whole regime. Each of the four statements behind those reads
selects `llm_call.llm_server`.

The classes, decided in this order:

1. **Another routing** for any server but OpenRouter, whatever the request
   holds, an unreadable request included.
2. **Unknown regime** for an OpenRouter request that `_only_of` cannot read,
   an empty `only` among them. This is unchanged from #439.
3. **Forced** for `only` naming exactly one provider with `allow_fallbacks`
   false. This is unchanged.
4. **Organic** for exactly `{"require_parameters": true}`: an object whose
   sole key is `require_parameters`, holding JSON `true`. It is compared with
   `is True`, because in Python `{"require_parameters": 1}` equals
   `{"require_parameters": True}`.
5. **Another routing** for everything else.

Bertan's decisions, relayed on #473 on 2026-12-14:

- **(a)** `require_parameters` is part of the regime. A request without it is
  another routing, NULL included.
- **(b)** `order` and `ignore` restrict routing the way `only` does. A request
  carrying either is another routing.
- **(c)** `llm_server` is part of the regime. Organic requires OpenRouter, and
  a call to any other server is another condition, whatever its request
  holds, because no other server applies the `provider` object.
- **(d)** The existing pattern stays. A request that can be read but differs
  is *another routing*: it is counted and never pooled. Only an unreadable
  request or an empty `only` is an *unknown regime*. Nothing new refuses a
  whole read.
- **(e)** There is no `n_null_request` counter. Under (a), NULL is no longer
  pooled, so the counter is not needed.
- **(f)** Provider variance and joint refusal read `allow_fallbacks` through
  the classifier, as the pin read does. Their group keys gain the class:
  `(run_id, model, routing, only)` and `(model, routing, only, candidate_set)`.
  So a forced pin and a one-provider `only` that allows fallbacks never share
  a group, and neither do organic and another routing with no `only`.

**Organic is a closed shape**, which is triage's reading of "no other routing
restriction". It is not "everything except `only`, `order` and `ignore`".
OpenRouter's `provider` object has other keys that narrow the provider pool,
among them `quantizations`, `data_collection`, `max_price` and `zdr`, and an
open rule would pool each of them into organic. The closed shape holds the one
request every config sends today. Any other readable object is another
routing.

**This reverses #439 and #471's "a NULL `requested_provider` is organic".**
The trade it makes: a NULL request is no longer pooled into organic. It is
counted as another routing, and it is not refused as an unknown regime. So in
the pin read it blocks `regime_uniform` only for a cell it touches. A served
one touches the cell of the provider that served it. An unserved one with no
`only` in force cannot be placed, so it touches every cell of its family,
forced and organic. That is the pin read's rule for what it cannot tell: not
knowing is never read as *did not touch*. Read as touching nothing, it fell
out of every count: it left the organic share's A, as it should, and was
counted nowhere else, and a forced cell beside unserved pins sent to another
server read as a passed member (#536 round 1). The cost: an unserved NULL or
`{}` call, organic before this decision and so no forced cell's concern,
now declines a forced pass, and one unserved call declines every cell of its
family. An unserved *organic* attempt still touches no forced cell, because
it is the organic read's, in its A family-wide. Even unserved, another
routing is not an unknown regime: it is counted in `n_other_regime`, and a
served one, or one whose `only` in force leaves the cell out, still blocks no
cell it did not touch. Placing an unserved call by its `only` assumes `only`
is a hard allowlist even where `allow_fallbacks` is not false. That has not
been observed on OpenRouter, and #539 owns it.

## Consequences

- **Within another routing, shapes pool with each other.** Variance and
  refusal key on the class and on `only`. So NULL, `{}` and a call on another
  server, all with no `only`, share one *other* group per run and model, or
  per model. That group is reported, but nothing verifies a pin against it.
  A call on another server is keyed with `only` as `None`, because a pin it
  carried was never in force. The pin read asks the same key, `_group_key`,
  whether another routing's `only` names its cell, so such a pin places a
  call only by where it was served, and no two reads disagree on which `only`
  a call ran under. Unserved, it is placed nowhere, and it touches every cell
  of its family.
- **The server comes before the request.** A non-OpenRouter call with an
  unreadable request is another routing, not an unknown regime. That follows
  (c)'s "whatever its request holds". It also keeps a call to a server that
  ignores the object from making every OpenRouter pin read of its family
  inadmissible.
- **The positive control counts what it leaves out.** It gains
  `n_other_routing`, the channel's attempts of another routing, beside its
  `n_unknown_regime`. Neither count decides its outcome.

  *Superseded by ADR 0010 (#477) for `n_unknown_regime` only: any unknown
  regime in the family now withholds the control's verdict. `n_other_routing`
  still decides nothing.*
- **Not decided here: whether a forced pin must also send
  `require_parameters`.** Forced is unchanged. `{"only": [P],
  "allow_fallbacks": false}` is forced with or without `require_parameters`,
  and with any other key beside it. A pin's single provider either honours
  `response_format` or fails the cell. Whether the two shapes are one
  condition is not settled by #473.

## What was rejected, and why

- **Keep NULL organic and add an `n_null_request` counter** to each read. A
  third review pass on #471 suggested it. The counter would make the
  no-NULL-row claim checkable on every read, but the pooling it reports
  would continue. Under (a) the pooling itself is the defect.
- **Refuse a whole read once its scope holds a call that did not send
  `require_parameters`.** That would turn a readable, different request into
  an unknown regime, against (d). One stray call would then block every read
  of its scope, including cells it never touched. A served call is placed by
  its provider, and it is not charged to other cells. Only an unserved one
  with no `only` in force is charged to every cell of its family, because
  nothing says which it touched. That an `only` in force says so is an
  assumption, unobserved where fallbacks are allowed (#539).
- **Read the regime off `only` alone**, which was the state before this
  decision. It pools calls with and without `require_parameters`, and calls
  to servers that do not apply the `provider` object. It also treats
  `order`/`ignore` restrictions as organic. And it lets variance and refusal
  put a forced pin and a pin that allows fallbacks in one group, while the
  pin read keeps them apart.
