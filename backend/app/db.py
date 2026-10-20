import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from .config import settings
from .models import Setting

engine = None
SessionLocal = None


def init_db():
    global engine, SessionLocal
    directory = settings().config_dir
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "anitrick.db"
    url = f"sqlite:///{path.as_posix()}"
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def configure(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")

    migration = Config()
    migration.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    migration.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    if path.exists() and path.stat().st_size:
        with sqlite3.connect(path) as source:
            tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            current = source.execute("SELECT version_num FROM alembic_version").fetchone() if "alembic_version" in tables else None
            if current != (ScriptDirectory.from_config(migration).get_current_head(),):
                backup = directory / "backups"
                backup.mkdir(exist_ok=True)
                with sqlite3.connect(backup / f"before-migration-{datetime.now():%Y%m%d%H%M%S}.db") as target:
                    source.backup(target)
    command.upgrade(migration, "head")
    SessionLocal = sessionmaker(engine, expire_on_commit=False)
    from .review import configure_count_cache
    configure_count_cache(SessionLocal)


@contextmanager
def session(*, immediate=False):
    with SessionLocal() as db:
        try:
            if immediate:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise


def get_setting(db, key: str) -> dict:
    value = db.get(Setting, key)
    return value.value if value else {}


def set_setting(db, key: str, value: dict):
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))

