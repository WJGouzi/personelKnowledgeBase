"""Provision a dedicated local database; passwords are supplied through the environment."""

import os
import secrets
from pathlib import Path

import psycopg
from psycopg import sql
from sqlalchemy.engine import URL

PROJECT = Path(__file__).resolve().parents[1]


def main():
    password = os.environ.get("KB_DATABASE_PASSWORD")
    if not password:
        raise SystemExit("Set KB_DATABASE_PASSWORD before provisioning.")
    with psycopg.connect(dbname="postgres", autocommit=True) as connection:
        exists = connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", ("root",)
        ).fetchone()
        if not exists:
            connection.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier("root"), sql.Literal(password)
                )
            )
        exists = connection.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", ("knowledgebase",)
        ).fetchone()
        if not exists:
            connection.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier("knowledgebase"), sql.Identifier("root")
                )
            )
    with psycopg.connect(
        dbname="knowledgebase", user="root", password=password, host="127.0.0.1"
    ) as connection:
        connection.execute("SELECT 1").fetchone()
    configuration = PROJECT / ".env"
    if configuration.exists():
        raise SystemExit("Database ready; existing .env preserved.")
    url = URL.create(
        "postgresql+psycopg",
        username="root",
        password=password,
        host="127.0.0.1",
        port=5432,
        database="knowledgebase",
    ).render_as_string(hide_password=False)
    descriptor = os.open(configuration, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as output:
        output.write(f"KB_DATABASE_URL='{url}'\n")
        output.write(f"KB_ACCESS_TOKEN={secrets.token_urlsafe(32)}\n")
    print("Local PostgreSQL database is ready; private configuration saved with mode 0600.")


if __name__ == "__main__":
    main()
