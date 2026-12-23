"""
The LLM call log: where every model call, and every upstream attempt it made,
is recorded.

Designed in :doc:`docs/design/llm-call-log.md`. The package sits directly under
``src/`` rather than inside ``clause_and_effect/`` or ``eval/`` because it spans
both: the product path and the judge path make model calls, and both are logged.

**It knows nothing of the repository around it** (#588). It is to move to
``ai-common``, where other projects use it, so it imports nothing under ``src/``
but itself and counts no path from its own files; ``tests/test_log_boundary.py``
holds both. What it needs, the application registers (:mod:`src.call_log.settings`),
which here is :mod:`src.call_log_run`. ``src/config.py`` declares ``DB_URL`` and
knows nothing about this package either: importing it there would put SQLAlchemy
on the path of all eight modules that import ``config``, against a contract that
module's docstring states.

=================  =========================================================
module             holds
=================  =========================================================
``settings``       what the application registers
``run``            the entry-point seam
``call``           ``llm_call`` / ``llm_call_sync`` — invoke, time, log,
                   unwrap; ``CallRecord``, ``LlmResponse``, ``sum_costs``
``capture/``       the write side: contexts, recorder, response readers, the
                   socket patch
``engine``         the two engines, the gate, the redactor
``models/``        the three tables
``repos/``         the only place rows enter, and the public ``read``
``sweep``          the enrichment sweep
=================  =========================================================

This file exports nothing. ``settings``, ``run`` and ``call`` are cheap to import;
the rest costs SQLAlchemy, and only code that uses the log should pay it.
"""