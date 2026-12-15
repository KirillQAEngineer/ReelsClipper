"""Хранилище задач, этапов и публикаций: SQLite через stdlib ``sqlite3`` в режиме WAL.

Этап считается готовым, только если в БД он ``done`` и все его выходы существуют на диске
(research.md R9 фичи 001). Выходы хранятся относительно ``job_dir``. Время хранится строкой
ISO 8601 в UTC, поэтому сравнение строк в SQL совпадает со сравнением моментов времени.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reelsclipper.models import (
    DEFAULT_ACCOUNT,
    STAGES,
    Banner,
    IgAccount,
    IgAccountStatus,
    Job,
    JobKind,
    JobMode,
    JobStatus,
    Post,
    PostKind,
    PostStatus,
    Publication,
    PublicationStatus,
    PublicationTemplate,
    Stage,
    StageRun,
    StageStatus,
    Story,
    StoryStatus,
    TemplateBody,
    TgPost,
    TgStatus,
    TtPost,
    TtStatus,
    YtPost,
    YtStatus,
    utcnow,
)
from reelsclipper.secrets import mask

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    source_key    TEXT,
    job_dir       TEXT NOT NULL,
    mode          TEXT NOT NULL,
    status        TEXT NOT NULL,
    current_stage TEXT,
    error         TEXT,
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT
);
CREATE INDEX IF NOT EXISTS jobs_source_key ON jobs(source_key);
CREATE TABLE IF NOT EXISTS stages (
    job_id      TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    stage       TEXT NOT NULL,
    status      TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT,
    outputs     TEXT NOT NULL DEFAULT '[]',
    error       TEXT,
    PRIMARY KEY (job_id, stage)
);
CREATE TABLE IF NOT EXISTS ig_accounts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ig_user_id       TEXT NOT NULL UNIQUE,
    username         TEXT NOT NULL,
    account_type     TEXT NOT NULL,
    token_issued_at  TEXT NOT NULL,
    token_expires_at TEXT NOT NULL,
    status           TEXT NOT NULL,
    is_default       INTEGER NOT NULL DEFAULT 0,
    last_warned_at   TEXT,
    stories_enabled  INTEGER NOT NULL DEFAULT 0,
    tg_chat_id       TEXT,
    tg_chat_title    TEXT,
    tg_linked_at     TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ig_accounts_one_default
    ON ig_accounts(is_default) WHERE is_default = 1;
CREATE TABLE IF NOT EXISTS banners (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL,
    image       TEXT,
    text        TEXT,
    style       TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS publications (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    clip_index      INTEGER NOT NULL,
    slot_at         TEXT NOT NULL,
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    started_at      TEXT,
    container_id    TEXT,
    media_id        TEXT,
    permalink       TEXT,
    published_at    TEXT,
    caught_up       INTEGER NOT NULL DEFAULT 0,
    error           TEXT,
    queued_at       TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (job_id, clip_index)
);
CREATE INDEX IF NOT EXISTS publications_slot ON publications(status, slot_at);
CREATE TABLE IF NOT EXISTS stories (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    publication_id  INTEGER NOT NULL UNIQUE REFERENCES publications(id) ON DELETE CASCADE,
    account_id      INTEGER REFERENCES ig_accounts(id) ON DELETE CASCADE,
    due_at          TEXT NOT NULL,
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    container_id    TEXT,
    media_id        TEXT,
    published_at    TEXT,
    error           TEXT,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS stories_due ON stories(status, due_at);
CREATE TABLE IF NOT EXISTS owner_prefs (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spin_picks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    clip        INTEGER NOT NULL,
    field       TEXT NOT NULL,
    group_key   TEXT NOT NULL,
    account_key TEXT NOT NULL,
    idx         INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (job_id, clip, field, group_key)
);
CREATE INDEX IF NOT EXISTS spin_picks_last ON spin_picks(account_key, field, group_key, id);
CREATE TABLE IF NOT EXISTS tg_posts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    publication_id INTEGER NOT NULL UNIQUE REFERENCES publications(id) ON DELETE CASCADE,
    chat_id        TEXT NOT NULL,
    status         TEXT NOT NULL,
    message_id     INTEGER,
    sent_at        TEXT,
    error          TEXT,
    updated_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS yt_posts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    publication_id INTEGER NOT NULL UNIQUE REFERENCES publications(id) ON DELETE CASCADE,
    channel_id     TEXT NOT NULL,
    status         TEXT NOT NULL,
    video_id       TEXT,
    sent_at        TEXT,
    error          TEXT,
    attempts       INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hashtag_queries (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES ig_accounts(id) ON DELETE CASCADE,
    tag        TEXT NOT NULL,
    queried_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS hashtag_queries_acc ON hashtag_queries(account_id, queried_at);
CREATE TABLE IF NOT EXISTS dm_rules (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES ig_accounts(id) ON DELETE CASCADE,
    keywords   TEXT NOT NULL,
    reply      TEXT NOT NULL,
    human      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS dm_replies (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES ig_accounts(id) ON DELETE CASCADE,
    message_id TEXT NOT NULL,
    sender_id  TEXT NOT NULL,
    rule_id    INTEGER,
    status     TEXT NOT NULL,
    text       TEXT,
    error      TEXT,
    replied_at TEXT NOT NULL,
    UNIQUE (account_id, message_id)
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    role       TEXT NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tt_posts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    publication_id INTEGER NOT NULL UNIQUE REFERENCES publications(id) ON DELETE CASCADE,
    open_id        TEXT NOT NULL,
    mode           TEXT NOT NULL DEFAULT 'draft',
    status         TEXT NOT NULL,
    publish_id     TEXT,
    sent_at        TEXT,
    error          TEXT,
    attempts       INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS templates (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_key TEXT NOT NULL,
    name        TEXT NOT NULL,
    version     INTEGER NOT NULL DEFAULT 1,
    is_default  INTEGER NOT NULL DEFAULT 0,
    body        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (account_key, name)
);
CREATE UNIQUE INDEX IF NOT EXISTS templates_one_default
    ON templates(account_key) WHERE is_default = 1;
CREATE TABLE IF NOT EXISTS analytics_channels (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  INTEGER NOT NULL REFERENCES ig_accounts(id) ON DELETE CASCADE,
    username    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'new',
    error       TEXT,
    updated_at  TEXT,
    UNIQUE (account_id, username)
);
CREATE TABLE IF NOT EXISTS channel_media (
    channel_id  INTEGER NOT NULL REFERENCES analytics_channels(id) ON DELETE CASCADE,
    media_id    TEXT NOT NULL,
    permalink   TEXT NOT NULL,
    thumb       TEXT NOT NULL,
    caption     TEXT NOT NULL,
    posted_at   TEXT,
    likes       INTEGER,
    comments    INTEGER,
    views       INTEGER,
    PRIMARY KEY (channel_id, media_id)
);
CREATE TABLE IF NOT EXISTS media_stats (
    media_id    TEXT PRIMARY KEY,
    likes       INTEGER,
    comments    INTEGER,
    views       INTEGER,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id   INTEGER REFERENCES ig_accounts(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    caption      TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL,
    slot_at      TEXT NOT NULL,
    container_id TEXT,
    media_id     TEXT,
    permalink    TEXT,
    attempts     INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    created_at   TEXT NOT NULL,
    published_at TEXT,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_due ON posts(status, slot_at);
CREATE TABLE IF NOT EXISTS post_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id      INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    file         TEXT NOT NULL,
    kind         TEXT NOT NULL,
    duration     REAL,
    container_id TEXT,
    UNIQUE(post_id, position)
);
"""
JOB_COLUMNS_V3 = (
    ("account_key", f"TEXT NOT NULL DEFAULT '{DEFAULT_ACCOUNT}'"),
    ("template_id", "INTEGER"),
    ("content_type", "TEXT NOT NULL DEFAULT 'other'"),
    ("kind", "TEXT NOT NULL DEFAULT 'link'"),
)
PUBLICATION_COLUMNS_V4 = (
    ("account_id", "INTEGER REFERENCES ig_accounts(id) ON DELETE SET NULL"),
    ("fixed", "INTEGER NOT NULL DEFAULT 0"),
)

# Версия схемы (PRAGMA user_version): 1 = фича 001, 2 = фича 002 (этап prepare, публикации),
# 3 = фича 004 (шаблоны, аккаунт и шаблон задачи), 4 = фича 005 (несколько аккаунтов,
# баннеры, аккаунт и точное время у публикации, вид задачи), 5 = окно аккаунта (#114:
# статистика опубликованных Reels ``media_stats``), 6 = «Аналитика» (#115: каналы
# ``analytics_channels`` и их ролики ``channel_media``),
# 7 = автосторис (#116: ``stories``, ``stories_enabled`` у аккаунта),
# 8 = Telegram (#109: канал у аккаунта, ``tg_posts``),
# 9 = спинтакс (#132: выбранные варианты ``spin_picks``),
# 10 = уведомления владельцу в Telegram (#133: настройки ``owner_prefs``),
# 11 = здоровье аккаунтов (#134: ``token_checked_at``, ``token_problem`` у аккаунта),
# 12 = YouTube Shorts (#142: канал у аккаунта ``yt_*``, таблица ``yt_posts``),
# 13 = карусели и фото-сторис (#154: ``posts``, ``post_items``),
# 14 = TikTok (#164: аккаунт ``tt_*`` у аккаунта Instagram, таблица ``tt_posts``),
# 15 = хештеги (#171: журнал поиска по хештегу ``hashtag_queries``),
# 16 = автоответ в Директе (#172: правила ``dm_rules``, ответы ``dm_replies``),
# 17 = чат-помощник (#174: история ``chat_messages``).
SCHEMA_VERSION = 17
INFLIGHT = (
    PublicationStatus.UPLOADING,
    PublicationStatus.PROCESSING,
    PublicationStatus.PUBLISHING,
)
ACCOUNT_COLUMNS_V7 = [("stories_enabled", "INTEGER NOT NULL DEFAULT 0")]
ACCOUNT_COLUMNS_V8 = [
    ("tg_chat_id", "TEXT"),
    ("tg_chat_title", "TEXT"),
    ("tg_linked_at", "TEXT"),
]
ACCOUNT_COLUMNS_V11 = [("token_checked_at", "TEXT"), ("token_problem", "TEXT")]
ACCOUNT_COLUMNS_V12 = [
    ("yt_channel_id", "TEXT"),
    ("yt_channel_title", "TEXT"),
    ("yt_linked_at", "TEXT"),
    ("yt_privacy", "TEXT NOT NULL DEFAULT 'public'"),
    ("yt_category", "TEXT NOT NULL DEFAULT '24'"),
    ("yt_problem", "TEXT"),
]
ACCOUNT_COLUMNS_V14 = [
    ("tt_open_id", "TEXT"),
    ("tt_display_name", "TEXT"),
    ("tt_linked_at", "TEXT"),
    ("tt_mode", "TEXT NOT NULL DEFAULT 'draft'"),
    ("tt_privacy", "TEXT NOT NULL DEFAULT 'SELF_ONLY'"),
    ("tt_problem", "TEXT"),
]
_TT_FIELDS = ("status", "publish_id", "sent_at", "error", "attempts", "open_id", "mode")
_TG_FIELDS = ("status", "message_id", "sent_at", "error", "chat_id")
_YT_FIELDS = ("status", "video_id", "sent_at", "error", "attempts", "channel_id")
_STORY_FIELDS = (
    "status",
    "attempts",
    "next_attempt_at",
    "container_id",
    "media_id",
    "published_at",
    "error",
)
_POST_FIELDS = (
    "caption",
    "status",
    "slot_at",
    "container_id",
    "media_id",
    "permalink",
    "attempts",
    "error",
    "published_at",
)
_PUB_FIELDS = (
    "slot_at",
    "status",
    "attempts",
    "next_attempt_at",
    "started_at",
    "container_id",
    "media_id",
    "permalink",
    "published_at",
    "caught_up",
    "error",
    "account_id",
    "fixed",
)

# Разрешённые переходы статуса задачи (data-model.md › Job, «Переходы статуса»).
JOB_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.CREATED: frozenset({JobStatus.RUNNING, JobStatus.FAILED}),
    JobStatus.RUNNING: frozenset(
        {JobStatus.DONE, JobStatus.FAILED, JobStatus.WAITING_SELECTION, JobStatus.RUNNING}
    ),
    JobStatus.WAITING_SELECTION: frozenset({JobStatus.RUNNING, JobStatus.FAILED}),
    JobStatus.FAILED: frozenset({JobStatus.RUNNING}),
    # Перевыбор или перезапуск этапа с --force в готовой задаче.
    JobStatus.DONE: frozenset({JobStatus.RUNNING}),
}


class StoreError(RuntimeError):
    pass


class JobNotFound(StoreError):
    pass


class InvalidTransition(StoreError):
    pass


class TemplateNotFound(StoreError):
    pass


class TemplateConflict(StoreError):
    """Нарушено правило шаблонов: повтор имени, удаление основного."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class BrokenTemplate(StoreError):
    pass


class BannerNotFound(StoreError):
    pass


class BannerConflict(StoreError):
    pass


class AccountNotFound(StoreError):
    pass


class ChannelNotFound(StoreError):
    pass


class ChannelConflict(StoreError):
    """Канал уже в списке этого аккаунта."""


def new_job_id(now: datetime | None = None) -> str:
    """``YYYYMMDD-HHMMSS-<6 hex>``: без названия и ID ролика (FR-018)."""
    ts = (now or utcnow()).strftime("%Y%m%d-%H%M%S")
    return f"{ts}-{secrets.token_hex(3)}"


def _dt(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


class Store:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)
        self._add_columns()
        self._migrate()

    def _add_columns(self) -> None:
        """Колонки фич 004–005 (ALTER TABLE, если база создана раньше)."""
        for table, columns in (
            ("jobs", JOB_COLUMNS_V3),
            ("publications", PUBLICATION_COLUMNS_V4),
            (
                "ig_accounts",
                ACCOUNT_COLUMNS_V7
                + ACCOUNT_COLUMNS_V8
                + ACCOUNT_COLUMNS_V11
                + ACCOUNT_COLUMNS_V12
                + ACCOUNT_COLUMNS_V14,
            ),
        ):
            have = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in columns:
                if name not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        self._move_single_account()

    def _move_single_account(self) -> None:
        """Фича 005: строка ``ig_account`` (один аккаунт) становится основным в ``ig_accounts``."""
        old = self._row("SELECT name FROM sqlite_master WHERE type='table' AND name='ig_account'")
        if old is None:
            return
        with self._tx() as c:
            c.execute(
                "INSERT OR IGNORE INTO ig_accounts (ig_user_id, username, account_type,"
                " token_issued_at, token_expires_at, status, is_default, last_warned_at)"
                " SELECT ig_user_id, username, account_type, token_issued_at,"
                " token_expires_at, status, 1, last_warned_at FROM ig_account"
            )
            c.execute("DROP TABLE ig_account")

    def _migrate(self) -> None:
        """Догоняет базу старой версии: у задач появляются строки новых этапов.

        Новый этап получает ``pending``; готовые задачи остаются ``done``, этап можно
        выполнить командой ``stage`` (data-model.md фичи 002 › Stage).
        """
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version >= SCHEMA_VERSION:
            return
        with self._tx() as c:
            for (job_id,) in c.execute("SELECT id FROM jobs").fetchall():
                c.executemany(
                    "INSERT OR IGNORE INTO stages (job_id, stage, status) VALUES (?, ?, ?)",
                    [(job_id, st.value, StageStatus.PENDING.value) for st in STAGES],
                )
            if version < 3:
                # Фича 004: задачи до шаблонов принадлежат текущему аккаунту.
                c.execute("UPDATE jobs SET account_key = ?", (self.current_account_key(),))
            c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    # --- поиск по хештегу (#171) ------------------------------------------------------

    def hashtag_add(self, account_id: int, tag: str, at: datetime) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO hashtag_queries (account_id, tag, queried_at) VALUES (?, ?, ?)",
                (account_id, tag, _dt(at)),
            )

    def hashtag_recent(self, account_id: int, since: datetime) -> dict[str, datetime]:
        """Хештеги, которые аккаунт искал с ``since``: тег -> время первого запроса."""
        rows = self._conn.execute(
            "SELECT tag, MIN(queried_at) AS first FROM hashtag_queries"
            " WHERE account_id = ? AND queried_at >= ? GROUP BY tag",
            (account_id, _dt(since)),
        ).fetchall()
        return {str(r["tag"]): datetime.fromisoformat(r["first"]) for r in rows}

    # --- автоответ в Директе (#172) ----------------------------------------------------

    def dm_rules(self, account_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, keywords, reply, human FROM dm_rules WHERE account_id = ? ORDER BY id",
            (account_id,),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "keywords": [k for k in str(r["keywords"]).split("\n") if k],
                "reply": r["reply"],
                "human": bool(r["human"]),
            }
            for r in rows
        ]

    def dm_add_rule(self, account_id: int, keywords: list[str], reply: str, human: bool) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO dm_rules (account_id, keywords, reply, human) VALUES (?, ?, ?, ?)",
                (account_id, "\n".join(keywords), reply, int(human)),
            )
        return int(cur.lastrowid or 0)

    def dm_remove_rule(self, account_id: int, rule_id: int) -> bool:
        with self._tx() as c:
            cur = c.execute(
                "DELETE FROM dm_rules WHERE id = ? AND account_id = ?", (rule_id, account_id)
            )
        return bool(cur.rowcount)

    def dm_reply_exists(self, account_id: int, message_id: str) -> bool:
        return (
            self._row(
                "SELECT 1 FROM dm_replies WHERE account_id = ? AND message_id = ?",
                account_id,
                message_id,
            )
            is not None
        )

    def dm_reply_add(
        self,
        account_id: int,
        message_id: str,
        sender_id: str,
        rule_id: int | None,
        status: str,
        text: str | None,
        error: str | None,
        at: datetime,
    ) -> bool:
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO dm_replies (account_id, message_id, sender_id, rule_id,"
                " status, text, error, replied_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    account_id,
                    message_id,
                    sender_id,
                    rule_id,
                    status,
                    text,
                    mask(error) if error else None,
                    _dt(at),
                ),
            )
        return bool(cur.rowcount)

    def dm_reply_finish(
        self, account_id: int, message_id: str, status: str, error: str | None
    ) -> None:
        with self._tx() as c:
            c.execute(
                "UPDATE dm_replies SET status = ?, error = ?"
                " WHERE account_id = ? AND message_id = ?",
                (status, mask(error) if error else None, account_id, message_id),
            )

    def dm_count_sent_since(self, account_id: int, since: datetime) -> int:
        row = self._row(
            "SELECT COUNT(*) AS n FROM dm_replies WHERE account_id = ? AND status = 'sent'"
            " AND replied_at >= ?",
            account_id,
            _dt(since),
        )
        return int(row["n"]) if row else 0

    def dm_recent(self, account_id: int, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT message_id, sender_id, rule_id, status, text, error, replied_at"
            " FROM dm_replies WHERE account_id = ? ORDER BY id DESC LIMIT ?",
            (account_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- чат-помощник (#174) -----------------------------------------------------------

    def chat_add(self, role: str, text: str, at: datetime) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO chat_messages (role, text, created_at) VALUES (?, ?, ?)",
                (role, mask(text), _dt(at)),
            )
            # История хранится ограниченно: последние 200 сообщений.
            c.execute(
                "DELETE FROM chat_messages WHERE id <= (SELECT MAX(id) FROM chat_messages) - 200"
            )
        return int(cur.lastrowid or 0)

    def chat_history(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, role, text, created_at FROM chat_messages ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def chat_clear(self) -> None:
        with self._tx() as c:
            c.execute("DELETE FROM chat_messages")

    # --- настройки владельца (#133) ---------------------------------------------------

    def pref_get(self, key: str) -> str | None:
        row = self._row("SELECT value FROM owner_prefs WHERE key = ?", key)
        return str(row["value"]) if row is not None else None

    def pref_set(self, key: str, value: str | None) -> None:
        with self._tx() as c:
            if value is None:
                c.execute("DELETE FROM owner_prefs WHERE key = ?", (key,))
            else:
                c.execute(
                    "INSERT INTO owner_prefs (key, value) VALUES (?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )

    def prefs(self, prefix: str = "") -> dict[str, str]:
        rows = self._conn.execute(
            "SELECT key, value FROM owner_prefs WHERE key LIKE ?", (prefix + "%",)
        ).fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}

    # --- спинтакс (#132) ------------------------------------------------------------

    def spin_get(self, job_id: str, clip: int, field: str, key: str) -> int | None:
        row = self._row(
            "SELECT idx FROM spin_picks WHERE job_id = ? AND clip = ? AND field = ?"
            " AND group_key = ?",
            job_id,
            clip,
            field,
            key,
        )
        return int(row["idx"]) if row is not None else None

    def spin_last(self, account_key: str, field: str, key: str) -> int | None:
        """Вариант, выбранный в этой группе последним у аккаунта (любая задача и клип)."""
        row = self._row(
            "SELECT idx FROM spin_picks WHERE account_key = ? AND field = ? AND group_key = ?"
            " ORDER BY id DESC LIMIT 1",
            account_key,
            field,
            key,
        )
        return int(row["idx"]) if row is not None else None

    def spin_put(
        self, job_id: str, clip: int, field: str, key: str, account_key: str, idx: int
    ) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO spin_picks (job_id, clip, field, group_key, account_key,"
                " idx, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (job_id, clip, field, key, account_key, idx, _dt(utcnow())),
            )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    # --- задачи ---------------------------------------------------------------------

    def create_job(
        self,
        url: str,
        jobs_dir: Path,
        mode: JobMode = JobMode.AUTO,
        source_key: str | None = None,
        template_id: int | None = None,
        content_type: str = "other",
        kind: JobKind = JobKind.LINK,
        account_key: str | None = None,
    ) -> Job:
        job_id = new_job_id()
        while self._row("SELECT 1 FROM jobs WHERE id = ?", job_id) is not None:
            job_id = new_job_id()
        job = Job(
            id=job_id,
            url=url,
            source_key=source_key,
            job_dir=jobs_dir / job_id,
            mode=mode,
            account_key=account_key or self.current_account_key(),
            template_id=template_id,
            content_type=content_type,
            kind=kind,
        )
        with self._tx() as c:
            c.execute(
                "INSERT INTO jobs (id, url, source_key, job_dir, mode, status, created_at,"
                " account_key, template_id, content_type, kind)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job.id,
                    job.url,
                    job.source_key,
                    str(job.job_dir),
                    job.mode.value,
                    job.status.value,
                    _dt(job.created_at),
                    job.account_key,
                    job.template_id,
                    job.content_type.value,
                    job.kind.value,
                ),
            )
            c.executemany(
                "INSERT INTO stages (job_id, stage, status) VALUES (?, ?, ?)",
                [(job.id, s.value, StageStatus.PENDING.value) for s in STAGES],
            )
        return job

    def get_job(self, job_id: str) -> Job:
        row = self._row("SELECT * FROM jobs WHERE id = ?", job_id)
        if row is None:
            raise JobNotFound(f"Задача не найдена: {job_id}")
        return self._job(row)

    def find_by_source_key(self, source_key: str) -> Job | None:
        row = self._row(
            "SELECT * FROM jobs WHERE source_key = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            source_key,
        )
        return self._job(row) if row is not None else None

    def find_by_dir(self, job_dir: Path) -> Job | None:
        row = self._row("SELECT * FROM jobs WHERE job_dir = ?", str(job_dir))
        return self._job(row) if row is not None else None

    def last_job(self) -> Job | None:
        row = self._row("SELECT * FROM jobs ORDER BY created_at DESC, id DESC LIMIT 1")
        return self._job(row) if row is not None else None

    def list_jobs(self, limit: int = 20) -> list[Job]:
        rows = self._conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._job(r) for r in rows]

    def delete_job(self, job_id: str) -> None:
        """Удаляет задачу; этапы и публикации уходят каскадом (папку чистит вызывающий)."""
        with self._tx() as c:
            cur = c.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        if cur.rowcount == 0:
            raise JobNotFound(f"Задача не найдена: {job_id}")

    def update_job(self, job_id: str, **fields: Any) -> Job:
        """Меняет поля задачи; смена ``status`` проверяется по таблице переходов."""
        job = self.get_job(job_id)
        new_status = fields.get("status")
        if new_status is not None:
            new_status = JobStatus(new_status)
            if new_status != job.status and new_status not in JOB_TRANSITIONS[job.status]:
                raise InvalidTransition(
                    f"Недопустимый переход задачи {job.status.value} → {new_status.value}"
                )
        updated = job.model_copy(update=fields)
        updated = Job.model_validate(updated.model_dump())
        with self._tx() as c:
            c.execute(
                "UPDATE jobs SET url=?, source_key=?, job_dir=?, mode=?, status=?,"
                " current_stage=?, error=?, started_at=?, finished_at=?, account_key=?,"
                " template_id=?, content_type=? WHERE id=?",
                (
                    updated.url,
                    updated.source_key,
                    str(updated.job_dir),
                    updated.mode.value,
                    updated.status.value,
                    updated.current_stage.value if updated.current_stage else None,
                    updated.error,
                    _dt(updated.started_at),
                    _dt(updated.finished_at),
                    updated.account_key,
                    updated.template_id,
                    updated.content_type.value,
                    job_id,
                ),
            )
        return updated

    def fail_stale_running(self, message: str) -> list[str]:
        """Задачи в ``running`` без живого процесса → ``failed``.

        Живой процесс держит блокировку ``job_dir/work/.running.lock`` (Pipeline.run).

        Вызывается при старте команды: процесс, который их вёл, уже завершился.
        """
        from reelsclipper.locks import is_locked, job_lock_path

        stale = [
            r["id"]
            for r in self._conn.execute(
                "SELECT id, job_dir FROM jobs WHERE status = ?", (JobStatus.RUNNING.value,)
            ).fetchall()
            if not is_locked(job_lock_path(Path(r["job_dir"])))
        ]
        for job_id in stale:
            for run in self.get_stages(job_id):
                if run.status == StageStatus.RUNNING:
                    self.set_stage(job_id, run.stage, StageStatus.FAILED, error=message)
            self.update_job(job_id, status=JobStatus.FAILED, error=message)
        return stale

    # --- этапы ----------------------------------------------------------------------

    def get_stages(self, job_id: str) -> list[StageRun]:
        rows = self._conn.execute("SELECT * FROM stages WHERE job_id = ?", (job_id,)).fetchall()
        runs = [self._stage(r) for r in rows]
        return sorted(runs, key=lambda r: r.stage.order)

    def get_stage(self, job_id: str, stage: Stage) -> StageRun:
        row = self._row("SELECT * FROM stages WHERE job_id = ? AND stage = ?", job_id, stage.value)
        if row is None:
            raise JobNotFound(f"Задача не найдена: {job_id}")
        return self._stage(row)

    def set_stage(
        self,
        job_id: str,
        stage: Stage,
        status: StageStatus,
        outputs: list[str] | None = None,
        error: str | None = None,
    ) -> StageRun:
        current = self.get_stage(job_id, stage)
        now = utcnow()
        update: dict[str, Any] = {"status": status, "error": error}
        if status == StageStatus.RUNNING:
            update |= {"started_at": now, "finished_at": None, "outputs": []}
        elif status in (StageStatus.DONE, StageStatus.FAILED):
            update["finished_at"] = now
            if outputs is not None:
                update["outputs"] = outputs
        elif status == StageStatus.PENDING:
            update |= {"started_at": None, "finished_at": None, "outputs": []}
        run = StageRun.model_validate(current.model_copy(update=update).model_dump())
        with self._tx() as c:
            c.execute(
                "UPDATE stages SET status=?, started_at=?, finished_at=?, outputs=?, error=?"
                " WHERE job_id=? AND stage=?",
                (
                    run.status.value,
                    _dt(run.started_at),
                    _dt(run.finished_at),
                    json.dumps(run.outputs),
                    run.error,
                    job_id,
                    stage.value,
                ),
            )
        return run

    def reset_stages_from(self, job_id: str, stage: Stage) -> None:
        """Сбрасывает ``stage`` и все последующие этапы в ``pending``."""
        for s in STAGES[stage.order :]:
            self.set_stage(job_id, s, StageStatus.PENDING)

    def stage_is_done(self, job: Job, stage: Stage) -> bool:
        run = self.get_stage(job.id, stage)
        if run.status != StageStatus.DONE or not run.outputs:
            return False
        return all((job.job_dir / rel).exists() for rel in run.outputs)

    def first_unfinished_stage(self, job: Job) -> Stage | None:
        for stage in STAGES:
            if not self.stage_is_done(job, stage):
                return stage
        return None

    # --- аккаунты Instagram (фича 002, несколько с фичи 005) ------------------------------

    @staticmethod
    def _account(row: sqlite3.Row) -> IgAccount:
        data = dict(row)
        data["is_default"] = bool(data["is_default"])
        data["stories_enabled"] = bool(data.get("stories_enabled"))
        return IgAccount.model_validate(data)

    def list_accounts(self) -> list[IgAccount]:
        rows = self._conn.execute("SELECT * FROM ig_accounts ORDER BY is_default DESC, id")
        return [self._account(r) for r in rows]

    def get_account(self, account_id: int | None = None) -> IgAccount | None:
        """Аккаунт по id; без id основной (как единственный аккаунт фичи 002)."""
        if account_id is None:
            row = self._row("SELECT * FROM ig_accounts WHERE is_default = 1")
        else:
            row = self._row("SELECT * FROM ig_accounts WHERE id = ?", account_id)
        return self._account(row) if row is not None else None

    def find_account(self, ref: str) -> IgAccount | None:
        """По id, ``@username``, ``username`` или ID Instagram."""
        ref = ref.strip()
        if ref.isdigit():
            found = self.get_account(int(ref))
            if found is not None:
                return found
        row = self._row(
            "SELECT * FROM ig_accounts WHERE lower(username) = lower(?) OR ig_user_id = ?",
            ref.removeprefix("@"),
            ref,
        )
        return self._account(row) if row is not None else None

    def upsert_account(self, account: IgAccount) -> IgAccount:
        """Добавляет аккаунт или обновляет его по ID Instagram; первый становится основным."""
        account = IgAccount.model_validate(account.model_dump())
        with self._tx() as c:
            has_default = c.execute(
                "SELECT 1 FROM ig_accounts WHERE is_default = 1 AND ig_user_id != ?",
                (account.ig_user_id,),
            ).fetchone()
            existing = c.execute(
                "SELECT is_default FROM ig_accounts WHERE ig_user_id = ?", (account.ig_user_id,)
            ).fetchone()
            is_default = bool(existing["is_default"]) if existing else not has_default
            c.execute(
                "INSERT INTO ig_accounts (ig_user_id, username, account_type,"
                " token_issued_at, token_expires_at, status, is_default, last_warned_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(ig_user_id) DO UPDATE SET username=excluded.username,"
                " account_type=excluded.account_type,"
                " token_issued_at=excluded.token_issued_at,"
                " token_expires_at=excluded.token_expires_at, status=excluded.status,"
                " last_warned_at=excluded.last_warned_at,"
                # Новый токен (вход заново или обновление): старая проверка и её ошибка не в счёт.
                " token_problem = CASE WHEN excluded.token_issued_at != token_issued_at"
                " THEN NULL ELSE token_problem END,"
                " token_checked_at = CASE WHEN excluded.token_issued_at != token_issued_at"
                " THEN NULL ELSE token_checked_at END",
                (
                    account.ig_user_id,
                    account.username,
                    account.account_type.value,
                    _dt(account.token_issued_at),
                    _dt(account.token_expires_at),
                    account.status.value,
                    int(is_default),
                    _dt(account.last_warned_at),
                ),
            )
        found = self._row("SELECT * FROM ig_accounts WHERE ig_user_id = ?", account.ig_user_id)
        assert found is not None
        return self._account(found)

    def set_token_check(self, account_id: int, at: datetime, problem: str | None) -> None:
        """Итог ежесуточной проверки токена (#134); ``problem`` = ``None`` когда всё в порядке."""
        with self._tx() as c:
            c.execute(
                "UPDATE ig_accounts SET token_checked_at = ?, token_problem = ? WHERE id = ?",
                (_dt(at), problem, account_id),
            )

    def set_account_youtube(
        self,
        account_id: int,
        channel_id: str | None,
        title: str | None = None,
        linked_at: datetime | None = None,
        privacy: str = "public",
        category: str = "24",
    ) -> IgAccount:
        """Привязывает канал YouTube к аккаунту или (``channel_id=None``) снимает привязку."""
        if self.get_account(account_id) is None:
            raise AccountNotFound(f"Нет аккаунта {account_id}")
        with self._tx() as c:
            c.execute(
                "UPDATE ig_accounts SET yt_channel_id = ?, yt_channel_title = ?,"
                " yt_linked_at = ?, yt_privacy = ?, yt_category = ?, yt_problem = NULL"
                " WHERE id = ?",
                (
                    channel_id,
                    title if channel_id else None,
                    _dt(linked_at or utcnow()) if channel_id else None,
                    privacy,
                    category,
                    account_id,
                ),
            )
        account = self.get_account(account_id)
        assert account is not None
        return account

    def count_yt_sent_since(self, since: datetime) -> int:
        """Сколько видео ушло на YouTube с момента ``since`` (лимит проекта, не аккаунта)."""
        row = self._row(
            "SELECT COUNT(*) AS n FROM yt_posts WHERE status = 'sent' AND sent_at >= ?",
            _dt(since),
        )
        return int(row["n"]) if row is not None else 0

    def set_yt_problem(self, account_id: int, problem: str | None) -> None:
        """Причина, по которой YouTube аккаунта на паузе (``None`` = всё в порядке)."""
        with self._tx() as c:
            c.execute("UPDATE ig_accounts SET yt_problem = ? WHERE id = ?", (problem, account_id))

    def set_account_tiktok(
        self,
        account_id: int,
        open_id: str | None,
        name: str | None = None,
        linked_at: datetime | None = None,
        mode: str = "draft",
        privacy: str = "SELF_ONLY",
    ) -> IgAccount:
        """Привязывает аккаунт TikTok к аккаунту Instagram или (``open_id=None``) снимает."""
        if self.get_account(account_id) is None:
            raise AccountNotFound(f"Нет аккаунта {account_id}")
        with self._tx() as c:
            c.execute(
                "UPDATE ig_accounts SET tt_open_id = ?, tt_display_name = ?,"
                " tt_linked_at = ?, tt_mode = ?, tt_privacy = ?, tt_problem = NULL"
                " WHERE id = ?",
                (
                    open_id,
                    name if open_id else None,
                    _dt(linked_at or utcnow()) if open_id else None,
                    mode,
                    privacy,
                    account_id,
                ),
            )
        account = self.get_account(account_id)
        assert account is not None
        return account

    def count_tt_sent_since(self, open_id: str, mode: str, since: datetime) -> int:
        """Сколько Reels ушло в аккаунт TikTok в этом режиме с момента ``since``."""
        row = self._row(
            "SELECT COUNT(*) AS n FROM tt_posts WHERE status = 'sent' AND open_id = ?"
            " AND mode = ? AND sent_at >= ?",
            open_id,
            mode,
            _dt(since),
        )
        return int(row["n"]) if row is not None else 0

    def set_tt_problem(self, account_id: int, problem: str | None) -> None:
        """Причина, по которой TikTok аккаунта на паузе (``None`` = всё в порядке)."""
        with self._tx() as c:
            c.execute("UPDATE ig_accounts SET tt_problem = ? WHERE id = ?", (problem, account_id))

    def set_stories_enabled(self, account_id: int, enabled: bool) -> IgAccount:
        """Включатель автосторис аккаунта (#116); вход заново его не сбрасывает."""
        if self.get_account(account_id) is None:
            raise AccountNotFound(f"Нет аккаунта {account_id}")
        with self._tx() as c:
            c.execute(
                "UPDATE ig_accounts SET stories_enabled = ? WHERE id = ?",
                (int(enabled), account_id),
            )
        account = self.get_account(account_id)
        assert account is not None
        return account

    def update_account(self, account_id: int | None = None, **fields: Any) -> IgAccount:
        current = self.get_account(account_id)
        if current is None:
            raise StoreError("Instagram не подключён: reelsclipper ig login")
        fields.pop("id", None)
        fields.pop("is_default", None)
        return self.upsert_account(current.model_copy(update=fields))

    def set_default_account(self, account_id: int) -> IgAccount:
        if self.get_account(account_id) is None:
            raise AccountNotFound(f"Нет аккаунта {account_id}")
        with self._tx() as c:
            c.execute("UPDATE ig_accounts SET is_default = 0 WHERE is_default = 1")
            c.execute("UPDATE ig_accounts SET is_default = 1 WHERE id = ?", (account_id,))
        account = self.get_account(account_id)
        assert account is not None
        return account

    def delete_account(self, account_id: int | None = None) -> None:
        """Удаляет аккаунт (без id основной); основным становится самый старый из оставшихся."""
        target = self.get_account(account_id)
        if target is None:
            return
        with self._tx() as c:
            c.execute("DELETE FROM ig_accounts WHERE id = ?", (target.id,))
            if target.is_default:
                c.execute(
                    "UPDATE ig_accounts SET is_default = 1"
                    " WHERE id = (SELECT MIN(id) FROM ig_accounts)"
                )

    def set_account_telegram(
        self,
        account_id: int,
        chat_id: str | None,
        title: str | None = None,
        linked_at: datetime | None = None,
    ) -> IgAccount:
        """Привязывает канал Telegram к аккаунту или (``chat_id=None``) снимает привязку."""
        if self.get_account(account_id) is None:
            raise AccountNotFound(f"Нет аккаунта {account_id}")
        with self._tx() as c:
            c.execute(
                "UPDATE ig_accounts SET tg_chat_id = ?, tg_chat_title = ?, tg_linked_at = ?"
                " WHERE id = ?",
                (
                    chat_id,
                    title if chat_id else None,
                    _dt(linked_at or utcnow()) if chat_id else None,
                    account_id,
                ),
            )
        account = self.get_account(account_id)
        assert account is not None
        return account

    def set_account_status(
        self, status: IgAccountStatus, account_id: int | None = None
    ) -> IgAccount:
        return self.update_account(account_id, status=status)

    # --- шаблоны (фича 004) -----------------------------------------------------------

    def current_account_key(self) -> str:
        """``ig:<id>`` подключённого аккаунта, иначе ``default`` (data-model.md › AccountKey)."""
        row = self._row("SELECT ig_user_id FROM ig_accounts WHERE is_default = 1")
        return f"ig:{row['ig_user_id']}" if row is not None else DEFAULT_ACCOUNT

    def account_keys(self) -> list[str]:
        rows = self._conn.execute("SELECT DISTINCT account_key FROM templates ORDER BY 1")
        return [r[0] for r in rows]

    @staticmethod
    def _template(row: sqlite3.Row) -> PublicationTemplate:
        try:
            body = TemplateBody.model_validate_json(row["body"])
        except ValueError as exc:
            raise BrokenTemplate(f"Шаблон «{row['name']}» повреждён: {exc}") from None
        return PublicationTemplate.model_validate(
            body.model_dump()
            | {
                "id": row["id"],
                "account_key": row["account_key"],
                "name": row["name"],
                "version": row["version"],
                "is_default": bool(row["is_default"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        )

    def list_template_rows(self, account_key: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM templates WHERE account_key = ? ORDER BY is_default DESC, name",
                (account_key,),
            )
        )

    def list_templates(self, account_key: str) -> list[PublicationTemplate]:
        return [self._template(r) for r in self.list_template_rows(account_key)]

    def get_template(self, template_id: int) -> PublicationTemplate:
        row = self._row("SELECT * FROM templates WHERE id = ?", template_id)
        if row is None:
            raise TemplateNotFound(f"Шаблон не найден: {template_id}")
        return self._template(row)

    def find_template(self, account_key: str, name: str) -> PublicationTemplate | None:
        row = self._row(
            "SELECT * FROM templates WHERE account_key = ? AND name = ?", account_key, name
        )
        return self._template(row) if row is not None else None

    def default_template(self, account_key: str) -> PublicationTemplate | None:
        row = self._row(
            "SELECT * FROM templates WHERE account_key = ? AND is_default = 1", account_key
        )
        return self._template(row) if row is not None else None

    def save_template(self, tpl: PublicationTemplate) -> PublicationTemplate:
        """Создаёт (``id is None``) или обновляет шаблон; у изменённого версия +1."""
        tpl = PublicationTemplate.model_validate(tpl.model_dump())
        body = tpl.body().model_dump_json()
        now = utcnow()
        try:
            with self._tx() as c:
                if tpl.id is None:
                    first = (
                        c.execute(
                            "SELECT 1 FROM templates WHERE account_key = ?", (tpl.account_key,)
                        ).fetchone()
                        is None
                    )
                    is_default = tpl.is_default or first
                    if is_default:
                        c.execute(
                            "UPDATE templates SET is_default = 0 WHERE account_key = ?",
                            (tpl.account_key,),
                        )
                    cur = c.execute(
                        "INSERT INTO templates (account_key, name, version, is_default, body,"
                        " created_at, updated_at) VALUES (?, ?, 1, ?, ?, ?, ?)",
                        (tpl.account_key, tpl.name, int(is_default), body, _dt(now), _dt(now)),
                    )
                    new_id = cur.lastrowid
                else:
                    old = c.execute("SELECT * FROM templates WHERE id = ?", (tpl.id,)).fetchone()
                    if old is None:
                        raise TemplateNotFound(f"Шаблон не найден: {tpl.id}")
                    version = old["version"] + (1 if old["body"] != body else 0)
                    c.execute(
                        "UPDATE templates SET name = ?, body = ?, version = ?, updated_at = ?"
                        " WHERE id = ?",
                        (tpl.name, body, version, _dt(now), tpl.id),
                    )
                    new_id = tpl.id
        except sqlite3.IntegrityError:
            raise TemplateConflict(
                f"Шаблон «{tpl.name}» у этого аккаунта уже есть", "name"
            ) from None
        assert new_id is not None
        return self.get_template(new_id)

    def set_default_template(self, template_id: int) -> PublicationTemplate:
        tpl = self.get_template(template_id)
        with self._tx() as c:
            c.execute(
                "UPDATE templates SET is_default = 0 WHERE account_key = ?", (tpl.account_key,)
            )
            c.execute("UPDATE templates SET is_default = 1 WHERE id = ?", (template_id,))
        return self.get_template(template_id)

    def delete_template(self, template_id: int) -> None:
        """Удаляет шаблон; у основного основным становится самый старый из оставшихся."""
        row = self._row("SELECT is_default, account_key FROM templates WHERE id = ?", template_id)
        if row is None:
            raise TemplateNotFound(f"Шаблон не найден: {template_id}")
        heir = self._row(
            "SELECT id FROM templates WHERE account_key = ? AND id != ? ORDER BY id LIMIT 1",
            row["account_key"],
            template_id,
        )
        if heir is None:
            raise TemplateConflict("Это единственный шаблон аккаунта: сначала создай другой")
        with self._tx() as c:
            c.execute("DELETE FROM templates WHERE id = ?", (template_id,))
            c.execute("UPDATE jobs SET template_id = NULL WHERE template_id = ?", (template_id,))
            if row["is_default"]:
                c.execute("UPDATE templates SET is_default = 1 WHERE id = ?", (heir["id"],))

    def template_job_counts(self) -> dict[int, int]:
        rows = self._conn.execute(
            "SELECT template_id, COUNT(*) FROM jobs WHERE template_id IS NOT NULL"
            " GROUP BY template_id"
        )
        return {r[0]: r[1] for r in rows}

    def move_account_templates(self, src: str, dst: str) -> int:
        """Перенос шаблонов и задач ``src`` → ``dst``, если у ``dst`` шаблонов ещё нет (R6)."""
        if src == dst:
            return 0
        with self._tx() as c:
            if c.execute("SELECT 1 FROM templates WHERE account_key = ?", (dst,)).fetchone():
                return 0
            moved = c.execute(
                "UPDATE templates SET account_key = ? WHERE account_key = ?", (dst, src)
            ).rowcount
            c.execute("UPDATE jobs SET account_key = ? WHERE account_key = ?", (dst, src))
        return moved

    # --- библиотека баннеров (фича 005, US6, R6) ----------------------------------------

    @staticmethod
    def _banner(row: sqlite3.Row) -> Banner:
        return Banner.model_validate(
            {
                "id": row["id"],
                "name": row["name"],
                "kind": row["kind"],
                "image": row["image"],
                "text": row["text"],
                "style": json.loads(row["style"]),
                "created_at": row["created_at"],
            }
        )

    def add_banner(self, banner: Banner) -> Banner:
        banner = Banner.model_validate(banner.model_dump())
        if any(b.name.casefold() == banner.name.casefold() for b in self.list_banners()):
            raise BannerConflict(f"Баннер «{banner.name}» уже есть")
        try:
            with self._tx() as c:
                cur = c.execute(
                    "INSERT INTO banners (name, kind, image, text, style, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        banner.name,
                        banner.kind.value,
                        banner.image,
                        banner.text,
                        banner.style.model_dump_json(),
                        _dt(banner.created_at),
                    ),
                )
        except sqlite3.IntegrityError:
            raise BannerConflict(f"Баннер «{banner.name}» уже есть") from None
        return self.get_banner(int(cur.lastrowid or 0))

    def list_banners(self) -> list[Banner]:
        rows = self._conn.execute("SELECT * FROM banners ORDER BY name, id")
        return [self._banner(r) for r in rows]

    def get_banner(self, banner_id: int) -> Banner:
        row = self._row("SELECT * FROM banners WHERE id = ?", banner_id)
        if row is None:
            raise BannerNotFound(f"Баннер не найден: {banner_id}")
        return self._banner(row)

    def find_banner(self, ref: str) -> Banner:
        """По id или имени (без учёта регистра)."""
        if ref.isdigit():
            return self.get_banner(int(ref))
        name = " ".join(ref.split()).casefold()
        # COLLATE NOCASE в SQLite не знает кириллицу: сравниваем в Python.
        for banner in self.list_banners():
            if banner.name.casefold() == name:
                return banner
        raise BannerNotFound(f"Баннер не найден: {ref}")

    def delete_banner(self, banner_id: int) -> Banner:
        banner = self.get_banner(banner_id)
        with self._tx() as c:
            c.execute("DELETE FROM banners WHERE id = ?", (banner_id,))
        return banner

    def banner_image_used(self, image: str) -> bool:
        return self._row("SELECT 1 FROM banners WHERE image = ?", image) is not None

    # --- публикации -------------------------------------------------------------------

    def add_publications(
        self, job_id: str, slots: list[tuple[int, datetime]], account_id: int | None = None
    ) -> list[Publication]:
        """Ставит клипы задачи в очередь; уже стоящие клипы не добавляются (FR-019).

        ``account_id`` целевой аккаунт строк (фича 005); ``None`` = основной.
        """
        now = _dt(utcnow())
        added: list[Publication] = []
        with self._tx() as c:
            for clip_index, slot_at in slots:
                cur = c.execute(
                    "INSERT OR IGNORE INTO publications (job_id, clip_index, slot_at, status,"
                    " queued_at, updated_at, account_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        job_id,
                        clip_index,
                        _dt(slot_at),
                        PublicationStatus.QUEUED.value,
                        now,
                        now,
                        account_id,
                    ),
                )
                if cur.rowcount:
                    added.append(self._pub(self._one_pub(c, cur.lastrowid)))
        return added

    # --- Telegram (#109) ---------------------------------------------------------------

    @staticmethod
    def _tg_post(row: sqlite3.Row) -> TgPost:
        return TgPost.model_validate(dict(row))

    def add_tg_post(self, publication_id: int, chat_id: str) -> bool:
        """Отправка Reel в канал; повторный вызов ничего не делает (одна отправка на Reel)."""
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO tg_posts (publication_id, chat_id, status, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (publication_id, chat_id, TgStatus.PENDING.value, _dt(utcnow())),
            )
        return bool(cur.rowcount)

    def get_tg_post(self, publication_id: int) -> TgPost | None:
        row = self._row("SELECT * FROM tg_posts WHERE publication_id = ?", publication_id)
        return self._tg_post(row) if row else None

    def list_tg_posts(self, statuses: tuple[TgStatus, ...] | None = None) -> list[TgPost]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            rows = self._conn.execute(
                f"SELECT * FROM tg_posts WHERE status IN ({marks}) ORDER BY id",
                [s.value for s in statuses],
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM tg_posts ORDER BY id").fetchall()
        return [self._tg_post(r) for r in rows]

    def update_tg_post(self, post_id: int, **fields: Any) -> TgPost:
        unknown = set(fields) - set(_TG_FIELDS)
        if unknown:
            raise StoreError(f"Нельзя менять поля отправки в Telegram: {sorted(unknown)}")
        if isinstance(fields.get("error"), str):
            fields["error"] = mask(fields["error"])
        names = (*fields, "updated_at")
        values = [
            _dt(v) if isinstance(v, datetime) else v.value if hasattr(v, "value") else v
            for v in (*fields.values(), utcnow())
        ]
        sets = ", ".join(f"{f}=?" for f in names)
        with self._tx() as c:
            c.execute(f"UPDATE tg_posts SET {sets} WHERE id=?", (*values, post_id))
        row = self._row("SELECT * FROM tg_posts WHERE id = ?", post_id)
        if row is None:
            raise StoreError(f"Отправка в Telegram не найдена: {post_id}")
        return self._tg_post(row)

    # --- YouTube Shorts (#143) --------------------------------------------------------

    @staticmethod
    def _yt_post(row: sqlite3.Row) -> YtPost:
        return YtPost.model_validate(dict(row))

    def add_yt_post(self, publication_id: int, channel_id: str) -> bool:
        """Отправка Reel на канал; повторный вызов ничего не делает (одна отправка на Reel)."""
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO yt_posts (publication_id, channel_id, status, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (publication_id, channel_id, YtStatus.PENDING.value, _dt(utcnow())),
            )
        return bool(cur.rowcount)

    def get_yt_post(self, publication_id: int) -> YtPost | None:
        row = self._row("SELECT * FROM yt_posts WHERE publication_id = ?", publication_id)
        return self._yt_post(row) if row else None

    def list_yt_posts(self, statuses: tuple[YtStatus, ...] | None = None) -> list[YtPost]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            rows = self._conn.execute(
                f"SELECT * FROM yt_posts WHERE status IN ({marks}) ORDER BY id",
                [s.value for s in statuses],
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM yt_posts ORDER BY id").fetchall()
        return [self._yt_post(r) for r in rows]

    def update_yt_post(self, post_id: int, **fields: Any) -> YtPost:
        unknown = set(fields) - set(_YT_FIELDS)
        if unknown:
            raise StoreError(f"Нельзя менять поля отправки на YouTube: {sorted(unknown)}")
        if isinstance(fields.get("error"), str):
            fields["error"] = mask(fields["error"])
        names = (*fields, "updated_at")
        values = [
            _dt(v) if isinstance(v, datetime) else v.value if hasattr(v, "value") else v
            for v in (*fields.values(), utcnow())
        ]
        sets = ", ".join(f"{f}=?" for f in names)
        with self._tx() as c:
            c.execute(f"UPDATE yt_posts SET {sets} WHERE id=?", (*values, post_id))
        row = self._row("SELECT * FROM yt_posts WHERE id = ?", post_id)
        if row is None:
            raise StoreError(f"Отправка на YouTube не найдена: {post_id}")
        return self._yt_post(row)

    # --- TikTok (#164) ----------------------------------------------------------------

    @staticmethod
    def _tt_post(row: sqlite3.Row) -> TtPost:
        return TtPost.model_validate(dict(row))

    def add_tt_post(self, publication_id: int, open_id: str, mode: str) -> bool:
        """Отправка Reel в TikTok; повторный вызов ничего не делает (одна на Reel)."""
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO tt_posts (publication_id, open_id, mode, status, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (publication_id, open_id, mode, TtStatus.PENDING.value, _dt(utcnow())),
            )
        return bool(cur.rowcount)

    def get_tt_post(self, publication_id: int) -> TtPost | None:
        row = self._row("SELECT * FROM tt_posts WHERE publication_id = ?", publication_id)
        return self._tt_post(row) if row else None

    def list_tt_posts(self, statuses: tuple[TtStatus, ...] | None = None) -> list[TtPost]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            rows = self._conn.execute(
                f"SELECT * FROM tt_posts WHERE status IN ({marks}) ORDER BY id",
                [s.value for s in statuses],
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM tt_posts ORDER BY id").fetchall()
        return [self._tt_post(r) for r in rows]

    def update_tt_post(self, post_id: int, **fields: Any) -> TtPost:
        unknown = set(fields) - set(_TT_FIELDS)
        if unknown:
            raise StoreError(f"Нельзя менять поля отправки в TikTok: {sorted(unknown)}")
        if isinstance(fields.get("error"), str):
            fields["error"] = mask(fields["error"])
        names = (*fields, "updated_at")
        values = [
            _dt(v) if isinstance(v, datetime) else v.value if hasattr(v, "value") else v
            for v in (*fields.values(), utcnow())
        ]
        sets = ", ".join(f"{f}=?" for f in names)
        with self._tx() as c:
            c.execute(f"UPDATE tt_posts SET {sets} WHERE id=?", (*values, post_id))
        row = self._row("SELECT * FROM tt_posts WHERE id = ?", post_id)
        if row is None:
            raise StoreError(f"Отправка в TikTok не найдена: {post_id}")
        return self._tt_post(row)

    # --- автосторис (#116) ------------------------------------------------------------

    @staticmethod
    def _story(row: sqlite3.Row) -> Story:
        return Story.model_validate(dict(row))

    def add_story(self, publication_id: int, account_id: int | None, due_at: datetime) -> bool:
        """Сторис к Reel; повторный вызов ничего не делает (одна сторис на Reel)."""
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO stories (publication_id, account_id, due_at, status,"
                " updated_at) VALUES (?, ?, ?, ?, ?)",
                (publication_id, account_id, _dt(due_at), StoryStatus.QUEUED.value, _dt(utcnow())),
            )
        return bool(cur.rowcount)

    # --- карусели и фото-сторис (#154) -----------------------------------------------

    def _post(self, row: sqlite3.Row) -> Post:
        items = self._conn.execute(
            "SELECT * FROM post_items WHERE post_id = ? ORDER BY position", (row["id"],)
        ).fetchall()
        return Post.model_validate({**dict(row), "items": [dict(i) for i in items]})

    def add_post(
        self,
        account_id: int | None,
        kind: PostKind,
        caption: str,
        slot_at: datetime,
        items: list[tuple[str, str, float | None]],
    ) -> Post:
        """Пост с пунктами ``(файл, photo|video, длительность)``; файлы кладёт вызывающий."""
        now = _dt(utcnow())
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO posts (account_id, kind, caption, status, slot_at, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (account_id, kind.value, caption, PostStatus.QUEUED.value, _dt(slot_at), now, now),
            )
            post_id = int(cur.lastrowid or 0)
            c.executemany(
                "INSERT INTO post_items (post_id, position, file, kind, duration)"
                " VALUES (?, ?, ?, ?, ?)",
                [(post_id, i, f, k, d) for i, (f, k, d) in enumerate(items)],
            )
        return self.get_post(post_id)

    def get_post(self, post_id: int) -> Post:
        row = self._row("SELECT * FROM posts WHERE id = ?", post_id)
        if row is None:
            raise StoreError(f"Пост {post_id} не найден")
        return self._post(row)

    def list_posts(
        self,
        statuses: tuple[PostStatus, ...] | None = None,
        account_id: int | None = None,
    ) -> list[Post]:
        sql = "SELECT * FROM posts WHERE 1=1"
        params: list[Any] = []
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params += [s.value for s in statuses]
        if account_id is not None:
            sql += " AND account_id = ?"
            params.append(account_id)
        rows = self._conn.execute(sql + " ORDER BY slot_at, id", params).fetchall()
        return [self._post(r) for r in rows]

    def update_post(self, post_id: int, **fields: Any) -> Post:
        unknown = set(fields) - set(_POST_FIELDS)
        if unknown:
            raise StoreError(f"Нельзя менять поля поста: {sorted(unknown)}")
        names = (*fields, "updated_at")
        values = [
            _dt(v) if isinstance(v, datetime) else v.value if hasattr(v, "value") else v
            for v in (*fields.values(), utcnow())
        ]
        with self._tx() as c:
            c.execute(
                f"UPDATE posts SET {', '.join(f'{n} = ?' for n in names)} WHERE id = ?",
                (*values, post_id),
            )
        return self.get_post(post_id)

    def set_post_item_container(self, item_id: int, container_id: str | None) -> None:
        with self._tx() as c:
            c.execute(
                "UPDATE post_items SET container_id = ? WHERE id = ?", (container_id, item_id)
            )

    def clear_post_containers(self, post_id: int) -> None:
        with self._tx() as c:
            c.execute("UPDATE post_items SET container_id = NULL WHERE post_id = ?", (post_id,))

    def delete_post(self, post_id: int) -> bool:
        with self._tx() as c:
            cur = c.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        return bool(cur.rowcount)

    def post_slots(self, account_id: int | None, kind: PostKind) -> list[datetime]:
        """Занятые слоты постов этого вида у аккаунта (не считая упавших)."""
        rows = self._conn.execute(
            "SELECT slot_at FROM posts WHERE kind = ? AND status != ?"
            " AND account_id IS ? ORDER BY slot_at",
            (kind.value, PostStatus.FAILED.value, account_id),
        ).fetchall()
        return [datetime.fromisoformat(r["slot_at"]) for r in rows]

    def list_stories(self, statuses: tuple[StoryStatus, ...] | None = None) -> list[Story]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            rows = self._conn.execute(
                f"SELECT * FROM stories WHERE status IN ({marks}) ORDER BY due_at, id",
                [s.value for s in statuses],
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM stories ORDER BY due_at, id").fetchall()
        return [self._story(r) for r in rows]

    def update_story(self, story_id: int, **fields: Any) -> Story:
        unknown = set(fields) - set(_STORY_FIELDS)
        if unknown:
            raise StoreError(f"Нельзя менять поля сторис: {sorted(unknown)}")
        names = (*fields, "updated_at")
        values = [
            _dt(v) if isinstance(v, datetime) else v.value if hasattr(v, "value") else v
            for v in (*fields.values(), utcnow())
        ]
        sets = ", ".join(f"{f}=?" for f in names)
        with self._tx() as c:
            c.execute(f"UPDATE stories SET {sets} WHERE id=?", (*values, story_id))
        row = self._row("SELECT * FROM stories WHERE id = ?", story_id)
        if row is None:
            raise StoreError(f"Сторис не найдена: {story_id}")
        return self._story(row)

    def count_stories(self, account_id: int, status: StoryStatus = StoryStatus.PUBLISHED) -> int:
        row = self._row(
            "SELECT COUNT(*) AS n FROM stories WHERE account_id = ? AND status = ?",
            account_id,
            status.value,
        )
        return int(row["n"]) if row else 0

    def get_publication(self, pub_id: int) -> Publication:
        row = self._row("SELECT * FROM publications WHERE id = ?", pub_id)
        if row is None:
            raise StoreError(f"Публикация не найдена: {pub_id}")
        return self._pub(row)

    def job_publications(self, job_id: str) -> list[Publication]:
        rows = self._conn.execute(
            "SELECT * FROM publications WHERE job_id = ? ORDER BY clip_index", (job_id,)
        ).fetchall()
        return [self._pub(r) for r in rows]

    def list_publications(
        self, statuses: tuple[PublicationStatus, ...] | None = None
    ) -> list[Publication]:
        """Публикации по времени слота; без ``statuses`` все."""
        if statuses:
            marks = ",".join("?" * len(statuses))
            rows = self._conn.execute(
                f"SELECT * FROM publications WHERE status IN ({marks}) ORDER BY slot_at, id",
                [s.value for s in statuses],
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM publications ORDER BY slot_at, id").fetchall()
        return [self._pub(r) for r in rows]

    def due_publications(self, now: datetime) -> list[Publication]:
        """В очереди, слот наступил и пауза перед повтором прошла."""
        ts = _dt(now)
        rows = self._conn.execute(
            "SELECT * FROM publications WHERE status = ? AND slot_at <= ?"
            " AND (next_attempt_at IS NULL OR next_attempt_at <= ?) ORDER BY slot_at, id",
            (PublicationStatus.QUEUED.value, ts, ts),
        ).fetchall()
        return [self._pub(r) for r in rows]

    def inflight_publications(self) -> list[Publication]:
        """Публикации, прерванные посреди процесса (research.md R9)."""
        return self.list_publications(INFLIGHT)

    def update_publication(self, pub_id: int, **fields: Any) -> Publication:
        unknown = set(fields) - set(_PUB_FIELDS)
        if unknown:
            raise StoreError(f"Нельзя менять поля публикации: {sorted(unknown)}")
        current = self.get_publication(pub_id)
        updated = Publication.model_validate(
            current.model_copy(update=fields | {"updated_at": utcnow()}).model_dump()
        )
        values = [
            _dt(v) if isinstance(v, datetime) else v.value if hasattr(v, "value") else v
            for v in (getattr(updated, f) for f in (*_PUB_FIELDS, "updated_at"))
        ]
        sets = ", ".join(f"{f}=?" for f in (*_PUB_FIELDS, "updated_at"))
        with self._tx() as c:
            c.execute(f"UPDATE publications SET {sets} WHERE id=?", (*values, pub_id))
        return updated

    def update_publication_if(
        self, pub_id: int, statuses: tuple[PublicationStatus, ...], **fields: Any
    ) -> Publication | None:
        """Меняет поля строки, только пока она в одном из ``statuses`` (фича 005).

        Проверка и запись идут одной транзакцией: строку, которую планировщик успел взять
        в работу, не трогаем и возвращаем ``None``.
        """
        unknown = set(fields) - set(_PUB_FIELDS)
        if unknown:
            raise StoreError(f"Нельзя менять поля публикации: {sorted(unknown)}")
        current = self.get_publication(pub_id)
        updated = Publication.model_validate(
            current.model_copy(update=fields | {"updated_at": utcnow()}).model_dump()
        )
        names = (*fields, "updated_at")
        values = [
            _dt(v) if isinstance(v, datetime) else v.value if hasattr(v, "value") else v
            for v in (getattr(updated, f) for f in names)
        ]
        sets = ", ".join(f"{f}=?" for f in names)
        marks = ", ".join("?" for _ in statuses)
        with self._tx() as c:
            cur = c.execute(
                f"UPDATE publications SET {sets} WHERE id=? AND status IN ({marks})",
                (*values, pub_id, *(st.value for st in statuses)),
            )
        return self.get_publication(pub_id) if cur.rowcount else None

    def move_publication(
        self, pub_id: int, slot_at: datetime, statuses: tuple[PublicationStatus, ...]
    ) -> bool:
        """Новый слот, только пока строка в одном из ``statuses``.

        Планировщик мог взять строку в работу между чтением и записью: тогда её слот не
        трогаем и возвращаем ``False``.
        """
        marks = ", ".join("?" for _ in statuses)
        with self._tx() as c:
            cur = c.execute(
                f"UPDATE publications SET slot_at=?, updated_at=? "
                f"WHERE id=? AND status IN ({marks})",
                (_dt(slot_at), _dt(utcnow()), pub_id, *(st.value for st in statuses)),
            )
        return cur.rowcount > 0

    # --- служебное ------------------------------------------------------------------

    @staticmethod
    def _one_pub(c: sqlite3.Connection, pub_id: int | None) -> sqlite3.Row:
        row: sqlite3.Row = c.execute(
            "SELECT * FROM publications WHERE id = ?", (pub_id,)
        ).fetchone()
        return row

    @staticmethod
    def _pub(row: sqlite3.Row) -> Publication:
        data = dict(row)
        data["caught_up"] = bool(data["caught_up"])
        data["fixed"] = bool(data["fixed"])
        return Publication.model_validate(data)

    # --- статистика опубликованных Reels (#114) ------------------------------------------

    def media_stats(self, media_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Сохранённая статистика медиа: ``likes``, ``comments``, ``views`` (``None`` — нет
        данных) и ``updated_at``.
        """
        if not media_ids:
            return {}
        marks = ",".join("?" * len(media_ids))
        rows = self._conn.execute(
            f"SELECT * FROM media_stats WHERE media_id IN ({marks})", media_ids
        ).fetchall()
        return {
            r["media_id"]: {
                "likes": r["likes"],
                "comments": r["comments"],
                "views": r["views"],
                "updated_at": datetime.fromisoformat(r["updated_at"]),
            }
            for r in rows
        }

    def save_media_stats(self, stats: dict[str, dict[str, Any]], now: datetime) -> None:
        with self._tx() as c:
            c.executemany(
                "INSERT INTO media_stats (media_id, likes, comments, views, updated_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT(media_id) DO UPDATE SET"
                " likes=excluded.likes, comments=excluded.comments, views=excluded.views,"
                " updated_at=excluded.updated_at",
                [
                    (mid, v.get("likes"), v.get("comments"), v.get("views"), _dt(now))
                    for mid, v in stats.items()
                ],
            )

    # --- «Аналитика»: каналы и их ролики (#115) ---------------------------------------

    def list_channels(self, account_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM analytics_channels WHERE account_id = ? ORDER BY id", (account_id,)
        ).fetchall()
        return [
            {
                "id": r["id"],
                "account_id": r["account_id"],
                "username": r["username"],
                "status": r["status"],
                "error": r["error"],
                "updated_at": datetime.fromisoformat(r["updated_at"]) if r["updated_at"] else None,
            }
            for r in rows
        ]

    def add_channel(self, account_id: int, username: str) -> int:
        try:
            with self._tx() as c:
                cur = c.execute(
                    "INSERT INTO analytics_channels (account_id, username) VALUES (?, ?)",
                    (account_id, username),
                )
                return int(cur.lastrowid or 0)
        except sqlite3.IntegrityError:
            raise ChannelConflict(f"@{username} уже в списке") from None

    def delete_channel(self, channel_id: int) -> None:
        with self._tx() as c:
            if (
                c.execute("DELETE FROM analytics_channels WHERE id = ?", (channel_id,)).rowcount
                == 0
            ):
                raise ChannelNotFound(f"Канал не найден: {channel_id}")

    def save_channel(
        self,
        channel_id: int,
        status: str,
        error: str | None,
        media: list[dict[str, Any]] | None,
        now: datetime,
    ) -> None:
        """Итог обновления канала. ``media`` ``None`` оставляет прежние ролики."""
        with self._tx() as c:
            c.execute(
                "UPDATE analytics_channels SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                (status, error, _dt(now), channel_id),
            )
            if media is not None:
                c.execute("DELETE FROM channel_media WHERE channel_id = ?", (channel_id,))
                c.executemany(
                    "INSERT OR REPLACE INTO channel_media (channel_id, media_id, permalink,"
                    " thumb, caption, posted_at, likes, comments, views)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            channel_id,
                            m["id"],
                            m["permalink"],
                            m["thumb"],
                            m["caption"][:300],
                            m["timestamp"] or None,
                            m["likes"],
                            m["comments"],
                            m["views"],
                        )
                        for m in media
                    ],
                )

    def channel_media(self, channel_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM channel_media WHERE channel_id = ?"
            " ORDER BY posted_at IS NULL, posted_at DESC",
            (channel_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def _row(self, sql: str, *params: object) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
        return row

    @staticmethod
    def _job(row: sqlite3.Row) -> Job:
        return Job.model_validate(
            {
                "id": row["id"],
                "url": row["url"],
                "source_key": row["source_key"],
                "job_dir": row["job_dir"],
                "mode": row["mode"],
                "status": row["status"],
                "current_stage": row["current_stage"],
                "error": row["error"],
                "created_at": row["created_at"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "account_key": row["account_key"],
                "template_id": row["template_id"],
                "content_type": row["content_type"],
                "kind": row["kind"],
            }
        )

    @staticmethod
    def _stage(row: sqlite3.Row) -> StageRun:
        return StageRun.model_validate(
            {
                "job_id": row["job_id"],
                "stage": row["stage"],
                "status": row["status"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "outputs": json.loads(row["outputs"]),
                "error": row["error"],
            }
        )
