"""
What the call log is read for: the acceptance reads and the pin read.

- ``reads.py`` — the seven descriptive acceptance reads (#429).
- ``pin_read.py`` — the pin read and the reads that share its case resolution
  (#430).
- ``queries.py`` — ``AsyncLogAnalysis`` and ``SyncLogAnalysis``, one method per
  read, through the log's public ``read``.

**The dependency runs one way only.** This package imports ``src.call_log``, and
nothing of the log imports it or ``src.eval``: the log is to move to
``ai-common`` and the analysis stays here (#587).
``tests/test_log_boundary.py`` holds that.

Exports nothing, so importing one module does not load the others.
"""
