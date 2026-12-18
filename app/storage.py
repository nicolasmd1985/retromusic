"""SQLite persistence layer for SpotDL Studio history and user preferences."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_DB_PATH = Path.home() / ".local" / "share" / "spotdl-studio" / "spotdl_studio.db"
DEFAULT_OUTPUT_DIR = Path.home() / "Music" / "spotdl"

DEFAULT_PREFERENCES: dict[str, Any] = {
    "output_dir": str(DEFAULT_OUTPUT_DIR),
    "audio_format": "mp3",
    "bitrate": "320k",
    "template_key": "flat",
    "skip_existing": True,
    "generate_lrc": False,
    "fetch_albums": False,
    "safety_profile": "safe",
    "proxy_url": "",
}


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


class Storage:
    """Thread-safe lightweight SQLite storage for jobs and user preferences."""

    def __init__(self, db_path: Path | str | None = None, default_output_dir: Path | None = None) -> None:
        env_path = os.environ.get("SPOTDL_STUDIO_DB")
        resolved_path = Path(db_path) if db_path is not None else (Path(env_path) if env_path else DEFAULT_DB_PATH)
        self.db_path = resolved_path.expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._default_output_dir = str((default_output_dir or DEFAULT_OUTPUT_DIR).expanduser())
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS downloads (
                    id TEXT PRIMARY KEY,
                    query TEXT NOT NULL,
                    audio_format TEXT NOT NULL,
                    bitrate TEXT NOT NULL,
                    template_key TEXT NOT NULL,
                    output_template TEXT NOT NULL,
                    output_dir TEXT NOT NULL,
                    skip_existing INTEGER NOT NULL DEFAULT 1,
                    generate_lrc INTEGER NOT NULL DEFAULT 0,
                    fetch_albums INTEGER NOT NULL DEFAULT 0,
                    safety_profile TEXT NOT NULL DEFAULT 'safe',
                    proxy_url TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    command_preview TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    return_code INTEGER,
                    error_message TEXT,
                    logs TEXT NOT NULL DEFAULT ''
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_downloads_created_at ON downloads(created_at DESC);"
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS album_catalog (
                    album_id TEXT PRIMARY KEY,
                    album_url TEXT NOT NULL,
                    album_name TEXT NOT NULL,
                    album_artist TEXT NOT NULL,
                    year TEXT NOT NULL DEFAULT '',
                    album_type TEXT NOT NULL DEFAULT 'unknown',
                    tracks_count INTEGER NOT NULL DEFAULT 0,
                    playlist_hits INTEGER NOT NULL DEFAULT 1,
                    source_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    last_job_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_catalog_status_hits ON album_catalog(status, playlist_hits DESC);"
            )
            # Lightweight schema migrations for existing databases
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(downloads)").fetchall()
            }
            if "fetch_albums" not in columns:
                self._conn.execute(
                    "ALTER TABLE downloads ADD COLUMN fetch_albums INTEGER NOT NULL DEFAULT 0"
                )
            if "safety_profile" not in columns:
                self._conn.execute(
                    "ALTER TABLE downloads ADD COLUMN safety_profile TEXT NOT NULL DEFAULT 'safe'"
                )
            if "proxy_url" not in columns:
                self._conn.execute(
                    "ALTER TABLE downloads ADD COLUMN proxy_url TEXT NOT NULL DEFAULT ''"
                )
            self._conn.commit()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def recover_interrupted_jobs(self) -> int:
        """Mark stale active/queued jobs from a previous run as cancelled and restore catalog items to pending."""
        now = utc_now_iso()
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE downloads
                SET status = 'cancelled',
                    finished_at = COALESCE(finished_at, ?),
                    error_message = COALESCE(error_message, 'Interrumpido al reiniciar el servidor')
                WHERE status IN ('queued', 'downloading')
                """,
                (now,),
            )
            self._conn.execute(
                """
                UPDATE album_catalog
                SET status = 'pending',
                    updated_at = ?
                WHERE status IN ('queued', 'downloading')
                """,
                (now,),
            )
            self._conn.commit()
            return cursor.rowcount

    def get_preferences(self) -> dict[str, Any]:
        """Return merged user preferences with sensible defaults."""
        prefs = dict(DEFAULT_PREFERENCES)
        prefs["output_dir"] = self._default_output_dir
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM preferences").fetchall()
            for row in rows:
                try:
                    prefs[row["key"]] = json.loads(row["value"])
                except json.JSONDecodeError:
                    prefs[row["key"]] = row["value"]
        return prefs

    def update_preferences(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Persist preference key/value updates and return the full dict."""
        allowed_keys = set(DEFAULT_PREFERENCES.keys())
        filtered = {k: v for k, v in updates.items() if k in allowed_keys}
        with self._lock:
            for key, value in filtered.items():
                self._conn.execute(
                    """
                    INSERT INTO preferences (key, value)
                    VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, json.dumps(value)),
                )
            self._conn.commit()
        return self.get_preferences()

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "query": row["query"],
            "audio_format": row["audio_format"],
            "bitrate": row["bitrate"],
            "template_key": row["template_key"],
            "output_template": row["output_template"],
            "output_dir": row["output_dir"],
            "skip_existing": bool(row["skip_existing"]),
            "generate_lrc": bool(row["generate_lrc"]),
            "fetch_albums": bool(row["fetch_albums"]),
            "safety_profile": row["safety_profile"] or "safe",
            "proxy_url": row["proxy_url"] or "",
            "status": row["status"],
            "command_preview": row["command_preview"],
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "return_code": row["return_code"],
            "error_message": row["error_message"],
            "logs": row["logs"],
        }

    def create_job(self, job: dict[str, Any]) -> dict[str, Any]:
        """Insert a new download job record."""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO downloads (
                    id, query, audio_format, bitrate, template_key, output_template,
                    output_dir, skip_existing, generate_lrc, fetch_albums,
                    safety_profile, proxy_url, status, command_preview,
                    created_at, started_at, finished_at, return_code, error_message, logs
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job["id"],
                    job["query"],
                    job["audio_format"],
                    job["bitrate"],
                    job["template_key"],
                    job["output_template"],
                    job["output_dir"],
                    1 if job.get("skip_existing", True) else 0,
                    1 if job.get("generate_lrc", False) else 0,
                    1 if job.get("fetch_albums", False) else 0,
                    job.get("safety_profile", "safe"),
                    job.get("proxy_url", ""),
                    job["status"],
                    job.get("command_preview", ""),
                    job["created_at"],
                    job.get("started_at"),
                    job.get("finished_at"),
                    job.get("return_code"),
                    job.get("error_message"),
                    job.get("logs", ""),
                ),
            )
            self._conn.commit()
        created = self.get_job(job["id"])
        assert created is not None
        return created

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        """Update specific columns of a job record."""
        allowed = {
            "status",
            "command_preview",
            "started_at",
            "finished_at",
            "return_code",
            "error_message",
            "logs",
            "output_dir",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_job(job_id)

        assignments = ", ".join(f"{col} = ?" for col in updates)
        values = list(updates.values()) + [job_id]
        with self._lock:
            self._conn.execute(f"UPDATE downloads SET {assignments} WHERE id = ?", values)
            self._conn.commit()
        return self.get_job(job_id)

    def append_log(self, job_id: str, line: str, max_chars: int = 80_000) -> None:
        """Append a single line to a job's persisted log buffer (bounded)."""
        with self._lock:
            row = self._conn.execute("SELECT logs FROM downloads WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return
            existing = row["logs"] or ""
            updated = f"{existing}\n{line}" if existing else line
            if len(updated) > max_chars:
                updated = updated[-max_chars:]
            self._conn.execute("UPDATE downloads SET logs = ? WHERE id = ?", (updated, job_id))
            self._conn.commit()

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        """Retrieve a single job by ID."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM downloads WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_job(row) if row is not None else None

    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return download jobs ordered newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM downloads ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_job(row) for row in rows]

    def clear_finished_history(self) -> int:
        """Delete completed, failed, and cancelled jobs while preserving active ones."""
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM downloads WHERE status IN ('completed', 'error', 'cancelled')"
            )
            self._conn.commit()
            return cursor.rowcount

    # ======================== Album Catalog Persistence ========================

    @staticmethod
    def _row_to_album(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "album_id": row["album_id"],
            "album_url": row["album_url"],
            "album_name": row["album_name"],
            "album_artist": row["album_artist"],
            "year": row["year"] or "",
            "album_type": row["album_type"] or "unknown",
            "tracks_count": int(row["tracks_count"] or 0),
            "playlist_hits": int(row["playlist_hits"] or 1),
            "source_name": row["source_name"] or "",
            "status": row["status"],
            "last_job_id": row["last_job_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def upsert_catalog_albums(self, albums: list[dict[str, Any]]) -> dict[str, int]:
        """Insert or refresh deduplicated catalog albums while preserving existing completion/skip state."""
        now = utc_now_iso()
        inserted = 0
        updated = 0
        with self._lock:
            existing_ids = {
                row["album_id"]
                for row in self._conn.execute("SELECT album_id FROM album_catalog").fetchall()
            }
            for alb in albums:
                alb_id = alb["album_id"]
                if alb_id in existing_ids:
                    self._conn.execute(
                        """
                        UPDATE album_catalog
                        SET album_name = ?,
                            album_artist = ?,
                            year = CASE WHEN ? != '' THEN ? ELSE year END,
                            album_type = CASE WHEN ? != 'unknown' THEN ? ELSE album_type END,
                            tracks_count = CASE WHEN ? > 0 THEN ? ELSE tracks_count END,
                            playlist_hits = MAX(playlist_hits, ?),
                            source_name = CASE WHEN ? != '' THEN ? ELSE source_name END,
                            updated_at = ?
                        WHERE album_id = ?
                        """,
                        (
                            alb["album_name"],
                            alb["album_artist"],
                            alb.get("year", ""),
                            alb.get("year", ""),
                            alb.get("album_type", "unknown"),
                            alb.get("album_type", "unknown"),
                            int(alb.get("tracks_count", 0) or 0),
                            int(alb.get("tracks_count", 0) or 0),
                            int(alb.get("playlist_hits", 1) or 1),
                            alb.get("source_name", ""),
                            alb.get("source_name", ""),
                            now,
                            alb_id,
                        ),
                    )
                    updated += 1
                else:
                    self._conn.execute(
                        """
                        INSERT INTO album_catalog (
                            album_id, album_url, album_name, album_artist, year,
                            album_type, tracks_count, playlist_hits, source_name,
                            status, last_job_id, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?)
                        """,
                        (
                            alb_id,
                            alb["album_url"],
                            alb["album_name"],
                            alb["album_artist"],
                            alb.get("year", ""),
                            alb.get("album_type", "unknown"),
                            int(alb.get("tracks_count", 0) or 0),
                            int(alb.get("playlist_hits", 1) or 1),
                            alb.get("source_name", ""),
                            now,
                            now,
                        ),
                    )
                    existing_ids.add(alb_id)
                    inserted += 1
            self._conn.commit()
            total = self._conn.execute("SELECT COUNT(*) FROM album_catalog").fetchone()[0]
        return {"inserted": inserted, "updated": updated, "total": int(total)}

    def get_catalog_album(self, album_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM album_catalog WHERE album_id = ?", (album_id,)
            ).fetchone()
            return self._row_to_album(row) if row is not None else None

    def get_catalog_stats(self) -> dict[str, int]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                    SUM(CASE WHEN status = 'queued' THEN 1 ELSE 0 END) AS queued,
                    SUM(CASE WHEN status = 'downloading' THEN 1 ELSE 0 END) AS downloading,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                    SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error,
                    SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped,
                    SUM(CASE WHEN LOWER(album_artist) = 'various artists' THEN 1 ELSE 0 END) AS various_artists,
                    SUM(CASE WHEN playlist_hits >= 2 THEN 1 ELSE 0 END) AS with_2plus_hits,
                    SUM(CASE WHEN playlist_hits >= 3 THEN 1 ELSE 0 END) AS with_3plus_hits
                FROM album_catalog
                """
            ).fetchone()
        return {k: int(row[k] or 0) for k in row.keys()}

    @staticmethod
    def _build_catalog_where(
        *,
        status: str | None = None,
        min_hits: int = 1,
        exclude_various: bool = False,
        search: str = "",
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if min_hits > 1:
            clauses.append("playlist_hits >= ?")
            params.append(min_hits)
        if exclude_various:
            clauses.append("LOWER(album_artist) != 'various artists'")
        clean_search = (search or "").strip()
        if clean_search:
            clauses.append("(LOWER(album_name) LIKE ? OR LOWER(album_artist) LIKE ? OR year LIKE ?)")
            like = f"%{clean_search.lower()}%"
            params.extend([like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, params

    @staticmethod
    def _catalog_order_sql(sort_by: str) -> str:
        mapping = {
            "hits_desc": "ORDER BY playlist_hits DESC, LOWER(album_artist) ASC, LOWER(album_name) ASC",
            "artist_asc": "ORDER BY LOWER(album_artist) ASC, year ASC, LOWER(album_name) ASC",
            "year_desc": "ORDER BY year DESC, playlist_hits DESC, LOWER(album_name) ASC",
            "album_asc": "ORDER BY LOWER(album_name) ASC, LOWER(album_artist) ASC",
        }
        return mapping.get(sort_by, mapping["hits_desc"])

    def list_catalog_albums(
        self,
        *,
        status: str | None = None,
        min_hits: int = 1,
        exclude_various: bool = False,
        search: str = "",
        sort_by: str = "hits_desc",
        limit: int = 150,
        offset: int = 0,
    ) -> dict[str, Any]:
        where_sql, params = self._build_catalog_where(
            status=status,
            min_hits=min_hits,
            exclude_various=exclude_various,
            search=search,
        )
        order_sql = self._catalog_order_sql(sort_by)
        with self._lock:
            total_filtered = int(
                self._conn.execute(
                    f"SELECT COUNT(*) FROM album_catalog {where_sql}",
                    params,
                ).fetchone()[0]
            )
            rows = self._conn.execute(
                f"SELECT * FROM album_catalog {where_sql} {order_sql} LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return {
            "items": [self._row_to_album(row) for row in rows],
            "total_filtered": total_filtered,
            "stats": self.get_catalog_stats(),
        }

    def pick_next_pending_albums(
        self,
        count: int,
        *,
        min_hits: int = 1,
        exclude_various: bool = False,
        search: str = "",
        sort_by: str = "hits_desc",
    ) -> list[dict[str, Any]]:
        where_sql, params = self._build_catalog_where(
            status="pending",
            min_hits=min_hits,
            exclude_various=exclude_various,
            search=search,
        )
        order_sql = self._catalog_order_sql(sort_by)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM album_catalog {where_sql} {order_sql} LIMIT ?",
                [*params, count],
            ).fetchall()
        return [self._row_to_album(row) for row in rows]

    def update_catalog_album(
        self,
        album_id: str,
        *,
        status: str,
        last_job_id: str | None = None,
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self._lock:
            if last_job_id is not None:
                self._conn.execute(
                    """
                    UPDATE album_catalog
                    SET status = ?, last_job_id = ?, updated_at = ?
                    WHERE album_id = ?
                    """,
                    (status, last_job_id, now, album_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE album_catalog
                    SET status = ?, updated_at = ?
                    WHERE album_id = ?
                    """,
                    (status, now, album_id),
                )
            self._conn.commit()
        return self.get_catalog_album(album_id)

    def sync_catalog_status_for_job(self, job_id: str, query: str, job_status: str) -> int:
        """Keep album_catalog status synchronized with linked download jobs."""
        mapped = {
            "queued": "queued",
            "downloading": "downloading",
            "completed": "completed",
            "error": "error",
            "cancelled": "pending",
        }.get(job_status)
        if mapped is None:
            return 0
        now = utc_now_iso()
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE album_catalog
                SET status = ?, last_job_id = ?, updated_at = ?
                WHERE last_job_id = ? OR album_url = ?
                """,
                (mapped, job_id, now, job_id, query),
            )
            self._conn.commit()
            return cursor.rowcount

    def clear_catalog(self, *, only_finished: bool = False) -> int:
        with self._lock:
            if only_finished:
                cursor = self._conn.execute(
                    "DELETE FROM album_catalog WHERE status IN ('completed', 'skipped')"
                )
            else:
                cursor = self._conn.execute("DELETE FROM album_catalog")
            self._conn.commit()
            return cursor.rowcount
