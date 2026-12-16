"""SQLite-backed sequential job queue with real-time SSE subscriber broadcast.

Jobs run strictly one at a time on a single worker thread so the GTX 1650 (4 GB VRAM)
never OOMs or overheats.
"""
from __future__ import annotations

import asyncio
import json
import queue
import sqlite3
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable

from pipeline.config import get_settings
from pipeline.utils import log


class JobManager:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or (get_settings().path("data_dir") / "jobs.sqlite3")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._queue: queue.Queue[tuple[str, Callable[[Callable[[float, str], None]], Any]]] = queue.Queue()
        self._subscribers: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = {}
        self._init_db()
        self._worker = threading.Thread(target=self._loop, name="clipper-worker", daemon=True)
        self._worker.start()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as c:
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    label TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress REAL NOT NULL DEFAULT 0,
                    message TEXT NOT NULL DEFAULT '',
                    result_json TEXT,
                    error TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            # Mark any jobs left running from a previous crash as failed
            c.execute("UPDATE jobs SET status='error', error='Server restarted' WHERE status IN ('queued','running')")

    def _row_to_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
        return d

    def get(self, job_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_recent(self, limit: int = 30) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def _update(self, job_id: str, **fields: Any) -> dict:
        fields["updated_at"] = time.time()
        if "result" in fields:
            fields["result_json"] = json.dumps(fields.pop("result"), ensure_ascii=False)
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [job_id]
        with self._conn() as c:
            c.execute(f"UPDATE jobs SET {cols} WHERE id=?", vals)
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        snap = self._row_to_dict(row)
        self._broadcast(job_id, snap)
        return snap

    def submit(self, kind: str, label: str, fn: Callable[[Callable[[float, str], None]], Any]) -> dict:
        job_id = uuid.uuid4().hex[:10]
        now = time.time()
        with self._conn() as c:
            c.execute(
                "INSERT INTO jobs (id, kind, label, status, progress, message, created_at, updated_at) "
                "VALUES (?, ?, ?, 'queued', 0.0, 'Waiting in queue…', ?, ?)",
                (job_id, kind, label, now, now),
            )
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        snap = self._row_to_dict(row)
        self._queue.put((job_id, fn))
        return snap

    def _loop(self) -> None:
        while True:
            job_id, fn = self._queue.get()
            try:
                self._update(job_id, status="running", progress=0.01, message="Starting…")

                def on_progress(frac: float, msg: str) -> None:
                    self._update(job_id, progress=max(0.0, min(1.0, float(frac))), message=msg)

                result = fn(on_progress)
                self._update(job_id, status="done", progress=1.0, message="Completed!", result=result)
            except Exception as e:  # noqa: BLE001
                log.error("Job %s failed: %s\n%s", job_id, e, traceback.format_exc())
                self._update(job_id, status="error", message=f"Error: {e}", error=str(e))
            finally:
                self._queue.task_done()

    def subscribe(self, job_id: str) -> asyncio.Queue:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()
        with self._lock:
            self._subscribers.setdefault(job_id, []).append((loop, q))
        return q

    def unsubscribe(self, job_id: str, q: asyncio.Queue) -> None:
        with self._lock:
            subs = self._subscribers.get(job_id, [])
            self._subscribers[job_id] = [(lp, qq) for lp, qq in subs if qq is not q]
            if not self._subscribers[job_id]:
                self._subscribers.pop(job_id, None)

    def _broadcast(self, job_id: str, payload: dict) -> None:
        with self._lock:
            subs = list(self._subscribers.get(job_id, []))
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(q.put_nowait, payload)
            except RuntimeError:
                pass
