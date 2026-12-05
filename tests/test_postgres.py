import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from kb.config import Settings
from kb.database import bump_model_configuration, bump_revision, transaction
from kb.models import Base, Job, ModelExecution, Source


@pytest.mark.skipif(os.environ.get("KB_TEST_POSTGRES") != "1", reason="Local PostgreSQL opt-in")
def test_real_postgres_transaction_and_state():
    schema = "kbtest_" + uuid4().hex
    engine = create_engine(
        Settings().database_url, execution_options={"schema_translate_map": {None: schema}}
    )
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        with transaction(factory) as session:
            session.add(Source(title="isolated integration fixture"))
            assert bump_revision(session) == 1
        with transaction(factory) as session:
            source = session.scalar(select(Source))
            assert source.title == "isolated integration fixture"
            source.active = False
            assert bump_revision(session) == 2
        with factory() as session:
            assert not session.scalar(select(Source)).active
        with pytest.raises(RuntimeError):
            with transaction(factory) as session:
                session.add(Source(title="must roll back"))
                raise RuntimeError("test rollback")
        with factory() as session:
            assert len(list(session.scalars(select(Source)))) == 1
    finally:
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        engine.dispose()


@pytest.mark.skipif(os.environ.get("KB_TEST_POSTGRES") != "1", reason="Local PostgreSQL opt-in")
def test_real_postgres_model_revision_serialization_and_snapshot_cleanup():
    schema = "kbtest_" + uuid4().hex
    engine = create_engine(
        Settings().database_url, execution_options={"schema_translate_map": {None: schema}}
    )
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, expire_on_commit=False)

        def update(_):
            with transaction(factory) as session:
                return bump_model_configuration(session)

        with ThreadPoolExecutor(max_workers=3) as pool:
            revisions = list(pool.map(update, range(12)))
        assert sorted(revisions) == list(range(1, 13))
        with transaction(factory) as session:
            job = Job(kind="wiki", target_id=uuid4().hex)
            session.add(job)
            session.flush()
            session.add(ModelExecution(job_id=job.id, revision=12, configuration={"configs": {}}))
        with transaction(factory) as session:
            snapshot = session.scalar(select(ModelExecution))
            assert snapshot.revision == 12
            session.delete(session.get(Job, snapshot.job_id))
        with factory() as session:
            assert session.scalar(select(ModelExecution)) is None
    finally:
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        engine.dispose()
