"""
The judge's words for a model call — an adapter over :mod:`src.llm`.

This module used to hold the machinery as well: building a structured-output
model, classifying what came back, timing it and logging it. On 2026-08-26 all
of that moved to :mod:`src.llm`, on Bertan's observation that most of it is not
specific to the sufficiency judge and that ``llm_call`` **will be used wherever
a model call is made, including every module under**
:mod:`src.clause_and_effect`. A wrapper both packages must reach cannot live
inside one of them.

What is left is what the judge means rather than what a model does:

``JudgeResponseError``
    The same failure as :class:`~src.call_log.call.LlmResponseError`, said in the
    judge's terms — a *case* that was not judged. Kept a distinct type because
    the sample size depends on nobody catching it by accident.
``StageResponse``
    :class:`~src.call_log.call.LlmResponse` under the name five stages, two
    aggregators and six probe scripts are typed on.
``require_response`` / ``stage_call``
    The ``stage=`` vocabulary. Both add to the shared tier which of five
    identically-shaped call sites this was. ``stage_call`` adds one more
    thing, which is the judge's too: it is the one place every judge call
    passes and no product call does, so it is where a judge call made with no
    case or no declared outer deadline is noticed and counted (#435).

**One thing is deliberately no longer identical.** The row the log writes for a
failed call now carries the shared tier's wording, without the ``stage``
prefix and without "the case was not judged" — because ``llm_call`` writes the
row before this module ever sees the exception. Nothing is lost: ``llm_call``
has a ``stage`` column, and putting the stage in the message too would store the
same fact twice and make the column the copy that can drift.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, TypeVar

from pydantic import BaseModel

from src.call_log.capture.context import (
    UNATTRIBUTED, UNDECLARED_DEADLINES, current_case, current_deadline,
)
from src.call_log.call import LlmResponse, LlmResponseError, llm_call, require_payload

if TYPE_CHECKING:
    from langchain_core.language_models import LanguageModelInput
    from langchain_core.runnables import Runnable

    from src.llm.structured import StructuredPayload

logger = logging.getLogger(__name__)

# The structured-output shape a judge stage returns. Each stage has its own.
_SchemaT = TypeVar("_SchemaT", bound=BaseModel)

# What a stage hands back once it has mapped the schema into a domain type —
# `Decomposition`, `BlindAnswer`, a list of `Claim`.
_ValueT = TypeVar("_ValueT")


class JudgeResponseError(LlmResponseError):
    """
    A stage's model call returned nothing parseable into its schema.

    Everything about *why* this is a distinct exception type is in
    :class:`~src.call_log.call.LlmResponseError`, and everything about what it
    carries — the failed call's price, generation id and reasoning tokens — is
    inherited from it. What this subclass adds is the judge's reading of the
    event: **the case was not judged**, and a caller that folds it in with a
    judgement silently shrinks the sample.

    A subclass rather than a separate hierarchy, so that a call site which
    genuinely does not care which tier raised — a probe totalling spend across
    failures, say — can catch the shared type and still see these.
    """


@dataclass(frozen=True)
class StageResponse(LlmResponse[_ValueT]):
    """
    One stage's result, what the calls to produce it cost, and which they were.

    Adds no field to :class:`~src.call_log.call.LlmResponse`; it is the same three
    facts under the name the judge's five stages, ``stage_a_twocall.decompose``,
    ``judge.probe_case`` and the probe scripts are written against. The
    reasoning behind each field — why ``cost`` may be ``None`` and why that is
    not ``0.0``, why ``calls`` is a tuple — is on the base class, where the
    product path can read it too.
    """


def require_response(
    payload: "StructuredPayload[_SchemaT] | None", *, stage: str
) -> StageResponse[_SchemaT]:
    """
    Unwrap a stage's structured payload, or raise naming the stage.

    The unwrapping itself is :func:`src.call_log.call.require_payload`; this adds the
    stage. The stage label is not decoration — it is the only thing in the
    message that says *which* of five identically-shaped call sites failed, and
    a run that loses a case needs to record which stage lost it.

    Args:
        payload: Whatever ``ainvoke`` returned.
        stage:   Which stage is asking, for the error message.

    Raises:
        JudgeResponseError: if the model returned no parseable structure.
    """
    try:
        response = require_payload(payload)
    except LlmResponseError as exc:
        raise _as_judge_error(exc, stage=stage) from None
    return StageResponse(
        value=response.value, cost=response.cost, calls=response.calls
    )


async def stage_call(
    runnable: "Runnable[LanguageModelInput, StructuredPayload[_SchemaT]]",
    prompt: Any,
    *,
    model_params: Dict[str, Any],
    stage: str,
    metadata: Dict[str, Any] | None = None,
) -> StageResponse[_SchemaT]:
    """
    :func:`src.call_log.call.llm_call`, in the judge's vocabulary.

    Everything that happens — the timing, the log row, the three statuses, the
    re-raise of a failure that was still billed — happens down there. This
    exists so the five stage call sites stay one line each and so a stage that
    fails says which stage it was.

    **It is also where a forgotten** ``with_case`` **or deadline declaration
    is noticed** (#21, #435). Every judge stage reaches
    the log through here and nothing on the product path does, so
    ``current_case() is None`` needs no ``stage`` test, no list and no sentinel
    to mean exactly *a case was judged without being named* — and, because
    every judged entry point runs ``main()`` under ``without_deadline`` at its
    root, and every bound is imposed through ``with_deadline``, an undeclared deadline here means exactly *a
    declaration was forgotten*. Every judge call is counted in
    :data:`~src.call_log.capture.context.UNATTRIBUTED` and
    :data:`~src.call_log.capture.context.UNDECLARED_DEADLINES`, each forgotten one
    by stage, and the first forgotten call of a stage is also logged as a
    WARNING. The entry-point seam prints both registers' lines at exit when the
    log is enabled — with it off no row is written, so there is nothing to
    misattribute, and only the warning shows. This is the backstop: the static test in
    ``tests/test_case_attribution.py`` is what names the site.
    """
    if UNATTRIBUTED.observe(stage, forgotten=current_case() is None):
        logger.warning(
            "stage %s: a judge call was made with no case set; wrap the stage's "
            "coroutine in with_case(case_id, ...). Further unattributed %s calls "
            "are counted, not logged.",
            stage, stage,
        )
    if UNDECLARED_DEADLINES.observe(stage, forgotten=not current_deadline().declared):
        logger.warning(
            "stage %s: a judge call was made under no declared outer deadline; "
            "run main() under without_deadline(...) at the entry point, or impose "
            "the deadline with with_deadline(seconds, ...). "
            "Further undeclared %s calls are counted, not logged.",
            stage, stage,
        )
    try:
        response = await llm_call(
            runnable,
            prompt,
            model_params=model_params,
            stage=stage,
            metadata=metadata,
        )
    except LlmResponseError as exc:
        raise _as_judge_error(exc, stage=stage) from None
    return StageResponse(
        value=response.value, cost=response.cost, calls=response.calls
    )


def _as_judge_error(exc: LlmResponseError, *, stage: str) -> JudgeResponseError:
    """
    The shared failure, re-worded as a case that was not judged.

    One function rather than two raise sites, because the two paths into it —
    :func:`require_response` and :func:`stage_call` — must not drift into
    saying different things about the same event. ``exc.call`` is carried
    across unchanged: the price and the generation id of a failed call are the
    facts this whole error type exists to stop being dropped.
    """
    return JudgeResponseError(
        f"stage {stage}: {exc} The case was not judged; it must not be "
        f"recorded as one that was.",
        call=exc.call,
    )
