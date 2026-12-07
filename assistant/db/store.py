from __future__ import annotations

import json
import sqlite3
import uuid
from functools import wraps
from threading import RLock
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from assistant.db.schema import MIGRATIONS, SCHEMA_SQL, SCHEMA_VERSION


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def serialized(method):
    """Serialize operations on the connection shared with the dispatcher."""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return guarded


class Store:
    def __init__(self, db_path: Path) -> None:
        self._lock = RLock()
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # Connection may be opened on the main thread and used by the dispatcher.
        # Contract: all writes run on the dispatcher thread only (modes enqueue).
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, cached_statements=0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def _migrate(self) -> None:
        self._conn.executescript(SCHEMA_SQL)
        row = self._conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO schema_migrations(version) VALUES (?)", (SCHEMA_VERSION,)
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO active_pointer(id, project_id, question_group_id) VALUES (1, NULL, NULL)"
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO telegram_state(id, update_offset) VALUES (1, 0)"
            )
            self._conn.commit()
            return

        current = int(row["version"])
        for version in range(current + 1, SCHEMA_VERSION + 1):
            for stmt in MIGRATIONS.get(version, []):
                try:
                    self._conn.execute(stmt)
                except sqlite3.OperationalError as exc:
                    # Idempotent: column may already exist on fresh SCHEMA_SQL create.
                    if "duplicate column" not in str(exc).lower():
                        raise
            self._conn.execute(
                "INSERT OR REPLACE INTO schema_migrations(version) VALUES (?)", (version,)
            )
        self._conn.commit()

    @serialized
    def close(self) -> None:
        self._conn.close()

    @serialized
    def get_active(self) -> tuple[str | None, str | None]:
        row = self._conn.execute(
            "SELECT project_id, question_group_id FROM active_pointer WHERE id = 1"
        ).fetchone()
        if not row:
            return None, None
        return row["project_id"], row["question_group_id"]

    @serialized
    def set_active(self, project_id: str | None, question_group_id: str | None) -> None:
        self._conn.execute(
            "UPDATE active_pointer SET project_id = ?, question_group_id = ? WHERE id = 1",
            (project_id, question_group_id),
        )
        self._conn.commit()

    @serialized
    def create_project(self, name: str | None = None, *, archive_active: bool = False) -> dict[str, Any]:
        now = utc_now_iso()
        project_id = uuid.uuid4().hex[:12]
        project_name = name or f"project-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
        group_id = uuid.uuid4().hex[:12]
        label = f"q-{now[:19]}"
        with self._conn:
            if archive_active:
                active, _ = self.get_active()
                if active:
                    self._conn.execute(
                        "UPDATE projects SET status = 'archived', updated_at = ? WHERE id = ?",
                        (now, active),
                    )
            self._conn.execute(
                "INSERT INTO projects(id, name, status, summary, summary_meta_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (project_id, project_name, "active", "", "{}", now, now),
            )
            self._conn.execute(
                "INSERT INTO question_groups(id, project_id, created_at, label) VALUES (?,?,?,?)",
                (group_id, project_id, now, label),
            )
            self._conn.execute(
                "UPDATE active_pointer SET project_id = ?, question_group_id = ? WHERE id = 1",
                (project_id, group_id),
            )
        return {"id": project_id, "name": project_name,
                "group": {"id": group_id, "project_id": project_id, "created_at": now, "label": label}}

    @serialized
    def archive_project(self, project_id: str) -> None:
        self._conn.execute(
            "UPDATE projects SET status = 'archived', updated_at = ? WHERE id = ?",
            (utc_now_iso(), project_id),
        )
        self._conn.commit()

    @serialized
    def rename_project(self, project_id: str, name: str) -> None:
        self._conn.execute(
            "UPDATE projects SET name = ?, updated_at = ? WHERE id = ?",
            (name, utc_now_iso(), project_id),
        )
        self._conn.commit()

    @serialized
    def get_project(self, project_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        try:
            data["summary_meta"] = json.loads(data.pop("summary_meta_json", None) or "{}")
        except json.JSONDecodeError:
            data["summary_meta"] = {}
            data.pop("summary_meta_json", None)
        else:
            data.pop("summary_meta_json", None)
        return data

    @serialized
    def update_summary(
        self,
        project_id: str,
        summary: str,
        *,
        summary_meta: dict[str, Any] | None = None,
    ) -> None:
        if summary_meta is None:
            self._conn.execute(
                "UPDATE projects SET summary = ?, updated_at = ? WHERE id = ?",
                (summary, utc_now_iso(), project_id),
            )
        else:
            self._conn.execute(
                """
                UPDATE projects
                SET summary = ?, summary_meta_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (summary, json.dumps(summary_meta), utc_now_iso(), project_id),
            )
        self._conn.commit()

    @serialized
    def project_turns_since(
        self,
        project_id: str,
        *,
        after_turn_id: str = "",
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        """Return project turns newest-first, stopping before after_turn_id cursor."""
        rows = self._conn.execute(
            """
            SELECT t.*
            FROM turns t
            JOIN question_groups g ON g.id = t.question_group_id
            WHERE g.project_id = ?
              AND t.status IN ('success', 'uncertain', 'error', 'cancelled')
            ORDER BY t.created_at DESC, t.id DESC
            LIMIT ?
            """,
            (project_id, limit),
        ).fetchall()
        turns = [self._turn_from_row(r) for r in rows]
        if not after_turn_id:
            return turns
        filtered: list[dict[str, Any]] = []
        for t in turns:
            if t.get("id") == after_turn_id:
                break
            filtered.append(t)
        return filtered

    @serialized
    def create_question_group(self, project_id: str, label: str = "") -> dict[str, Any]:
        group_id = uuid.uuid4().hex[:12]
        now = utc_now_iso()
        self._conn.execute(
            "INSERT INTO question_groups(id, project_id, created_at, label) VALUES (?,?,?,?)",
            (group_id, project_id, now, label or f"q-{now[:19]}"),
        )
        self._conn.commit()
        return {"id": group_id, "project_id": project_id, "created_at": now, "label": label}

    @serialized
    def ensure_project_and_group(self) -> tuple[dict[str, Any], dict[str, Any]]:
        project_id, group_id = self.get_active()
        if not project_id:
            created = self.create_project()
            project = self.get_project(created["id"])
            assert project is not None
            return project, created["group"]
        project = self.get_project(project_id)
        assert project is not None
        if not group_id:
            group = self.create_question_group(project_id)
            self.set_active(project_id, group["id"])
            return project, group
        row = self._conn.execute(
            "SELECT * FROM question_groups WHERE id = ?", (group_id,)
        ).fetchone()
        if not row:
            group = self.create_question_group(project_id)
            self.set_active(project_id, group["id"])
            return project, group
        return project, dict(row)

    @serialized
    def insert_turn(self, **fields: Any) -> dict[str, Any]:
        turn_id = fields.get("id") or uuid.uuid4().hex[:12]
        created_at = fields.get("created_at") or utc_now_iso()
        image_paths = fields.get("image_paths") or []
        meta = fields.get("meta") or {}
        self._conn.execute(
            """
            INSERT INTO turns(
                id, question_group_id, parent_turn_id, action_id, kind, status,
                user_text, answer, image_paths_json, model, latency_ms, bytes_uploaded,
                image_count, telegram_message_id, delivered_clipboard, delivered_telegram,
                prompt_version, meta_json, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                turn_id,
                fields["question_group_id"],
                fields.get("parent_turn_id"),
                fields.get("action_id"),
                fields["kind"],
                fields["status"],
                fields.get("user_text"),
                fields.get("answer"),
                json.dumps(image_paths),
                fields.get("model"),
                fields.get("latency_ms"),
                fields.get("bytes_uploaded"),
                fields.get("image_count", len(image_paths)),
                fields.get("telegram_message_id"),
                1 if fields.get("delivered_clipboard") else 0,
                1 if fields.get("delivered_telegram") else 0,
                fields.get("prompt_version"),
                json.dumps(meta),
                created_at,
            ),
        )
        self._conn.commit()
        return self.get_turn(turn_id)  # type: ignore[return-value]

    @serialized
    def update_turn(self, turn_id: str, **fields: Any) -> None:
        allowed = {
            "status",
            "answer",
            "user_text",
            "latency_ms",
            "bytes_uploaded",
            "image_count",
            "telegram_message_id",
            "delivered_clipboard",
            "delivered_telegram",
            "prompt_version",
            "meta_json",
            "image_paths_json",
            "parent_turn_id",
        }
        sets = []
        values: list[Any] = []
        for key, value in fields.items():
            if key == "image_paths":
                sets.append("image_paths_json = ?")
                values.append(json.dumps(value))
            elif key == "meta":
                sets.append("meta_json = ?")
                values.append(json.dumps(value))
            elif key == "delivered_clipboard":
                sets.append("delivered_clipboard = ?")
                values.append(1 if value else 0)
            elif key == "delivered_telegram":
                sets.append("delivered_telegram = ?")
                values.append(1 if value else 0)
            elif key in allowed:
                sets.append(f"{key} = ?")
                values.append(value)
        if not sets:
            return
        values.append(turn_id)
        self._conn.execute(f"UPDATE turns SET {', '.join(sets)} WHERE id = ?", values)
        self._conn.commit()

    @serialized
    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        return self._turn_from_row(row) if row else None

    def _turn_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["image_paths"] = json.loads(data.pop("image_paths_json") or "[]")
        data["meta"] = json.loads(data.pop("meta_json") or "{}")
        data["delivered_clipboard"] = bool(data.get("delivered_clipboard"))
        data["delivered_telegram"] = bool(data.get("delivered_telegram"))
        return data

    @serialized
    def latest_answer_turn(self, question_group_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            """
            SELECT * FROM turns
            WHERE question_group_id = ?
              AND status IN ('success', 'uncertain')
              AND kind IN ('capture','multi_capture','followup','followup_with_capture','retry','explain')
              AND answer IS NOT NULL
            ORDER BY created_at DESC LIMIT 1
            """,
            (question_group_id,),
        ).fetchone()
        return self._turn_from_row(row) if row else None

    @serialized
    def latest_turn(self, question_group_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            """
            SELECT * FROM turns
            WHERE question_group_id = ? AND status != 'superseded'
            ORDER BY created_at DESC LIMIT 1
            """,
            (question_group_id,),
        ).fetchone()
        return self._turn_from_row(row) if row else None

    @serialized
    def turns_for_group(self, question_group_id: str, limit: int = 8) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM turns
            WHERE question_group_id = ? AND status != 'superseded'
            ORDER BY created_at DESC LIMIT ?
            """,
            (question_group_id, limit),
        ).fetchall()
        return [self._turn_from_row(r) for r in rows]

    @serialized
    def prior_group_digests(self, project_id: str, exclude_group_id: str, limit: int = 8) -> list[str]:
        rows = self._conn.execute(
            """
            SELECT g.id, g.label, t.answer
            FROM question_groups g
            LEFT JOIN turns t ON t.id = (
                SELECT id FROM turns
                WHERE question_group_id = g.id
                  AND status IN ('success', 'uncertain')
                  AND answer IS NOT NULL
                ORDER BY created_at DESC LIMIT 1
            )
            WHERE g.project_id = ? AND g.id != ?
            ORDER BY g.created_at DESC
            LIMIT ?
            """,
            (project_id, exclude_group_id, limit),
        ).fetchall()
        digests = []
        for row in rows:
            answer = (row["answer"] or "").replace("\n", " ")[:120]
            digests.append(f"{row['label']}: {answer}" if answer else f"{row['label']}: (no answer)")
        return digests

    @serialized
    def find_turn_by_telegram_message_id(self, message_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM turns WHERE telegram_message_id = ? ORDER BY created_at DESC LIMIT 1",
            (message_id,),
        ).fetchone()
        return self._turn_from_row(row) if row else None

    @serialized
    def supersede_turn(self, turn_id: str) -> None:
        self.update_turn(turn_id, status="superseded")

    @serialized
    def get_telegram_offset(self) -> int:
        row = self._conn.execute(
            "SELECT update_offset FROM telegram_state WHERE id = 1"
        ).fetchone()
        return int(row["update_offset"]) if row else 0

    @serialized
    def set_telegram_offset(self, offset: int) -> None:
        self._conn.execute(
            "UPDATE telegram_state SET update_offset = ? WHERE id = 1", (offset,)
        )
        self._conn.commit()

    @serialized
    def wipe_project(self, project_id: str) -> None:
        groups = self._conn.execute(
            "SELECT id FROM question_groups WHERE project_id = ?", (project_id,)
        ).fetchall()
        for g in groups:
            self._conn.execute("DELETE FROM turns WHERE question_group_id = ?", (g["id"],))
        self._conn.execute("DELETE FROM question_groups WHERE project_id = ?", (project_id,))
        self._conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        active_p, active_g = self.get_active()
        if active_p == project_id:
            self.set_active(None, None)
        self._conn.commit()

    @serialized
    def wipe_all(self) -> None:
        self._conn.execute("DELETE FROM turns")
        self._conn.execute("DELETE FROM question_groups")
        self._conn.execute("DELETE FROM projects")
        self.set_active(None, None)
        self._conn.commit()

    @serialized
    def prune_older_than(self, days: int) -> int:
        cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
        # ISO compare works for UTC isoformat
        cutoff_iso = datetime.fromtimestamp(cutoff, tz=timezone.utc).isoformat()
        rows = self._conn.execute(
            "SELECT id FROM turns WHERE created_at < ?", (cutoff_iso,)
        ).fetchall()
        for row in rows:
            self._conn.execute("DELETE FROM turns WHERE id = ?", (row["id"],))
        # Drop empty question groups (no remaining turns).
        empty_groups = self._conn.execute(
            """
            SELECT g.id FROM question_groups g
            LEFT JOIN turns t ON t.question_group_id = g.id
            GROUP BY g.id
            HAVING COUNT(t.id) = 0
            """
        ).fetchall()
        for g in empty_groups:
            self._conn.execute("DELETE FROM question_groups WHERE id = ?", (g["id"],))
        # Archive projects with no groups left.
        empty_projects = self._conn.execute(
            """
            SELECT p.id FROM projects p
            LEFT JOIN question_groups g ON g.project_id = p.id
            GROUP BY p.id
            HAVING COUNT(g.id) = 0 AND p.status = 'active'
            """
        ).fetchall()
        for p in empty_projects:
            self._conn.execute(
                "UPDATE projects SET status = 'archived', updated_at = ? WHERE id = ?",
                (utc_now_iso(), p["id"]),
            )
        active_p, active_g = self.get_active()
        if active_g:
            exists = self._conn.execute(
                "SELECT 1 FROM question_groups WHERE id = ?", (active_g,)
            ).fetchone()
            if not exists:
                self.set_active(active_p if active_p else None, None)
        self._conn.commit()
        return len(rows)
