"""
``ComplianceAgent.get_system_info()`` reads the generator's model name (#456).

**One test, on purpose.** The agent is product code and stays untested beyond
the defect that was found in it: ``get_system_info()`` read
``self.generator.model``, an attribute ``Generator`` has never had, so every
call raised ``AttributeError``. Nothing in ``src/``, ``scripts/`` or ``tests/``
called the method, which is why nothing had hit it.

The agent is built through ``__new__`` so its constructor does not open a
Qdrant client, and the generator through its own constructor with
``build_structured_llm`` replaced at the generator's reference, so
``model_name`` is set by the code that sets it in production and nothing here
reaches ``ai_common`` or a model.
"""
from types import SimpleNamespace

from src.clause_and_effect.agents.compliance_agent import ComplianceAgent
from src.clause_and_effect.generators import generator as generator_module


class FakeVectorDatabase:
    def __init__(self):
        self.embedding_generator = SimpleNamespace(model="fake-embedding-model")

    def get_collection_info(self):
        return {"points_count": 3}


def test_system_info_reports_the_generator_model_name(monkeypatch):
    monkeypatch.setattr(generator_module, "build_structured_llm", lambda model_params, schema: object())

    agent = ComplianceAgent.__new__(ComplianceAgent)
    agent.vector_db = FakeVectorDatabase()
    agent.generator = generator_module.Generator(model_params={"model": "fake-model"})

    assert agent.get_system_info() == {
        "vector_db": {"points_count": 3},
        "generator_model": "fake-model",
        "embedding_model": "fake-embedding-model",
        "status": "ready",
    }
