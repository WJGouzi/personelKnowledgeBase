from contextlib import contextmanager

from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import sessionmaker

from kb.models import Base, Chunk, Setting, Source, Version, Wiki


def make_database(url):
    engine = create_engine(url, pool_pre_ping=True)
    Base.metadata.create_all(engine)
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
        insert(Setting).values(name="model_configuration_revision", value={"number": 0})
        .on_conflict_do_nothing(index_elements=["name"])
    )
    return session.scalar(
        select(Setting).where(Setting.name == "model_configuration_revision").with_for_update()
        .execution_options(populate_existing=True)
    )


def bump_model_configuration(session):
    state = model_configuration_state(session)
    state.value = {"number": state.value["number"] + 1}
    return state.value["number"]


def active_chunks(session, historical=False):
    statement = select(Chunk).join(Source).join(Version, Chunk.version_id == Version.id)
    statement = statement.where(Version.status == "ready")
    if not historical:
        statement = statement.where(
            Source.active.is_(True), Source.current_version_id == Chunk.version_id
        )
    return list(session.scalars(statement.order_by(Chunk.source_id, Chunk.position)))


def verify_evidence(session, evidence):
    for item in evidence:
        chunk = session.get(Chunk, item["chunk_id"])
        source = session.get(Source, item["source_id"])
        version = session.get(Version, item["version_id"])
        if (
            chunk is None
            or source is None
            or version is None
            or chunk.source_id != source.id
            or chunk.version_id != version.id
            or not source.active
            or source.current_version_id != version.id
            or version.status != "ready"
        ):
            return False
    return bool(evidence)


def invalidate_wiki(session, source_id):
    for wiki in session.scalars(select(Wiki)):
        if any(item["source_id"] == source_id for item in wiki.evidence):
            wiki.status = "stale"
