"""
The app attribution this project's OpenRouter requests carry (#25).

``ChatOpenRouter`` sends ``app_url`` / ``app_title`` as the ``HTTP-Referer`` /
``X-Title`` headers, and OpenRouter's dashboard attributes the spend to them.
Left unset they default to ``https://docs.langchain.com`` and ``LangChain``,
which every request this project made carried until #25 — the 2026-09-05 eval
reports show them on the wire on calls that sent no header of ours. Nobody had
chosen them; they arrived with the library.

**Written down here once, and passed explicitly at every** ``get_llm`` **call
site** in the repository outside ``tests/`` and the probes below —
``tests/test_openrouter_attribution.py`` holds the list of files that import
or name ``get_llm`` and fails on a new one, on any reference to it that is not
such a call, and on an import that renames it. It holds the routes to
OpenRouter that bypass ``get_llm`` to a list as well. What neither can read
is stated there. They reach the client as ``get_llm``'s ``app_url`` /
``app_title`` parameters (ai-common #34); every provider but OpenRouter ignores
them, so a site passes them without knowing which provider it builds.

**Not** ``scripts/probe_*.py``. Each probe is a dated measurement, and changing
what it sends would change what it measured. ``probe_three_shape_pool.py``
calls ``get_llm`` directly and still sends LangChain's values. A probe that
builds through ``build_structured_llm`` sends these, and has done so since #25,
so a re-run of one is not wire-identical to its dated report.

**The rejected route: the environment.** ``langchain_openrouter`` reads its
defaults from ``OPENROUTER_APP_URL`` / ``OPENROUTER_APP_TITLE``, and that needs
no ``ai_common`` change. But ``.env`` never reaches ``os.environ`` here —
:mod:`src.config` loads it into a pydantic ``Settings`` and exports nothing — so
putting the keys in ``.env`` would do nothing at all. Making it work would mean
code that writes ``os.environ`` process-wide: a hidden default behind every
OpenRouter model in the process, which is how the LangChain values got there.

**The trade.** An explicit constructor argument beats those variables, so an
``OPENROUTER_APP_*`` set in a shell no longer changes these requests. Changing
the attribution means changing this file.

**Not** the socket patch (:mod:`src.call_log.capture.socket_patch`), though it
touches the same requests: it writes only ``X-OpenRouter-Metadata``, and a
header riding along there unannounced would repeat how these two arrived.

Imports nothing, like :mod:`src.llm.channels`, so a call site pays nothing for
it.
"""

APP_TITLE = "clause-and-effect"
APP_URL = "https://github.com/bgunyel/clause-and-effect"
