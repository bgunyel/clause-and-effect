"""A dev-log entry's heading does not contradict the file name it lives under (#162).

Renaming an entry was once a manual act in three parts, and the fourth time it
was done it dropped the heading: `devlog_2026-09-17_session-5.md` opened
`# 2026-09-17 · session 2 — …`, another entry's label, and nothing read an
entry's first line against its name.

Until #529 this was GH-162 in the hook suite under `.claude/hooks/checks/`.
The suite moved to agent-guards (its migration step 2), where it reads frozen
copies of this repository's documents. Nothing read the live entries here any
more, and an entry a person writes or renames passes no guard at all, so the
check is back as a test of this repository (#530). It is a port of
`r162_judge` at `clause-and-effect--v0.1.0`, judgement for judgement: the
fixture tables below are GH-162's, with the reports it asserted, copied whole.

THE RULE, per entry, in the order `judge` asks it; the first failure is the
one reported:

- the name is `devlog_<YYYY-MM-DD>_<session>.md`, <session> not empty;
- it is a file that can be read;
- its first line opens with `# `;
- the first `YYYY-MM-DD` that line carries is the file's date;
- a session named in the heading is the file's. It is read in three places:
  before the date, less a `Devlog` title; after the date, less its time and
  zone, up to the first ` — `; and, only when neither of those names one, after
  that dash, as the first word, or `session` and the word after it, unless it
  opens with `#`, a `#<n>` followed by ` — ` or ` · ` being passed over first.

A heading that names no session is not held to one: the entries written under
#157's convention open `# <date> <time> +03 — #<n>: …` and are history.

Sessions are compared by KEY: letters and digits, lowercased, less a leading
`session` with something after it. Equality, not containment, so
`session 60` on `session-6` contradicts. This is the Edit guard's
`session_key` (agent-guards' `append-only-docs-edit.sh`), copied. GH-162 held
its copy to the guard's body line for line; the guard no longer lives here, so
this copy is held by the fixture rows alone. Letters outside ASCII are dropped
from the key, as the guard does under the `C` locale.

WHAT IT DOES NOT SEE, named in GH-162 and unchanged: only an entry file's
first line is read, so an entry appended after the first is not; a summary
opened by a word, where nothing before the dash named a session, reads that
word as a session (`— WIP` names `WIP`); a session after a `#<n>` joined by
anything but ` — ` or ` · ` is not read; a title before the date other than the
three spellings of `Devlog` reads as a session.

The directory is read from `.claude/agent-guards.json`, the folder of kind
`dev-log`, so the test follows the folder the guards protect.
"""

import json
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG = PROJECT_ROOT / ".claude" / "agent-guards.json"

NAME_RE = re.compile(r"devlog_([0-9]{4}-[0-9]{2}-[0-9]{2})_(.+)[.]md")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TIME_RE = re.compile(r"[ T][0-9]{2}:[0-9]{2}(:[0-9]{2})?")
ZONE_RE = re.compile(r"( ?(Z|UTC|[+-][0-9]{2}(:?[0-9]{2})?))([ \t\n\r\f\v]|$)")
ISSUE_RE = re.compile(r"[ \t\n\r\f\v]*(#[0-9]+ (—|·) )(.*)", re.DOTALL)
DASH = " — "

NAMES_ITS_SESSION = "names its session"
NAMES_NO_SESSION = "names no session"


def key(text: str) -> str:
    """The guard's `session_key`: letters and digits, lowercased, less a leading `session`."""
    s = re.sub(r"[^A-Za-z0-9]", "", text).lower()
    if s.startswith("session") and len(s) > len("session"):
        s = s[len("session"):]
    return s


def judge(path: Path) -> str:
    """`names its session`, `names no session`, or what is wrong with the entry."""
    match = NAME_RE.fullmatch(path.name)
    if not match:
        return "its name is not devlog_<date>_<session>.md"
    date, session = match.groups()
    try:
        if not path.is_file():
            raise OSError
        data = path.read_bytes()
    except OSError:
        return "it is not a readable file"
    first = data.split(b"\n", 1)[0].decode("utf-8", errors="replace")
    first = first.removesuffix("\r")
    if not first.startswith("# "):
        return "its first line is not a heading"
    found = DATE_RE.search(first)
    if not found:
        return "its heading carries no date"
    if found.group(0) != date:
        return f"its heading is dated {found.group(0)}, and its name {date}"

    before_date, _, label = first.partition(date)
    title = key(key(before_date[2:]).removeprefix("devlog"))
    if title and title != key(session):
        return f"its heading names |{before_date}| before its date, and its name {session}"

    if m := TIME_RE.match(label):
        label = label[m.end():]
    if m := ZONE_RE.match(label):
        label = label[m.end(1):]
    rest = ""
    if DASH in label:
        label, _, rest = label.partition(DASH)
    named = label
    if not title and not key(label):
        lead = ""
        if m := ISSUE_RE.fullmatch(rest):
            lead, rest = m.group(1), m.group(3)
        words = [w for w in re.split(r"[ \t\n]+", rest) if w]
        w1 = words[0] if words else ""
        if not w1.startswith("#"):
            if key(w1) == "session" and len(words) > 1:
                w1 = f"{w1} {words[1]}"
            named = w1
            label = f"{DASH}{lead}{w1}"

    if not key(named):
        return NAMES_ITS_SESSION if title else NAMES_NO_SESSION
    if key(named) == key(session):
        return NAMES_ITS_SESSION
    return f"its heading names |{label}|, and its name {session}"


def report(directory: Path) -> dict[str, str]:
    """A judgement for every name in the directory but README.md, dotfiles and subdirectories included."""
    return {p.name: judge(p) for p in sorted(directory.iterdir(), key=lambda p: p.name)
            if p.name != "README.md"}


def dev_log_dir() -> Path:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    folders = [f["path"] for f in config.get("protected_folders", []) if f.get("kind") == "dev-log"]
    assert len(folders) == 1, (
        f"{CONFIG.relative_to(PROJECT_ROOT)} declares {len(folders)} folders of kind dev-log; "
        "this test reads exactly one"
    )
    return PROJECT_ROOT / folders[0]


def _entry(directory: Path, name: str, first_line: str) -> None:
    (directory / name).write_bytes(f"{first_line}\n\nBody.\n".encode())


# --- the key -------------------------------------------------------------------

def test_the_key_is_the_guards_session_key():
    assert key("session-5") == "5"
    assert key("session-dev-issue-117") == "devissue117"
    assert key("dev-issue-141") == "devissue141"
    assert key(" · Session `clause-and-effect-37`") == "clauseandeffect37"
    assert key("session") == "session"
    assert key("dév-agent") == key("dāv-agent") == "dvagent"


# --- the shapes that agree ---------------------------------------------------------

AGREE = [
    ("devlog_2026-08-01_session-1.md", "# Devlog — 2026-08-01 · session 1"),
    ("devlog_2026-08-10_session-2.md", "# 2026-08-10 · session 2"),
    ("devlog_2026-09-17_session-5.md", "# 2026-09-17 · session 5 — #128: a continued heredoc opener"),
    ("devlog_2026-09-17_dev-issue-141.md", "# 2026-09-17 21:53 · dev-issue-141 — #141: which requirements"),
    ("devlog_2026-09-17_session-dev-issue-117.md", "# 2026-09-17 · session dev-issue-117 — #117: a word recognised by name"),
    ("devlog_2026-09-20_clause-and-effect-37.md", "# 2026-09-20 17:22 +03 · session `clause-and-effect-37` — #118: an option"),
    ("devlog_2026-09-20_dev-agent-130.md", "# Dev log — 2026-09-20, session `dev-agent-130`"),
    ("devlog_2026-09-24_dev-agent-205.md", "# 2026-09-24 18:55 +03 — #205: new `GH-` entries declared"),
    ("devlog_2026-09-23_dev-agent-204.md", "# Dev-log — 2026-09-23 — dev-agent-204"),
    ("devlog_2026-09-17_session-8.md", "# Session 8 — 2026-09-17 — the follow-up review"),
    ("devlog_2026-09-18_session-8.md", "# Session 8 — 2026-09-18 — follow-up"),
    ("devlog_2026-09-17_session-3.md", "# Devlog session 3 — 2026-09-17"),
    ("devlog_2026-09-29_dev-agent-164.md", "# 2026-09-29 06:55:12 +03 · dev-agent-164 — a time with seconds"),
    ("devlog_2026-09-29_dev-agent-163.md", "# 2026-09-29 06:55 +0300 · dev-agent-163 — an offset of four digits"),
    ("devlog_2026-09-25_dev-agent-207.md", "# 2026-09-25 14:09 +0300 — #205: an offset of four digits, and no session"),
    ("devlog_2026-09-25_dev-agent-215.md", "# 2026-09-25T15:30:00+03:00 — #205: a time after a T, and no session"),
    ("devlog_2026-09-26_dev-agent-216.md", "# 2026-09-26 15:30Z · dev-agent-216 — a zone of Z"),
    ("devlog_2026-09-26_dev-agent-217.md", "# 2026-09-26 15:30 UTC · dev-agent-217 — a zone of UTC"),
    ("devlog_2026-09-26_dev-agent-218.md", "# 2026-09-26 · dev-agent-218 — written with CRLF\r"),
    ("devlog_2026-09-26_session-2.md", "# 2026-09-26 · session 2 — a correction to session 1"),
    ("devlog_2026-09-26_zulu-1.md", "# 2026-09-26 15:30 Zulu-1 — a session whose name opens as a zone does"),
    ("devlog_2026-09-26_dev-agent-219.md", "# 2026-09-26 18:55 +03 — #205 · dev-agent-219: the session after the issue"),
    ("devlog_2026-09-26_dev-agent-220.md", "# 2026-09-26 18:55 +03 — #205, session dev-agent-999"),
]

AGREE_REPORT = {
    "devlog_2026-08-01_session-1.md": NAMES_ITS_SESSION,
    "devlog_2026-08-10_session-2.md": NAMES_ITS_SESSION,
    "devlog_2026-09-17_dev-issue-141.md": NAMES_ITS_SESSION,
    "devlog_2026-09-17_session-3.md": NAMES_ITS_SESSION,
    "devlog_2026-09-17_session-5.md": NAMES_ITS_SESSION,
    "devlog_2026-09-17_session-8.md": NAMES_ITS_SESSION,
    "devlog_2026-09-17_session-dev-issue-117.md": NAMES_ITS_SESSION,
    "devlog_2026-09-18_session-8.md": NAMES_ITS_SESSION,
    "devlog_2026-09-20_clause-and-effect-37.md": NAMES_ITS_SESSION,
    "devlog_2026-09-20_dev-agent-130.md": NAMES_ITS_SESSION,
    "devlog_2026-09-23_dev-agent-204.md": NAMES_ITS_SESSION,
    "devlog_2026-09-24_dev-agent-205.md": NAMES_NO_SESSION,
    "devlog_2026-09-25_dev-agent-207.md": NAMES_NO_SESSION,
    "devlog_2026-09-25_dev-agent-215.md": NAMES_NO_SESSION,
    "devlog_2026-09-26_dev-agent-216.md": NAMES_ITS_SESSION,
    "devlog_2026-09-26_dev-agent-217.md": NAMES_ITS_SESSION,
    "devlog_2026-09-26_dev-agent-218.md": NAMES_ITS_SESSION,
    "devlog_2026-09-26_dev-agent-219.md": NAMES_ITS_SESSION,
    "devlog_2026-09-26_dev-agent-220.md": NAMES_NO_SESSION,
    "devlog_2026-09-26_session-2.md": NAMES_ITS_SESSION,
    "devlog_2026-09-26_zulu-1.md": NAMES_ITS_SESSION,
    "devlog_2026-09-27_dev-agent-110.md": NAMES_ITS_SESSION,
    "devlog_2026-09-29_dev-agent-163.md": NAMES_ITS_SESSION,
    "devlog_2026-09-29_dev-agent-164.md": NAMES_ITS_SESSION,
}


def _agreeing_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "agree"
    directory.mkdir()
    for name, first_line in AGREE:
        _entry(directory, name, first_line)
    # An entry appended to: only its first heading is read.
    (directory / "devlog_2026-09-27_dev-agent-110.md").write_text(
        "# 2026-09-27 · dev-agent-110 — #110: the runbook\n\nBody.\n\n"
        "# 2026-09-28 · dev-agent-111 — the second entry, appended\n\nMore.\n",
        encoding="utf-8",
    )
    (directory / "README.md").write_text("# Dev Log\n\nNo entry.\n", encoding="utf-8")
    return directory


def test_every_shape_an_entry_is_written_in_agrees_and_readme_is_not_an_entry(tmp_path):
    assert report(_agreeing_dir(tmp_path)) == AGREE_REPORT


def test_an_entry_added_is_an_entry_asked(tmp_path):
    directory = _agreeing_dir(tmp_path)
    _entry(directory, "devlog_2026-09-29_dev-agent-162.md", "# 2026-09-29 · dev-agent-161 — #162")
    assert report(directory) == {
        **AGREE_REPORT,
        "devlog_2026-09-29_dev-agent-162.md":
            "its heading names | · dev-agent-161|, and its name dev-agent-162",
    }


# --- the shapes that contradict ----------------------------------------------------

CONTRADICT = [
    ("devlog_2026-09-17_session-5.md", "# 2026-09-17 · session 2 — #128: a continued heredoc opener"),
    ("devlog_2026-09-17_session-6.md", "# 2026-09-17 · session 60 — #133: a refused retarget"),
    ("devlog_2026-08-01_session-1.md", "# Devlog — 2026-08-01 · session 2"),
    ("devlog_2026-08-10_session-2.md", "# 2026-08-10 · session 1"),
    ("devlog_2026-09-17_dev-issue-141.md", "# 2026-09-17 21:53 · dev-issue-142 — #141: which requirements"),
    ("devlog_2026-09-20_clause-and-effect-37.md", "# 2026-09-20 17:22 +03 · session `clause-and-effect-38` — #118: an option"),
    ("devlog_2026-09-20_dev-agent-130.md", "# Dev log — 2026-09-20, session `dev-agent-131`"),
    ("devlog_2026-09-24_dev-agent-205.md", "# 2026-09-24 18:55 +03 – #205: new `GH-` entries declared"),
    ("devlog_2026-09-23_dev-agent-9.md", "# Dev-log — 2026-09-23 — dev-agent-204"),
    ("devlog_2026-09-17_session-8.md", "# Session 2 — 2026-09-17 · session 8 — the follow-up review"),
    ("devlog_2026-09-17_session-9.md", "# Notes — 2026-09-17 · session 9 — the follow-up review"),
    ("devlog_2026-09-25_dev-agent-207.md", "# 2026-09-25 14:09 +03 — WIP"),
    ("devlog_2026-09-18_session-1.md", "# 2026-09-17 · session 1 — the follow-up review"),
    ("devlog_2026-09-18_session-2.md", "# session 2 — the follow-up review"),
    ("devlog_2026-09-18_session-3.md", "2026-09-18 · session 3 — the follow-up review"),
    ("devlog_2026-09-18.md", "# 2026-09-18 · session 1"),
    ("notes_2026-09-18_session-1.md", "# 2026-09-18 · session 1"),
    (".devlog_2026-09-18_session-1.md", "# 2026-09-18 · session 1"),
    ("devlog_2026-09-23_dev-agent-210.md", "# Dev-log — 2026-09-23 — session dev-agent-999"),
    ("devlog_2026-09-24_dev-agent-211.md", "# 2026-09-24 18:55 +03 — dev-agent-999 — #205: new entries"),
    ("devlog_2026-09-19_session-5.md", "# 2026-09-19 — session 2 — #128: a continued heredoc opener"),
    ("devlog_2026-09-20_dev-agent-212.md", "# Dev log — 2026-09-20 — session `dev-agent-999`"),
    ("devlog_2026-09-23_dev-agent-213.md", "# Dev-log — 2026-09-23 — dev-agent-999 "),
    ("devlog_2026-09-23_dev-agent-214.md", "# Dev-log — 2026-09-23 — dev-agent-999\r"),
    ("devlog_2026-09-23_dev-agent-215.md", "# Dev-log — 2026-09-23 — dev-agent-999 (continued)"),
    ("devlog_2026-09-25_dev-agent-216.md", "# 2026-09-25 14:09 +03 — the check-hooks summary"),
    ("devlog_2026-09-19_session-6.md", "# Devlog session 7 — 2026-09-19"),
    ("devlog_2026-09-19_session-8.md", "# 2026-09-19 21:53 +03 — #128 — session 2"),
    ("devlog_2026-09-24_dev-agent-220.md", "# 2026-09-24 18:55 +03 — #205 — dev-agent-999: new entries"),
    ("devlog_2026-09-24_dev-agent-221.md", "# 2026-09-24 18:55 +03 — #205 · dev-agent-999: new entries"),
]

CONTRADICT_REPORT = {
    ".devlog_2026-09-18_session-1.md": "its name is not devlog_<date>_<session>.md",
    "devlog_2026-08-01_session-1.md": "its heading names | · session 2|, and its name session-1",
    "devlog_2026-08-10_session-2.md": "its heading names | · session 1|, and its name session-2",
    "devlog_2026-09-17_dev-issue-141.md": "its heading names | · dev-issue-142|, and its name dev-issue-141",
    "devlog_2026-09-17_session-5.md": "its heading names | · session 2|, and its name session-5",
    "devlog_2026-09-17_session-6.md": "its heading names | · session 60|, and its name session-6",
    "devlog_2026-09-17_session-7.md": "it is not a readable file",
    "devlog_2026-09-17_session-8.md": "its heading names |# Session 2 — | before its date, and its name session-8",
    "devlog_2026-09-17_session-9.md": "its heading names |# Notes — | before its date, and its name session-9",
    "devlog_2026-09-18.md": "its name is not devlog_<date>_<session>.md",
    "devlog_2026-09-18_session-1.md": "its heading is dated 2026-09-17, and its name 2026-09-18",
    "devlog_2026-09-18_session-2.md": "its heading carries no date",
    "devlog_2026-09-18_session-3.md": "its first line is not a heading",
    "devlog_2026-09-18_session-4.md": "its first line is not a heading",
    "devlog_2026-09-19_session-5.md": "its heading names | — session 2|, and its name session-5",
    "devlog_2026-09-19_session-6.md": "its heading names |# Devlog session 7 — | before its date, and its name session-6",
    "devlog_2026-09-19_session-8.md": "its heading names | — #128 — session 2|, and its name session-8",
    "devlog_2026-09-20_clause-and-effect-37.md": "its heading names | · session `clause-and-effect-38`|, and its name clause-and-effect-37",
    "devlog_2026-09-20_dev-agent-130.md": "its heading names |, session `dev-agent-131`|, and its name dev-agent-130",
    "devlog_2026-09-20_dev-agent-212.md": "its heading names | — session `dev-agent-999`|, and its name dev-agent-212",
    "devlog_2026-09-23_dev-agent-210.md": "its heading names | — session dev-agent-999|, and its name dev-agent-210",
    "devlog_2026-09-23_dev-agent-213.md": "its heading names | — dev-agent-999|, and its name dev-agent-213",
    "devlog_2026-09-23_dev-agent-214.md": "its heading names | — dev-agent-999|, and its name dev-agent-214",
    "devlog_2026-09-23_dev-agent-215.md": "its heading names | — dev-agent-999|, and its name dev-agent-215",
    "devlog_2026-09-23_dev-agent-9.md": "its heading names | — dev-agent-204|, and its name dev-agent-9",
    "devlog_2026-09-24_dev-agent-205.md": "its heading names | – #205: new `GH-` entries declared|, and its name dev-agent-205",
    "devlog_2026-09-24_dev-agent-211.md": "its heading names | — dev-agent-999|, and its name dev-agent-211",
    "devlog_2026-09-24_dev-agent-220.md": "its heading names | — #205 — dev-agent-999:|, and its name dev-agent-220",
    "devlog_2026-09-24_dev-agent-221.md": "its heading names | — #205 · dev-agent-999:|, and its name dev-agent-221",
    "devlog_2026-09-25_dev-agent-207.md": "its heading names | — WIP|, and its name dev-agent-207",
    "devlog_2026-09-25_dev-agent-216.md": "its heading names | — the|, and its name dev-agent-216",
    "notes_2026-09-18_session-1.md": "its name is not devlog_<date>_<session>.md",
}


def test_a_moved_session_a_moved_date_a_named_trade_and_a_non_entry_are_each_refused(tmp_path):
    directory = tmp_path / "contradict"
    directory.mkdir()
    (directory / "devlog_2026-09-17_session-7.md").mkdir()
    (directory / "devlog_2026-09-18_session-4.md").write_bytes(b"")
    for name, first_line in CONTRADICT:
        _entry(directory, name, first_line)
    assert report(directory) == CONTRADICT_REPORT


# --- the real directory ------------------------------------------------------------

def test_every_real_dev_log_entry_agrees_with_its_file_name():
    directory = dev_log_dir()
    judged = report(directory)
    # A read that found nothing, or not the entry #162 was filed against,
    # would pass while asking nothing.
    assert "devlog_2026-09-17_session-5.md" in judged, f"{directory} was not read"
    held = {p.name for p in directory.iterdir()} - {"README.md"}
    assert set(judged) == held
    wrong = {name: said for name, said in judged.items()
             if said not in (NAMES_ITS_SESSION, NAMES_NO_SESSION)}
    assert not wrong, (
        "dev-log entries whose heading contradicts the file name (#162). An entry "
        "exists from its first write, so an agent cannot rename it: a person settles "
        "each one.\n" + "\n".join(f"  {name}: {said}" for name, said in wrong.items())
    )


def test_the_dev_log_readme_names_this_test_as_where_the_rule_is_checked():
    readme = (dev_log_dir() / "README.md").read_text(encoding="utf-8")
    assert "`tests/test_dev_log_entries.py`" in readme
    assert "check-hooks.sh" not in readme
