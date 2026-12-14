from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base, VirtualKey


def create_db_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy engine tuned for either PostgreSQL or SQLite."""
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {}
    engine = create_engine(
        database_url,
        connect_args=connect_args,
        pool_pre_ping=not is_sqlite,
    )
    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()
    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(bind=engine)


def begin_write_tx(db: Session) -> None:
    """Ensure SQLite uses IMMEDIATE write locks so concurrent reservations serialize cleanly."""
    if db.bind and db.bind.dialect.name == "sqlite" and not db.in_transaction():
        db.execute(text("BEGIN IMMEDIATE"))


def fetch_virtual_key_for_update(db: Session, key_hash: str) -> VirtualKey | None:
    """Load a virtual key row with a row-level lock on PostgreSQL."""
    stmt = select(VirtualKey).where(VirtualKey.key_hash == key_hash)
    if db.bind and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()
