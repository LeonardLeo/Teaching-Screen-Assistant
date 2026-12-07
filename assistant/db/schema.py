SCHEMA_VERSION = 2

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    summary_meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS question_groups (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(project_id) REFERENCES projects(id)
);

CREATE TABLE IF NOT EXISTS turns (
    id TEXT PRIMARY KEY,
    question_group_id TEXT NOT NULL,
    parent_turn_id TEXT,
    action_id TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    user_text TEXT,
    answer TEXT,
    image_paths_json TEXT NOT NULL DEFAULT '[]',
    model TEXT,
    latency_ms INTEGER,
    bytes_uploaded INTEGER,
    image_count INTEGER DEFAULT 0,
    telegram_message_id INTEGER,
    delivered_clipboard INTEGER DEFAULT 0,
    delivered_telegram INTEGER DEFAULT 0,
    prompt_version TEXT,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY(question_group_id) REFERENCES question_groups(id)
);

CREATE TABLE IF NOT EXISTS active_pointer (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    project_id TEXT,
    question_group_id TEXT
);

CREATE TABLE IF NOT EXISTS telegram_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    update_offset INTEGER NOT NULL DEFAULT 0
);
"""

MIGRATIONS: dict[int, list[str]] = {
    2: [
        "ALTER TABLE projects ADD COLUMN summary_meta_json TEXT NOT NULL DEFAULT '{}'",
    ],
}
