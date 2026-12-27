from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
import threading
import time
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


# In-process lock to serialize short SQLite write/commit sections across threads
sqlite_write_lock = threading.Lock()
_metrics_lock = threading.Lock()
_lock_wait_samples_ms: deque[float] = deque(maxlen=500)
_commit_samples_ms: deque[float] = deque(maxlen=500)
_sqlite_busy_count: int = 0


def _percentile(samples: list[float], pct: float) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def record_sqlite_commit_metrics(
    *,
    lock_wait_ms: float = 0.0,
    commit_ms: float = 0.0,
    busy_error: bool = False,
) -> None:
    global _sqlite_busy_count
    with _metrics_lock:
        if lock_wait_ms >= 0.0:
            _lock_wait_samples_ms.append(lock_wait_ms)
        if commit_ms >= 0.0:
            _commit_samples_ms.append(commit_ms)
        if busy_error:
            _sqlite_busy_count += 1


def reset_sqlite_lock_metrics() -> None:
    global _sqlite_busy_count
    with _metrics_lock:
        _lock_wait_samples_ms.clear()
        _commit_samples_ms.clear()
        _sqlite_busy_count = 0


def get_sqlite_lock_metrics() -> dict[str, Any]:
    with _metrics_lock:
        waits = list(_lock_wait_samples_ms)
        commits = list(_commit_samples_ms)
        busy = _sqlite_busy_count
    return {
        "samples": len(commits),
        "sqlite_busy_count": busy,
        "lock_wait_ms": {
            "p50": _percentile(waits, 50),
            "p95": _percentile(waits, 95),
            "max": round(max(waits), 3) if waits else 0.0,
        },
        "commit_ms": {
            "p50": _percentile(commits, 50),
            "p95": _percentile(commits, 95),
            "max": round(max(commits), 3) if commits else 0.0,
        },
    }


@contextmanager
def sqlite_write_section() -> Generator[float, None, None]:
    """Acquire sqlite_write_lock and yield lock wait time in milliseconds."""
    t0 = time.monotonic()
    sqlite_write_lock.acquire()
    wait_ms = (time.monotonic() - t0) * 1000.0
    try:
        yield wait_ms
    finally:
        sqlite_write_lock.release()


def commit_with_metrics(db: Session) -> None:
    """Commit a short DB transaction under sqlite_write_lock and record wait/commit/busy metrics."""
    with sqlite_write_section() as wait_ms:
        t_commit = time.monotonic()
        try:
            db.commit()
            commit_ms = (time.monotonic() - t_commit) * 1000.0
            record_sqlite_commit_metrics(lock_wait_ms=wait_ms, commit_ms=commit_ms)
        except OperationalError as exc:
            commit_ms = (time.monotonic() - t_commit) * 1000.0
            msg = str(exc).lower()
            is_busy = "locked" in msg or "busy" in msg
            record_sqlite_commit_metrics(lock_wait_ms=wait_ms, commit_ms=commit_ms, busy_error=is_busy)
            raise


def build_engine(database_url: str):
    connect_args: dict[str, Any] = {}
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        connect_args = {"check_same_thread": False, "timeout": 15.0}
    eng = create_engine(
        database_url,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    if is_sqlite:

        @event.listens_for(eng, "connect")
        def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=15000;")
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
            finally:
                cursor.close()

    return eng


_settings = get_settings()
engine = build_engine(_settings.database_url)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
