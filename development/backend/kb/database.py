from contextlib import contextmanager

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import sessionmaker

from kb.models import Base, Category, Chunk, Setting, Source, Version, Wiki


def make_database(url):
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
    Base.metadata.create_all(engine)
    # Additive migration preserves existing NAS references, chunks and vector bindings.
    additions = {
        "sources": {
            "category_id": "VARCHAR(36) NOT NULL DEFAULT 'unclassified'",
            "scope_revision": "INTEGER NOT NULL DEFAULT 1",
            "nas_missing": "BOOLEAN NOT NULL DEFAULT FALSE",
            "remote_missing": "BOOLEAN NOT NULL DEFAULT FALSE",
        },
        "wiki_pages": {"category_id": "VARCHAR(36) DEFAULT 'unclassified'", "tags": "JSON NOT NULL DEFAULT '[]'"},
        "versions": {"parse_report": "JSON NOT NULL DEFAULT '{}'"},
    }
    with engine.begin() as connection:
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_model_calls_created_at ON model_calls (created_at)"))
        for table, columns in additions.items():
            existing = {column["name"] for column in inspect(connection).get_columns(table)}
            for name, definition in columns.items():
                if name not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
    return engine, sessionmaker(engine, expire_on_commit=False)


@contextmanager
def transaction(factory):
    with factory() as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def bump_revision(session):
    state = session.get(Setting, "corpus_revision")
    if state is None:
        state = Setting(name="corpus_revision", value={"number": 0})
        session.add(state)
        session.flush()
    state = session.scalar(
        select(Setting).where(Setting.name == "corpus_revision").with_for_update()
    )
    state.value = {"number": state.value["number"] + 1}
    return state.value["number"]


def revision(session):
    state = session.get(Setting, "corpus_revision")
    return state.value["number"] if state else 0


def model_configuration_state(session):
    insert = sqlite_insert if session.bind.dialect.name == "sqlite" else postgres_insert
    session.execute(
        insert(Setting)
        .values(name="model_configuration_revision", value={"number": 0})
        .on_conflict_do_nothing(index_elements=["name"])
    )
    return session.scalar(
        select(Setting)
        .where(Setting.name == "model_configuration_revision")
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def bump_model_configuration(session):
    state = model_configuration_state(session)
    state.value = {"number": state.value["number"] + 1}
    return state.value["number"]


def active_chunks(session, historical=False, category_id=None, source_ids=None):
    statement = select(Chunk).join(Source).join(Version, Chunk.version_id == Version.id)
    statement = statement.where(Version.status == "ready")
    if not historical:
        statement = statement.where(
            Source.available, Source.current_version_id == Chunk.version_id
        )
    if category_id is not None:
        statement = statement.where(Source.category_id == category_id)
    if source_ids is not None:
        statement = statement.where(Chunk.source_id.in_(source_ids))
    return list(session.scalars(statement.order_by(Chunk.source_id, Chunk.position)))


def verify_evidence(session, evidence, category_id=None):
    for item in evidence:
        chunk = session.get(Chunk, item["chunk_id"])
        source = session.scalar(select(Source).where(Source.id == item["source_id"]).with_for_update())
        version = session.get(Version, item["version_id"])
        if (
            chunk is None
            or source is None
            or version is None
            or chunk.source_id != source.id
            or chunk.version_id != version.id
            or not source.available
            or source.current_version_id != version.id
            or version.status != "ready"
            or (category_id is not None and source.category_id != category_id)
            or ("category_id" in item and source.category_id != item["category_id"])
            or ("scope_revision" in item and source.scope_revision != item["scope_revision"])
        ):
            return False
        category = session.get(Category, source.category_id)
        if "category_revision" in item and (
            not category or category.rule_revision != item["category_revision"]
        ):
            return False
    return bool(evidence)


class EvidenceSnapshot:
    """Batch-load evidence dependencies for read-only graph construction."""

    def __init__(self, session, groups):
        evidence = [item for group in groups for item in group]

        def fetch(model, ids):
            result = {}
            values = sorted(set(ids))
            for offset in range(0, len(values), 500):
                for row in session.scalars(select(model).where(model.id.in_(values[offset:offset + 500]))):
                    result[row.id] = row
            return result

        self.chunks = fetch(Chunk, (item["chunk_id"] for item in evidence))
        self.sources = fetch(Source, (item["source_id"] for item in evidence))
        self.versions = fetch(Version, (item["version_id"] for item in evidence))
        self.categories = fetch(Category, (source.category_id for source in self.sources.values()))

    def locate(self, item):
        chunk = self.chunks.get(item["chunk_id"])
        source = self.sources.get(item["source_id"])
        version = self.versions.get(item["version_id"])
        if (chunk is None or source is None or version is None or chunk.source_id != source.id
                or version.source_id != source.id or chunk.version_id != version.id):
            return None
        return source, version, chunk

    def verify(self, evidence, category_id=None):
        for item in evidence:
            chunk = self.chunks.get(item["chunk_id"])
            source = self.sources.get(item["source_id"])
            version = self.versions.get(item["version_id"])
            if (
                chunk is None or source is None or version is None
                or chunk.source_id != source.id or chunk.version_id != version.id
                or not source.available or source.current_version_id != version.id
                or version.status != "ready"
                or (category_id is not None and source.category_id != category_id)
                or ("category_id" in item and source.category_id != item["category_id"])
                or ("scope_revision" in item and source.scope_revision != item["scope_revision"])
            ):
                return False
            category = self.categories.get(source.category_id)
            if "category_revision" in item and (
                not category or category.rule_revision != item["category_revision"]
            ):
                return False
        return bool(evidence)


def invalidate_wiki(session, source_id):
    for wiki in session.scalars(select(Wiki)):
        if wiki.status != "archived" and any(item["source_id"] == source_id for item in wiki.evidence):
            wiki.status = "stale"
