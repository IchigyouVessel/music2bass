from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from .config import Settings


TERMINAL_STATUSES = {"succeeded", "failed"}
RUNNING_STATUSES = {
    "separating",
    "transcribing",
    "analyzing",
    "generating_bass",
    "arranging",
    "mixing",
    "scoring",
    "exporting",
}

JOB_COLUMNS = {
    "status",
    "stage",
    "progress",
    "error_code",
    "error_stage",
    "error_message",
    "error_details_json",
    "warnings_json",
    "bpm",
    "time_signature",
    "key_estimate",
    "note_count",
    "stem_count",
    "worker_pid",
    "meta_json",
    "updated_at",
    "started_at",
    "finished_at",
    "score_revision",
    "warnings",
    "error_details",
    "meta",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default
    return value


def connect(settings: Settings) -> sqlite3.Connection:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(settings.db_path),
        timeout=30.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def transaction(settings: Settings) -> Iterator[sqlite3.Connection]:
    conn = connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _create_jobs_table_sql(table_name: str = "jobs") -> str:
    if table_name not in ("jobs", "jobs_mode_v013"):
        raise ValueError("unexpected jobs migration table name")
    return f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                id TEXT PRIMARY KEY,
                mode TEXT NOT NULL CHECK (mode IN ('stems', 'bass_remix', 'melody_bass')),
                original_filename TEXT NOT NULL,
                input_ext TEXT NOT NULL,
                duration_sec REAL NOT NULL,
                status TEXT NOT NULL,
                stage TEXT NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0,
                error_code TEXT,
                error_stage TEXT,
                error_message TEXT,
                error_details_json TEXT,
                warnings_json TEXT NOT NULL DEFAULT '[]',
                bpm REAL,
                time_signature TEXT,
                key_estimate TEXT,
                note_count INTEGER,
                stem_count INTEGER,
                worker_pid INTEGER,
                meta_json TEXT NOT NULL DEFAULT '{{}}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                score_revision INTEGER NOT NULL DEFAULT 0
            )
            """


def _migrate_jobs_mode_check(conn: sqlite3.Connection) -> None:
    """Add the melody_bass mode to pre-v0.1.3 databases without losing jobs/artifacts."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'jobs'").fetchone()
    if not row or not row["sql"] or "melody_bass" in row["sql"]:
        return
    job_columns = [
        "id", "mode", "original_filename", "input_ext", "duration_sec", "status",
        "stage", "progress", "error_code", "error_stage", "error_message",
        "error_details_json", "warnings_json", "bpm", "time_signature", "key_estimate",
        "note_count", "stem_count", "worker_pid", "meta_json", "created_at",
        "updated_at", "started_at", "finished_at", "score_revision",
    ]
    columns_sql = ", ".join(job_columns)
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(_create_jobs_table_sql("jobs_mode_v013"))
            conn.execute(
                f"INSERT INTO jobs_mode_v013 ({columns_sql}) SELECT {columns_sql} FROM jobs"
            )
            conn.execute("DROP TABLE jobs")
            conn.execute("ALTER TABLE jobs_mode_v013 RENAME TO jobs")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_queue ON jobs(status, created_at)"
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def init_db(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    settings.tmp_dir.mkdir(parents=True, exist_ok=True)
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    conn = connect(settings)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(_create_jobs_table_sql("jobs"))
        _migrate_jobs_mode_check(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_queue ON jobs(status, created_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS artifacts (
                job_id TEXT NOT NULL,
                name TEXT NOT NULL,
                label TEXT NOT NULL,
                type TEXT NOT NULL,
                format TEXT NOT NULL,
                group_name TEXT NOT NULL,
                content_type TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                filename TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                PRIMARY KEY (job_id, name),
                FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
            )
            """
        )
    finally:
        conn.close()


def create_job(
    settings: Settings,
    *,
    job_id: str,
    mode: str,
    original_filename: str,
    input_ext: str,
    duration_sec: float,
) -> dict[str, Any]:
    ts = now_iso()
    conn = connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO jobs (
                id, mode, original_filename, input_ext, duration_sec,
                status, stage, progress, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'queued', 'queued', 0, ?, ?)
            """,
            (job_id, mode, original_filename, input_ext, duration_sec, ts, ts),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    job = get_job(settings, job_id)
    assert job is not None
    return job


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    error = None
    if row["error_code"]:
        error = {
            "code": row["error_code"],
            "stage": row["error_stage"],
            "message": row["error_message"],
            "details": _json(row["error_details_json"], None),
        }
    return {
        "id": row["id"],
        "mode": row["mode"],
        "original_filename": row["original_filename"],
        "input_ext": row["input_ext"],
        "duration_sec": row["duration_sec"],
        "status": row["status"],
        "stage": row["stage"],
        "progress": int(row["progress"] or 0),
        "error": error,
        "warnings": _json(row["warnings_json"], []),
        "bpm": row["bpm"],
        "time_signature": row["time_signature"],
        "key_estimate": row["key_estimate"],
        "note_count": row["note_count"],
        "stem_count": row["stem_count"],
        "worker_pid": row["worker_pid"],
        "meta": _json(row["meta_json"], {}),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "score_revision": int(row["score_revision"] or 0),
    }


def get_job(settings: Settings, job_id: str) -> Optional[dict[str, Any]]:
    conn = connect(settings)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None
    finally:
        conn.close()


def list_jobs(settings: Settings, limit: int = 20) -> list[dict[str, Any]]:
    conn = connect(settings)
    try:
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_row_to_job(row) for row in rows]
    finally:
        conn.close()


def update_job(settings: Settings, job_id: str, **fields: Any) -> None:
    if not fields:
        return
    unknown = set(fields) - JOB_COLUMNS
    if unknown:
        raise ValueError(f"不允许更新任务字段：{sorted(unknown)}")
    encoded: dict[str, Any] = {}
    for key, value in fields.items():
        if key in {"warnings", "error_details", "meta"}:
            continue
        if key == "warnings_json":
            encoded[key] = json.dumps(value, ensure_ascii=False)
        elif key == "error_details_json":
            encoded[key] = None if value is None else json.dumps(value, ensure_ascii=False)
        elif key == "meta_json":
            encoded[key] = json.dumps(value, ensure_ascii=False)
        else:
            encoded[key] = value
    # Allow callers to pass structured objects directly.
    if "warnings" in fields:
        encoded["warnings_json"] = json.dumps(fields["warnings"], ensure_ascii=False)
    if "error_details" in fields:
        encoded["error_details_json"] = (
            None if fields["error_details"] is None else json.dumps(fields["error_details"], ensure_ascii=False)
        )
    if "meta" in fields:
        encoded["meta_json"] = json.dumps(fields["meta"], ensure_ascii=False)
    encoded["updated_at"] = now_iso()
    assignments = ", ".join(f"{key} = ?" for key in encoded)
    values = list(encoded.values()) + [job_id]
    conn = connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def append_warnings(settings: Settings, job_id: str, warnings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not warnings:
        job = get_job(settings, job_id)
        return job["warnings"] if job else []
    conn = connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT warnings_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return []
        current = _json(row["warnings_json"], [])
        seen = {(w.get("code"), w.get("message")) for w in current if isinstance(w, dict)}
        for warning in warnings:
            key = (warning.get("code"), warning.get("message"))
            if key not in seen:
                current.append(warning)
                seen.add(key)
        conn.execute(
            "UPDATE jobs SET warnings_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(current, ensure_ascii=False), now_iso(), job_id),
        )
        conn.execute("COMMIT")
        return current
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def claim_next_job(settings: Settings) -> Optional[dict[str, Any]]:
    ts = now_iso()
    conn = connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at ASC LIMIT 1"
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        job_id = row["id"]
        conn.execute(
            """
            UPDATE jobs SET
                status = 'separating', stage = 'separating', progress = 5,
                worker_pid = ?, started_at = ?, updated_at = ?,
                error_code = NULL, error_stage = NULL, error_message = NULL,
                error_details_json = NULL, finished_at = NULL
            WHERE id = ? AND status = 'queued'
            """,
            (os.getpid(), ts, ts, job_id),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return get_job(settings, job_id)


def recover_interrupted_jobs(settings: Settings) -> list[str]:
    placeholders = ",".join("?" for _ in RUNNING_STATUSES)
    conn = connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            f"SELECT id, status FROM jobs WHERE status IN ({placeholders})",
            tuple(sorted(RUNNING_STATUSES)),
        ).fetchall()
        ts = now_iso()
        for row in rows:
            conn.execute(
                """
                UPDATE jobs SET
                    status = 'failed', stage = 'failed', progress = progress,
                    error_code = 'INTERRUPTED', error_stage = ?,
                    error_message = ?, error_details_json = NULL,
                    finished_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    row["status"],
                    "服务进程在任务完成前中断，任务已标记为失败；请重新提交该音频。",
                    ts,
                    ts,
                    row["id"],
                ),
            )
        conn.execute("COMMIT")
        return [row["id"] for row in rows]
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _row_to_artifact(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    return {
        "key": item["name"],
        "name": item["name"],
        "label": item["label"],
        "type": item["type"],
        "format": item["format"],
        "group": item["group_name"],
        "content_type": item["content_type"],
        "relative_path": item["relative_path"],
        "filename": item["filename"],
        "description": item["description"],
        "size_bytes": int(item["size_bytes"]),
        "created_at": item["created_at"],
    }


def list_artifacts(settings: Settings, job_id: str) -> list[dict[str, Any]]:
    conn = connect(settings)
    try:
        rows = conn.execute(
            "SELECT * FROM artifacts WHERE job_id = ? ORDER BY rowid ASC", (job_id,)
        ).fetchall()
        return [_row_to_artifact(row) for row in rows]
    finally:
        conn.close()


def get_artifact(settings: Settings, job_id: str, name: str) -> Optional[dict[str, Any]]:
    conn = connect(settings)
    try:
        row = conn.execute(
            "SELECT * FROM artifacts WHERE job_id = ? AND name = ?", (job_id, name)
        ).fetchone()
        return _row_to_artifact(row) if row else None
    finally:
        conn.close()


def upsert_artifact(
    settings: Settings,
    job_id: str,
    *,
    name: str,
    label: str,
    type: str,
    format: str,
    group: str,
    content_type: str,
    relative_path: str,
    filename: str,
    description: str = "",
) -> dict[str, Any]:
    job_dir = settings.job_dir(job_id).resolve()
    full_path = (job_dir / relative_path).resolve()
    if os.path.commonpath([str(job_dir), str(full_path)]) != str(job_dir):
        raise ValueError("artifact path escapes the job directory")
    if not full_path.is_file():
        raise FileNotFoundError(f"artifact file does not exist: {relative_path}")
    size = full_path.stat().st_size
    conn = connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO artifacts (
                job_id, name, label, type, format, group_name, content_type,
                relative_path, filename, description, size_bytes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id, name) DO UPDATE SET
                label = excluded.label, type = excluded.type,
                format = excluded.format, group_name = excluded.group_name,
                content_type = excluded.content_type,
                relative_path = excluded.relative_path,
                filename = excluded.filename, description = excluded.description,
                size_bytes = excluded.size_bytes
            """,
            (
                job_id,
                name,
                label,
                type,
                format,
                group,
                content_type,
                relative_path,
                filename,
                description,
                size,
                now_iso(),
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    artifact = get_artifact(settings, job_id, name)
    assert artifact is not None
    return artifact


def delete_artifact(settings: Settings, job_id: str, name: str) -> None:
    conn = connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM artifacts WHERE job_id = ? AND name = ?", (job_id, name))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
