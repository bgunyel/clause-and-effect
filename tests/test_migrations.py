"""
Unit tests for the Alembic setup, run without Alembic and without a database.

**These tests parse the migration as text.** Nothing here imports ``alembic`` —
it lives in the ``migrations`` dependency group, which ``make test`` does not
install, and putting it in the test group to satisfy a test would put a schema
tool in the environment for the sake of the thing that checks the schema tool.
Nothing here connects either, for the reason ``test_db_engine`` gives at greater
length: a suite that reaches the log corrupts the record it exists to verify.

What is left after those two exclusions is still the check that matters most
often. **The real verification of a migration is `upgrade head` followed by an
autogenerate that comes back empty**, and that needs a live database, a network
and about twenty seconds — so it is a thing someone does deliberately, and
therefore a thing someone can forget. The classic Alembic defect is not a broken
migration; it is a column added to a model by an edit that never generated one.
That defect is visible in the *text* of the two files, and these tests compare
them: every table, every column and every index in ``Base.metadata`` must appear
in the migration chain, and the reverse.

**The chain is folded, and the fold refuses what it does not understand.** The
first version of this file folded ``create_table`` alone and failed outright at
a second revision, on the ground that folding ``add_column`` and
``alter_column`` meant reimplementing Alembic. #428 needed the comparison to
survive its revision, so the fold now understands the six operations a column
revision uses — and an ``upgrade()`` carrying any other ``op.*`` fails it rather
than being skipped, which keeps that first version's point: a skipped check
reads exactly like a passed one.

The map's revision (``6c0e1d2a9b47``) is also pinned against literals. Each
column it adds is pinned as its whole ``sa.Column(...)`` call, so type
arguments, server default and nullability are all read. So are
``routing_chain``'s ``USING`` cast in both directions and the pending-enrichment
index's predicate, which must be unchanged. Those literals come from the
tickets, not from the models, so a column dropped from the revision and the
models together still goes red. Every index is also compared between model and
migration on table, key columns, uniqueness, predicate and any other option,
which the name comparison alone never did, and pinned against literals, so the
two cannot agree on a wrong one.

Three things this cannot see, all of which are the live check's job:

- **Model against migration types.** ``sa.String()`` in the migration against
  ``String`` in the model is compared by column *name* only. For the map's
  columns each side is pinned to a literal of its own, here and in
  ``test_db_models.py``, so they agree only through the two literals.
- **Server defaults**, which Alembic does not compare either — see
  ``migrations/env.py`` for why that is deliberate there — outside the map's
  revision.
- **The database.** A migration that is a perfect description of the models and
  was never applied passes every test in this file.
"""
import ast
import configparser
from pathlib import Path

import pytest
from sqlalchemy import Column
from sqlalchemy.sql import ClauseElement

from src.call_log.models import Base

REPO_ROOT = Path(__file__).resolve().parent.parent
ALEMBIC_INI = REPO_ROOT / "alembic.ini"

# Written out rather than read from alembic.ini, so that a test asserting the
# ini points at the migration directory is not asking the ini where the
# migration directory is.
MIGRATIONS_DIR = REPO_ROOT / "migrations"
VERSIONS_DIR = MIGRATIONS_DIR / "versions"


def _version_files() -> list[Path]:
    return sorted(p for p in VERSIONS_DIR.glob("*.py") if p.name != "__init__.py")


def _module(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _assignment(module: ast.Module, name: str):
    """The value of a module-level ``name = ...``, or ``KeyError``."""
    for node in module.body:
        targets = (
            [node.target] if isinstance(node, ast.AnnAssign) else
            node.targets if isinstance(node, ast.Assign) else []
        )
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                return ast.literal_eval(node.value)
    raise KeyError(f"{name} is not assigned at module level")


def _op_calls(module: ast.Module, function: str) -> list[ast.Call]:
    """Every ``op.<something>(...)`` call inside ``function``."""
    for node in module.body:
        if isinstance(node, ast.FunctionDef) and node.name == function:
            return [
                child
                for child in ast.walk(node)
                if isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and isinstance(child.func.value, ast.Name)
                and child.func.value.id == "op"
            ]
    raise KeyError(f"{function}() is not defined")


def _name_argument(node: ast.expr) -> str:
    """
    The string in ``'ix_thing'`` or in ``op.f('ix_thing')``.

    Alembic wraps names that came from the naming convention in ``op.f`` to mark
    them as already-final, and writes explicitly-named ones bare. Both forms
    appear in the same migration.
    """
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.args[0].value
    raise AssertionError(f"unreadable name argument: {ast.dump(node)}")


def _chain() -> list[Path]:
    """
    The version files in the order ``upgrade head`` applies them.

    Walked from the root through ``down_revision`` rather than sorted by file
    name: the names begin with a date, so the two orders agree today, and a
    fold that relied on that would silently apply a back-dated revision first.
    """
    by_parent = {}
    for path in _version_files():
        module = _module(path)
        by_parent[_assignment(module, "down_revision")] = (
            _assignment(module, "revision"), path,
        )
    ordered, parent = [], None
    while parent in by_parent:
        parent, path = by_parent[parent]
        ordered.append(path)
    assert len(ordered) == len(_version_files()), "the chain does not reach every file"
    return ordered


def _columns_of(call: ast.Call) -> list[ast.Call]:
    return [
        item for item in call.args
        if isinstance(item, ast.Call)
        and isinstance(item.func, ast.Attribute)
        and item.func.attr == "Column"
    ]


def _keyword(call: ast.Call, name: str):
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


# The operations the fold understands. Anything else in an `upgrade()` fails
# the fold rather than being skipped, for the reason the old single-migration
# fixture gave: a skipped check reads exactly like a passed one.
_FOLDED = {"create_table", "add_column", "drop_column", "alter_column",
           "create_index", "drop_index"}


def _value(node: ast.expr):
    """A keyword's value: a literal as itself, and ``sa.text('…')`` as its SQL."""
    if isinstance(node, ast.Call) and ast.unparse(node.func) == "sa.text":
        (node,) = node.args
    return ast.literal_eval(node)


def _keywords(call: ast.Call) -> dict[str, object]:
    return {keyword.arg: _value(keyword.value) for keyword in call.keywords}


def _index_declaration(call: ast.Call) -> tuple[str, list[str], bool, dict]:
    """
    ``(table, key columns, unique, {every other keyword})`` of a
    ``create_index``: all it says but the name.

    **Every keyword, not a list of the ones that matter.** ``_index_ops`` and the
    fold kept the predicate alone, so ``unique=True`` or another key column in a
    hand-written revision left every test green (#520, review round 1, G1). A
    keyword this returns and no literal expects fails the comparison.
    """
    _, table, columns = call.args
    options = _keywords(call)
    unique = options.pop("unique", False)
    return _value(table), _value(columns), unique, options


def _fold(revisions: list[list[ast.Call]]) -> tuple[dict[str, set[str]], dict[str, tuple]]:
    """
    ``({table: {columns}}, {index: declaration})`` after applying each revision's
    ``upgrade()`` calls in order.

    **A fold over six operations, not a reimplementation of Alembic.** It
    tracks table and column names and each index's declaration, because those
    are what an edit that skipped autogenerate gets wrong. Column types,
    defaults and nullability are asserted against literals for the map's
    revision only, below, and the live empty-autogenerate check is still the
    only thing that sees the database.

    **A name declared twice is refused.** Postgres refuses it at ``upgrade``,
    and here the second would overwrite or merge into the first, leaving one of
    the two unread.
    """
    tables: dict[str, set[str]] = {}
    indexes: dict[str, tuple] = {}
    for calls in revisions:
        for call in calls:
            op = call.func.attr
            if op == "f":
                # `op.f('pk_…')` marks a name as final; it is an argument to
                # another call, never an operation of its own.
                continue
            assert op in _FOLDED, f"op.{op} is not folded by this test"
            if op == "create_table":
                name = _name_argument(call.args[0])
                assert name not in tables, f"table {name} is created twice"
                tables[name] = {column.args[0].value for column in _columns_of(call)}
            elif op == "add_column":
                (column,) = _columns_of(call)
                table, name = _name_argument(call.args[0]), column.args[0].value
                assert name not in tables[table], f"column {table}.{name} is added twice"
                tables[table].add(name)
            elif op == "drop_column":
                tables[_name_argument(call.args[0])].remove(call.args[1].value)
            elif op == "alter_column":
                renamed = _keyword(call, "new_column_name")
                if renamed is not None:
                    columns = tables[_name_argument(call.args[0])]
                    columns.remove(call.args[1].value)
                    columns.add(renamed.value)
            elif op == "create_index":
                name = _name_argument(call.args[0])
                assert name not in indexes, f"index {name} is created twice"
                indexes[name] = _index_declaration(call)
            elif op == "drop_index":
                indexes.pop(_name_argument(call.args[0]))
    return tables, indexes


def _schema() -> tuple[dict[str, set[str]], dict[str, tuple]]:
    return _fold([_op_calls(_module(path), "upgrade") for path in _chain()])


def _created_tables() -> dict[str, set[str]]:
    """``{table name: {column names}}`` after every revision in the chain."""
    return _schema()[0]


def _constraint_names() -> set[str]:
    """
    The ``name=`` of every constraint declared inside an ``op.create_table``.

    Read out of the syntax tree rather than searched for in the file, and the
    difference is not fastidiousness: the first version of
    :func:`test_the_naming_convention_reached_the_migration` asserted the names
    were *in the source text*, and mutation showed it passing against a
    migration whose foreign key had been renamed — because the name it was
    looking for also appears in the migration's own docstring. An assertion a
    comment can satisfy is not an assertion about the code.
    """
    names = set()
    for path in _version_files():
        for call in _op_calls(_module(path), "upgrade"):
            if call.func.attr != "create_table":
                continue
            for item in call.args[1:]:
                if not (isinstance(item, ast.Call)
                        and isinstance(item.func, ast.Attribute)
                        and item.func.attr.endswith("Constraint")):
                    continue
                for keyword in item.keywords:
                    if keyword.arg == "name":
                        names.add(_name_argument(keyword.value))
    return names


def _created_indexes() -> set[str]:
    """The index names standing after every revision in the chain."""
    return set(_schema()[1])


# The second revision, by id. Written out so that the tests below pin *this*
# revision's contents rather than whatever the newest file happens to be.
MAP_REVISION = "6c0e1d2a9b47"


def _revision_file(revision: str) -> Path:
    (path,) = [p for p in _version_files() if _assignment(_module(p), "revision") == revision]
    return path


def _added_columns(revision: str) -> dict[tuple[str, str], ast.Call]:
    """``{(table, column): the sa.Column(...) call}`` for every ``add_column``."""
    added = {}
    for call in _op_calls(_module(_revision_file(revision)), "upgrade"):
        if call.func.attr == "add_column":
            (column,) = _columns_of(call)
            added[(_name_argument(call.args[0]), column.args[0].value)] = column
    return added


def test_alembic_ini_points_at_the_migration_directory():
    parser = configparser.ConfigParser()
    parser.read(ALEMBIC_INI)

    assert parser.get("alembic", "script_location") == "migrations"
    assert (MIGRATIONS_DIR / "env.py").is_file()
    assert (MIGRATIONS_DIR / "script.py.mako").is_file()
    # Without this, `import src.call_log.models` inside env.py fails and autogenerate
    # writes a migration dropping every table.
    assert parser.get("alembic", "prepend_sys_path") == "."


def test_alembic_ini_carries_no_connection_string():
    """
    Trap 6, in the file most likely to break it.

    ``alembic init`` writes a ``sqlalchemy.url`` line with a placeholder in it,
    and the natural way to make the command work is to paste the real URL over
    the placeholder. ``alembic.ini`` is committed and ``DB_URL`` holds a
    password. The failure is unrecoverable in the way every leaked credential
    is: it is in the history whether or not it is in the file.
    """
    parser = configparser.ConfigParser()
    parser.read(ALEMBIC_INI)

    assert not parser.has_option("alembic", "sqlalchemy.url")
    # Any URL at all, placeholder included — the placeholder is what invites the
    # paste. Comments are part of the file for this purpose.
    assert "://" not in ALEMBIC_INI.read_text(encoding="utf-8")


def test_the_revision_chain_is_single_and_unbranched():
    """
    One root, one head, no duplicates, nothing orphaned.

    Two heads is the failure that matters, and it happens without anyone doing
    anything strange: two branches each autogenerate a revision against the same
    parent, both merge, and `upgrade head` then refuses to run at all.
    """
    revisions = {}
    for path in _version_files():
        module = _module(path)
        revisions[_assignment(module, "revision")] = _assignment(
            module, "down_revision"
        )

    assert len(revisions) == len(_version_files()), "duplicate revision id"

    roots = [rev for rev, down in revisions.items() if down is None]
    assert len(roots) == 1, f"expected one root revision, found {roots}"

    parents = [down for down in revisions.values() if down is not None]
    assert len(parents) == len(set(parents)), "two revisions share a parent"
    assert set(parents) <= set(revisions), "a down_revision names no known revision"

    heads = set(revisions) - set(parents)
    assert len(heads) == 1, f"expected one head, found {sorted(heads)}"


def test_every_model_table_is_created_by_a_migration():
    assert set(_created_tables()) == set(Base.metadata.tables)


def test_every_model_column_is_created_by_a_migration():
    """
    Column-by-column, which is the check that catches the ordinary mistake:
    a column added to ``llm_log.py`` by an edit that never ran autogenerate.

    ``column.name`` and not ``column.key``. They differ for exactly one column
    in this schema — ``llm_call``'s ``metadata``, which is mapped under the
    Python name ``call_metadata`` because ``Base.metadata`` owns the attribute —
    and a comparison written against ``.key`` would report that the migration is
    missing a ``call_metadata`` column and creating a stray ``metadata`` one.
    """
    created = _created_tables()
    for name, table in Base.metadata.tables.items():
        assert created[name] == {column.name for column in table.columns}, name


def test_every_model_index_is_created_by_a_migration():
    """
    Including the partial one, whose absence would be silent: the enrichment
    sweep runs correctly without ``ix_llm_attempt_pending_enrichment`` and only
    gets slower, in proportion to a table nothing is ever deleted from.
    """
    expected = {
        index.name for table in Base.metadata.tables.values() for index in table.indexes
    }
    assert _created_indexes() == expected


def test_every_model_index_is_declared_as_its_migration_created_it():
    """
    The pair, compared. Before #428's review, the index comparison above read
    names only. The model's predicate was pinned by a substring and the
    migration's by a literal, so the two could disagree with every test green
    (round 1, G3). Before #520's review only the predicate was compared, so a
    column index made ``unique`` in the model passed too.

    The migration's side is read out of the AST, the model's is what each
    ``Index`` was declared with. ``column.index is True`` does not see
    uniqueness, which is why this reads the ``Index`` itself.

    **The key is ``index.expressions``, not ``index.columns``** (#520, review
    round 2, G2). ``columns`` holds the column under a key, so ``run_id DESC``
    and ``lower(generation_id)`` read as the plain column. A key that is not a
    column is compared as its SQL, whatever it is labelled. A clause in an
    option is compared as its SQL too, as ``_value`` reads ``sa.text``; any
    other value is left as it is.
    """
    declared = [
        (index.name, (
            table.name,
            [key.name if isinstance(key, Column) else str(key)
             for key in index.expressions],
            bool(index.unique),
            {name: str(value) if isinstance(value, ClauseElement) else value
             for name, value in index.dialect_kwargs.items()},
        ))
        for table in Base.metadata.tables.values()
        for index in table.indexes
    ]
    # A dict keeps one of two indexes sharing a name, and `table.indexes` is a
    # set, so which one depends on where the two sit in memory: one such edit
    # survived 20 runs of 20 in one checkout and failed 20 of 20 in another.
    assert len(declared) == len(dict(declared)), "two model indexes share a name"
    assert dict(declared) == _schema()[1]


def test_the_naming_convention_reached_the_migration():
    """
    Spot-checked against literals, because this is the property that had to be
    right on day one and cannot be fixed later without renaming every constraint
    in a live database.

    The names below are written out rather than derived from
    ``NAMING_CONVENTION``: a test that builds its expectation with the same
    format string the code uses agrees with the code about any convention,
    including a wrong one. Postgres's own names for these — ``llm_run_pkey``,
    ``llm_call_run_id_fkey`` — are what appears when the convention is missing,
    and they are what a later ``op.drop_constraint`` would have to quote.
    """
    assert {"pk_llm_run", "pk_llm_call", "pk_llm_attempt"} <= _constraint_names()
    assert "fk_llm_call_run_id_llm_run" in _constraint_names()
    assert "ix_llm_call_run_id" in _created_indexes()


def test_env_py_guards_every_autogenerate_it_configures():
    """
    Both ``context.configure`` calls must pass ``include_object``, and both must
    ask for type comparison.

    **This is a text check and it is worth saying so.** It cannot run
    ``env.py`` — that imports ``alembic``, which the test environment does not
    have — so it reads the syntax tree and asserts the arguments are there. It
    would not notice ``include_object`` being changed to something that lets
    everything through.

    It is here because deleting the argument is the plausible mistake and its
    consequence is not visible in the migration that causes it. Measured
    2026-08-26 against the live instance: with a table in ``public`` that this
    project does not declare, autogenerate with the guard produced an empty
    migration, and the same run without it produced
    ``op.drop_table('zz_include_object_probe')``. The database is a Supabase
    project, not a private instance — a migration that applies cleanly and
    deletes somebody else's table is the failure being guarded against.
    """
    module = _module(MIGRATIONS_DIR / "env.py")
    configures = [
        node
        for node in ast.walk(module)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "configure"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "context"
    ]
    # Offline and online. A third would want its own reason to exist.
    assert len(configures) == 2

    for call in configures:
        keywords = {kw.arg: kw.value for kw in call.keywords}
        assert "include_object" in keywords
        assert ast.literal_eval(keywords["compare_type"]) is True


def test_env_py_refuses_an_untrusted_url_before_either_mode_uses_it():
    """
    ``env.py`` takes its URL from one function, in both modes, and that function
    refuses an untrusted one before it builds it (#566). What the refusal does is
    tested in ``test_db_engine.py``; **this is a text check**, for the reason the
    test above gives.
    """
    module = _module(MIGRATIONS_DIR / "env.py")
    (migration_url,) = [
        node
        for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "_migration_url"
    ]
    body = [ast.unparse(statement) for statement in migration_url.body]
    assert body[-2:] == [
        "refuse_untrusted_url(raw)",
        "return engine_url(raw, SYNC_DRIVER)",
    ]
    calls = [
        node.func.id
        for node in ast.walk(module)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    # Offline's `url=` and online's `create_engine`, and no other way to a URL.
    assert calls.count("_migration_url") == 2
    assert calls.count("engine_url") == 1


def test_every_created_table_is_dropped_by_the_downgrade():
    """
    The half of a migration nobody runs until the day it is the only thing that
    helps. Autogenerate writes both directions; a hand-edit tends to fix one.
    """
    dropped = {
        _name_argument(call.args[0])
        for path in _version_files()
        for call in _op_calls(_module(path), "downgrade")
        if call.func.attr == "drop_table"
    }
    assert dropped == set(_created_tables())

# --------------------------------------------------------------------------
# The map's column set (#427, #428), pinned against literals
# --------------------------------------------------------------------------

# Every column the second revision adds, written out whole: name, type with its
# arguments, server default and nullability, as `ast.unparse` spells the
# `sa.Column(...)` call. Written out from #24's table, #34, #385, #387 and #15
# rather than read off the models, so that a column dropped from the revision
# *and* the models together still goes red here.
#
# **The whole call, not the type's name.** The first version compared
# `func.attr` alone, so `sa.DateTime(timezone=True)` → `sa.DateTime()` stayed
# green, and `timestamptz` → `timestamp` is a different Postgres type (#428,
# review round 1, G2). Pinning only type and nullability would still leave a
# server default added to a column that must have none unread, and the
# no-default `NOT NULL` columns rely on having none: a writer that forgets one
# has to be refused.
MAP_COLUMNS = {
    ("llm_attempt", "run_id"):
        "sa.Column('run_id', sa.Uuid(), nullable=False)",
    ("llm_attempt", "generation_id_header"):
        "sa.Column('generation_id_header', sa.String(), nullable=True)",
    ("llm_attempt", "served_provider_source"):
        "sa.Column('served_provider_source', sa.String(), nullable=True)",
    ("llm_attempt", "served_provider_alt"):
        "sa.Column('served_provider_alt', sa.String(), nullable=True)",
    ("llm_attempt", "requested_slug"):
        "sa.Column('requested_slug', sa.String(), nullable=True)",
    ("llm_attempt", "system_fingerprint"):
        "sa.Column('system_fingerprint', sa.String(), nullable=True)",
    ("llm_attempt", "endpoints"):
        "sa.Column('endpoints', postgresql.JSONB(astext_type=sa.Text()), nullable=True)",
    ("llm_attempt", "openrouter_attempt"):
        "sa.Column('openrouter_attempt', sa.SmallInteger(), nullable=True)",
    ("llm_attempt", "metadata_header"):
        "sa.Column('metadata_header', sa.String(), nullable=False)",
    ("llm_attempt", "error_type"):
        "sa.Column('error_type', sa.String(), nullable=True)",
    ("llm_attempt", "generation_record"):
        "sa.Column('generation_record', postgresql.JSONB(astext_type=sa.Text()), nullable=True)",
    ("llm_attempt", "enrichment_outcome"):
        "sa.Column('enrichment_outcome', sa.String(), nullable=True)",
    ("llm_attempt", "enrich_attempts"):
        "sa.Column('enrich_attempts', sa.Integer(), server_default=sa.text('0'), nullable=False)",
    ("llm_attempt", "last_enrich_attempt_at"):
        "sa.Column('last_enrich_attempt_at', sa.DateTime(timezone=True), nullable=True)",
    ("llm_call", "seam_matched"):
        "sa.Column('seam_matched', sa.Integer(), nullable=False)",
    ("llm_call", "outer_deadline_seconds"):
        "sa.Column('outer_deadline_seconds', sa.Float(), nullable=True)",
    ("llm_call", "outer_deadline_declared"):
        "sa.Column('outer_deadline_declared', sa.Boolean(), nullable=False)",
    ("llm_call", "request_timeouts"):
        "sa.Column('request_timeouts', postgresql.JSONB(astext_type=sa.Text()), nullable=False)",
    ("llm_run", "seam_matched"):
        "sa.Column('seam_matched', sa.Integer(), nullable=True)",
    ("llm_run", "seam_unmatched"):
        "sa.Column('seam_unmatched', sa.Integer(), nullable=True)",
}


def test_the_map_revision_adds_exactly_the_map_columns():
    assert set(_added_columns(MAP_REVISION)) == set(MAP_COLUMNS)


@pytest.mark.parametrize("key", sorted(MAP_COLUMNS), ids=lambda k: ".".join(k))
def test_each_map_column_is_the_column_its_ticket_fixed(key):
    assert ast.unparse(_added_columns(MAP_REVISION)[key]) == MAP_COLUMNS[key]


def test_enrich_attempts_defaults_to_zero_in_the_database():
    """
    `NOT NULL` with a server default, so the socket's insert need not name it
    and a row nobody has looked at reads 0 rather than being refused.
    """
    column = _added_columns(MAP_REVISION)[("llm_attempt", "enrich_attempts")]
    default = _keyword(column, "server_default")

    assert default is not None
    assert ast.unparse(default) == "sa.text('0')"


def _altered(revision: str, function: str) -> dict[tuple[str, str], ast.Call]:
    return {
        (_name_argument(call.args[0]), call.args[1].value): call
        for call in _op_calls(_module(_revision_file(revision)), function)
        if call.func.attr == "alter_column"
    }


def test_routing_chain_becomes_jsonb_with_an_explicit_cast():
    """
    `String` → JSONB (#18), and the only column the revision alters.

    **The `USING` clause is the hand edit in this revision, and the reason it is
    pinned.** Autogenerate writes the type change without one, and Postgres has
    no implicit cast from `varchar` to `jsonb`, so the bare form is refused at
    `upgrade` — on an empty table too.
    """
    altered = _altered(MAP_REVISION, "upgrade")
    assert set(altered) == {("llm_attempt", "routing_chain")}

    call = altered[("llm_attempt", "routing_chain")]
    assert ast.unparse(_keyword(call, "type_")) == "postgresql.JSONB(astext_type=sa.Text())"
    assert ast.unparse(_keyword(call, "existing_type")) == "sa.VARCHAR()"
    assert ast.literal_eval(_keyword(call, "postgresql_using")) == "routing_chain::jsonb"


def test_the_downgrade_takes_routing_chain_back_to_text():
    call = _altered(MAP_REVISION, "downgrade")[("llm_attempt", "routing_chain")]

    assert ast.unparse(_keyword(call, "type_")) == "sa.VARCHAR()"
    assert ast.literal_eval(_keyword(call, "postgresql_using")) == "routing_chain::text"


def test_the_map_revision_downgrade_drops_every_column_it_adds():
    dropped = {
        (_name_argument(call.args[0]), call.args[1].value)
        for call in _op_calls(_module(_revision_file(MAP_REVISION)), "downgrade")
        if call.func.attr == "drop_column"
    }
    assert dropped == set(MAP_COLUMNS)


def test_the_pending_enrichment_predicate_is_unchanged_by_the_map_revision():
    """
    The 60 s floor is query-only (#24): `now() - interval` is not immutable, so
    Postgres refuses it in an index predicate. So the map revision must not
    touch this index at all. What the predicate became afterwards is the
    header revision's (#467), below.
    """
    touched = {
        _name_argument(call.args[0])
        for function in ("upgrade", "downgrade")
        for call in _op_calls(_module(_revision_file(MAP_REVISION)), function)
        if call.func.attr in ("create_index", "drop_index")
    }
    assert "ix_llm_attempt_pending_enrichment" not in touched


# --------------------------------------------------------------------------
# The header id's revision (#467), pinned against literals
# --------------------------------------------------------------------------

HEADER_REVISION = "9e4a467c0d21"

# Both predicates written out, from #467's brief and from the first revision,
# never read off the model: the model's is compared with the chain's by
# `test_every_model_index_is_declared_as_its_migration_created_it`, and these
# literals are what keep the two from agreeing on a wrong one.
BODY_ID_PREDICATE = "enriched_at IS NULL AND generation_id IS NOT NULL"
HEADER_PREDICATE = (
    "enriched_at IS NULL AND (generation_id IS NOT NULL "
    "OR (generation_id IS NULL AND generation_id_header IS NOT NULL "
    "AND http_status IS NULL))"
)


def _index_ops(revision: str, function: str) -> list[tuple]:
    """
    Each index op, in order, with everything it says: ``(op, name, table, key
    columns, unique, {options})`` for a create, ``(op, name, {keywords})`` for
    a drop.
    """
    ops = []
    for call in _op_calls(_module(_revision_file(revision)), function):
        if call.func.attr == "create_index":
            said = _index_declaration(call)
        elif call.func.attr == "drop_index":
            (_,) = call.args
            said = (_keywords(call),)
        else:
            continue
        ops.append((call.func.attr, _name_argument(call.args[0]), *said))
    return ops


def _creates_the_pending_index(predicate: str) -> tuple:
    return (
        "create_index", "ix_llm_attempt_pending_enrichment",
        "llm_attempt", ["llm_server"], False, {"postgresql_where": predicate},
    )


def _drops_the_pending_index(predicate: str) -> tuple:
    return (
        "drop_index", "ix_llm_attempt_pending_enrichment",
        {"table_name": "llm_attempt", "postgresql_where": predicate},
    )


def test_the_header_revision_follows_the_map_revision():
    module = _module(_revision_file(HEADER_REVISION))
    assert _assignment(module, "down_revision") == MAP_REVISION


def test_the_header_revision_recreates_the_index_with_the_header_arm():
    """
    #467: a header-only row with no response joins the working set, so the
    index's predicate takes the same disjunction, or the query's `WHERE` would
    no longer imply it and the planner could not use it. A partial index's
    predicate cannot be altered in place, so it is dropped and created, and
    the revision does nothing else.
    """
    assert _index_ops(HEADER_REVISION, "upgrade") == [
        _drops_the_pending_index(BODY_ID_PREDICATE),
        _creates_the_pending_index(HEADER_PREDICATE),
    ]
    assert len(_op_calls(_module(_revision_file(HEADER_REVISION)), "upgrade")) == 2


def test_the_header_revision_downgrade_restores_the_body_id_predicate():
    assert _index_ops(HEADER_REVISION, "downgrade") == [
        _drops_the_pending_index(HEADER_PREDICATE),
        _creates_the_pending_index(BODY_ID_PREDICATE),
    ]
    assert len(_op_calls(_module(_revision_file(HEADER_REVISION)), "downgrade")) == 2


def test_the_index_standing_before_the_header_revision_is_the_body_id_one():
    """
    What the chain up to the map revision builds, which is what the live
    instance holds and what the header revision's downgrade must restore.
    Before #467 the fold of the whole chain was pinned to this literal; once
    the header revision joined the chain, that fold became the header
    predicate, and nothing held what ``f5c1763874f3`` created: an upgrade to
    ``6c0e1d2a9b47`` could build a different index with every test green
    (review round 2 of #514, G1, measured). The header revision's
    ``drop_index`` literal does not stand in for this: ``DROP INDEX`` never
    reads it.
    """
    chain = _chain()
    upto_map = chain[: chain.index(_revision_file(MAP_REVISION)) + 1]
    standing = _fold([_op_calls(_module(path), "upgrade") for path in upto_map])[1]
    assert standing["ix_llm_attempt_pending_enrichment"] == (
        "llm_attempt", ["llm_server"], False, {"postgresql_where": BODY_ID_PREDICATE},
    )


# --------------------------------------------------------------------------
# The header-only 200's revision (#520), pinned against literals
# --------------------------------------------------------------------------

STATUS_200_REVISION = "b7d3e1a5c942"

# Written out from #520's brief, never read off the model, for the reason
# `HEADER_PREDICATE` is.
STATUS_200_PREDICATE = (
    "enriched_at IS NULL AND (generation_id IS NOT NULL "
    "OR (generation_id IS NULL AND generation_id_header IS NOT NULL "
    "AND (http_status IS NULL OR http_status = 200)))"
)


def test_the_status_200_revision_follows_the_header_revision():
    module = _module(_revision_file(STATUS_200_REVISION))
    assert _assignment(module, "down_revision") == HEADER_REVISION


def test_the_status_200_revision_recreates_the_index_with_the_200():
    """
    #520: a header-only 200 joins the working set, so the index's predicate
    takes the same term, or the query's `WHERE` would no longer imply it. The
    index is dropped and created, and the revision does nothing else.
    """
    assert _index_ops(STATUS_200_REVISION, "upgrade") == [
        _drops_the_pending_index(HEADER_PREDICATE),
        _creates_the_pending_index(STATUS_200_PREDICATE),
    ]
    assert len(_op_calls(_module(_revision_file(STATUS_200_REVISION)), "upgrade")) == 2


def test_the_status_200_revision_downgrade_restores_the_header_predicate():
    assert _index_ops(STATUS_200_REVISION, "downgrade") == [
        _drops_the_pending_index(STATUS_200_PREDICATE),
        _creates_the_pending_index(HEADER_PREDICATE),
    ]
    assert len(_op_calls(_module(_revision_file(STATUS_200_REVISION)), "downgrade")) == 2


def test_the_indexes_standing_after_the_chain_are_these():
    """
    Every index at the head, written out: table, key columns, uniqueness and
    options. The pending index's predicate carries #520's 200.

    **None is unique.** Many calls share a run, and many attempts a run, a call
    and a server. A unique index on one of those keys refuses the second row,
    and the log catches that error and loses the row. These literals are what
    keep the model and the chain from agreeing on one that is.
    """
    assert _schema()[1] == {
        "ix_llm_call_run_id": ("llm_call", ["run_id"], False, {}),
        "ix_llm_attempt_call_id": ("llm_attempt", ["call_id"], False, {}),
        "ix_llm_attempt_run_id": ("llm_attempt", ["run_id"], False, {}),
        "ix_llm_attempt_generation_id": ("llm_attempt", ["generation_id"], False, {}),
        "ix_llm_attempt_pending_enrichment": (
            "llm_attempt", ["llm_server"], False,
            {"postgresql_where": STATUS_200_PREDICATE},
        ),
    }


def test_the_attempt_run_id_index_is_named_by_the_convention():
    assert "ix_llm_attempt_run_id" in _created_indexes()


def test_the_fold_refuses_an_operation_it_does_not_understand():
    """
    The fold's guard, checked. A revision carrying an op the fold skipped would
    pass every comparison above while describing a schema they never read.
    """
    unknown = ast.parse("op.execute('SELECT 1')").body[0].value

    with pytest.raises(AssertionError, match="op.execute is not folded"):
        _fold([[unknown]])
