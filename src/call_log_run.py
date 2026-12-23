"""
The entry points' import of the call log's seam, :mod:`src.call_log.run`.
"""
from src.call_log.run import call_log_run, call_log_run_sync

__all__ = ["call_log_run", "call_log_run_sync"]
