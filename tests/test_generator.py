"""
The product path's one wrapping assertion (#434).

**One test, on purpose.** The generator is product code, and per the asymmetry
of standards (``docs/evaluation-plan.md`` §1) it stays untested beyond the one
property the call log depends on: each answer is exactly one model call, made
through :func:`~src.llm.call.llm_call_sync` with ``stage='generate'``. A second
call would be a billed generation the log records as a call that should not
exist; a bypass would be an attempt row with a null ``call_id``.

The builder and the wrapper are replaced at the generator's own references, so
nothing here imports ``ai_common`` or reaches a model.
"""
from types import SimpleNamespace

from src.clause_and_effect.generators import generator as generator_module

MODEL_PARAMS = {"model": "deepseek-v4-flash-0731", "structured_output": "function_calling"}

SCORED_POINTS = [
    {
        "text": "This Regulation applies to the processing of personal data …",
        "score": 0.91,
        "metadata": {"regulation": "GDPR", "article_number": "2", "article_title": "Material scope"},
    },
]


def test_an_answer_is_one_wrapped_call_with_stage_generate(monkeypatch):
    built = object()
    wrapped = []

    def fake_build(model_params, schema):
        return built

    def fake_llm_call_sync(runnable, prompt, *, model_params, stage=None, metadata=None):
        wrapped.append(SimpleNamespace(runnable=runnable, model_params=model_params, stage=stage))
        answer = SimpleNamespace(answer_text="It applies to …", citations=["GDPR Article 2"])
        return SimpleNamespace(value=answer, cost=None, calls=())

    monkeypatch.setattr(generator_module, "build_structured_llm", fake_build)
    monkeypatch.setattr(generator_module, "llm_call_sync", fake_llm_call_sync)

    output = generator_module.Generator(model_params=MODEL_PARAMS).generate(
        question="What does the Regulation apply to?", scored_points=SCORED_POINTS,
    )

    assert len(wrapped) == 1
    assert wrapped[0].stage == "generate"
    assert wrapped[0].runnable is built
    assert wrapped[0].model_params is MODEL_PARAMS
    assert output == {
        "answer": "It applies to …",
        "citations": ["GDPR Article 2"],
        "model": "deepseek-v4-flash-0731",
    }
