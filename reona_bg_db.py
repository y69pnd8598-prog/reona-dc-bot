import json
import os
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SYDNEY_TZ = ZoneInfo("Australia/Sydney")
DB_PATH = Path(os.getenv("REONA_DB_PATH", "reona_bg.db"))

STALE_BAD_PHRASES = ("胃痛", "腸胃", "脹氣", "悶悶", "趕稿", "交稿", "客戶催")


def now_sydney() -> datetime:
    return datetime.now(SYDNEY_TZ)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _sanitize_stale_state(conn: sqlite3.Connection, now_str: str) -> None:
    """清除舊世界觀殘留的腸胃痛／趕稿狀態，避免跨版本干擾。"""
    row = conn.execute("SELECT physical_state, meal_mutex_text FROM bg_state WHERE id = 1").fetchone()
    if not row:
        return
    phys = row["physical_state"] or ""
    meal = row["meal_mutex_text"] or ""
    if any(k in phys for k in STALE_BAD_PHRASES):
        conn.execute(
            "UPDATE bg_state SET physical_state = '精神不錯，有固定健身習慣', physical_until = ?, updated_at = ? WHERE id = 1",
            ((now_sydney() + timedelta(hours=3)).isoformat(), now_str),
        )
    if any(k in meal for k in STALE_BAD_PHRASES):
        conn.execute(
            "UPDATE bg_state SET meal_mutex_text = '', meal_mutex_until = '', updated_at = ? WHERE id = 1",
            (now_str,),
        )


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    now_str = now_sydney().isoformat()
    with _connect() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bg_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                last_nick_msg_at TEXT,
                last_bot_msg_at TEXT,
                unanswered_pings INTEGER NOT NULL DEFAULT 0,
                last_ping_at TEXT,
                last_morning_greeting_date TEXT,
                last_night_greeting_date TEXT,
                physical_state TEXT NOT NULL DEFAULT '精神不錯，有固定健身習慣',
                physical_until TEXT,
                active_agreement TEXT NOT NULL DEFAULT '',
                agreement_status TEXT NOT NULL DEFAULT 'none',
                decision_hook_until TEXT,
                meal_mutex_text TEXT NOT NULL DEFAULT '',
                meal_mutex_until TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS episodic_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                speaker TEXT NOT NULL,
                summary TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'routine',
                emotion_tag TEXT NOT NULL DEFAULT 'neutral',
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO bg_state (id, updated_at)
            VALUES (1, ?);
            """,
            (now_str,),
        )
        _sanitize_stale_state(conn, now_str)
        conn.commit()


def _parse_iso(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=SYDNEY_TZ)
        return dt.astimezone(SYDNEY_TZ)
    except ValueError:
        return None


def morning_wakeup_reset() -> None:
    init_db()
    now = now_sydney()
    now_str = now.isoformat()
    reset_phys = random.choice([
        "剛起床精神不錯，身體底子好",
        "剛醒來有點慵懶，但氣色很好",
        "早起精神挺好的，準備開始悠閒的一天",
    ])
    with _connect() as conn:
        conn.execute(
            """
            UPDATE bg_state
            SET unanswered_pings = 0,
                physical_state = ?,
                physical_until = ?,
                meal_mutex_text = '',
                meal_mutex_until = '',
                updated_at = ?
            WHERE id = 1;
            """,
            (reset_phys, (now + timedelta(hours=4)).isoformat(), now_str),
        )
        conn.commit()


def check_and_claim_daily_greeting() -> str | None:
    init_db()
    now = now_sydney()
    today_str = now.strftime("%Y-%m-%d")
    now_str = now.isoformat()

    greeting_type: str | None = None
    if 8 <= now.hour <= 10:
        greeting_type = "morning"
    elif now.hour == 23:
        greeting_type = "night"
    else:
        return None

    col = "last_morning_greeting_date" if greeting_type == "morning" else "last_night_greeting_date"

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        row = conn.execute(f"SELECT {col} FROM bg_state WHERE id = 1;").fetchone()
        if row and row[col] == today_str:
            conn.rollback()
            return None
        conn.execute(
            f"UPDATE bg_state SET {col} = ?, last_bot_msg_at = ?, updated_at = ? WHERE id = 1;",
            (today_str, now_str, now_str),
        )
        conn.commit()
        return greeting_type


def on_nick_replied(shared_story: bool = False) -> bool:
    init_db()
    now_str = now_sydney().isoformat()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        row = conn.execute("SELECT unanswered_pings, active_agreement, agreement_status FROM bg_state WHERE id = 1;").fetchone()
        pings = int(row["unanswered_pings"]) if row else 0
        was_sulking = pings >= 3

        new_agreement = row["active_agreement"] if row else ""
        new_status = row["agreement_status"] if row else "none"
        if shared_story and new_status == "pending":
            new_status = "fulfilled"

        conn.execute(
            """
            UPDATE bg_state
            SET last_nick_msg_at = ?,
                unanswered_pings = 0,
                agreement_status = ?,
                updated_at = ?
            WHERE id = 1;
            """,
            (now_str, new_status, now_str),
        )
        conn.commit()
        return was_sulking


def record_proactive_ping() -> dict:
    init_db()
    now = now_sydney()
    now_str = now.isoformat()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        row = conn.execute("SELECT unanswered_pings FROM bg_state WHERE id = 1;").fetchone()
        current = int(row["unanswered_pings"]) if row else 0
        new_pings = current + 1
        conn.execute(
            """
            UPDATE bg_state
            SET unanswered_pings = ?,
                last_ping_at = ?,
                last_bot_msg_at = ?,
                updated_at = ?
            WHERE id = 1;
            """,
            (new_pings, now_str, now_str, now_str),
        )
        conn.commit()
        return {"unanswered_pings": new_pings}


def set_physical_state(state_text: str, hours: float = 2.5) -> None:
    if any(k in state_text for k in STALE_BAD_PHRASES):
        state_text = "精神不錯，有固定健身習慣"
    init_db()
    now = now_sydney()
    until_str = (now + timedelta(hours=hours)).isoformat()
    with _connect() as conn:
        conn.execute(
            "UPDATE bg_state SET physical_state = ?, physical_until = ?, updated_at = ? WHERE id = 1;",
            (state_text.strip(), until_str, now.isoformat()),
        )
        conn.commit()


def lock_agreement(agreement_text: str) -> None:
    init_db()
    now_str = now_sydney().isoformat()
    with _connect() as conn:
        conn.execute(
            """
            UPDATE bg_state
            SET active_agreement = ?,
                agreement_status = 'pending',
                updated_at = ?
            WHERE id = 1;
            """,
            (agreement_text.strip()[:80], now_str),
        )
        conn.commit()


def unlock_agreement_done(note: str = "") -> None:
    init_db()
    now_str = now_sydney().isoformat()
    with _connect() as conn:
        conn.execute(
            """
            UPDATE bg_state
            SET agreement_status = 'done',
                active_agreement = '',
                updated_at = ?
            WHERE id = 1;
            """,
            (now_str,),
        )
        conn.commit()
    if note:
        log_memory("System", f"約定完成：{note}", category="agreement", emotion_tag="happy")


def open_decision_hook(minutes: int = 20) -> None:
    init_db()
    now = now_sydney()
    until_str = (now + timedelta(minutes=minutes)).isoformat()
    with _connect() as conn:
        conn.execute(
            "UPDATE bg_state SET decision_hook_until = ?, updated_at = ? WHERE id = 1;",
            (until_str, now.isoformat()),
        )
        conn.commit()


def set_meal_mutex(meal_text: str, hours: float = 2.0) -> None:
    if any(k in meal_text for k in STALE_BAD_PHRASES):
        return
    init_db()
    now = now_sydney()
    until_str = (now + timedelta(hours=hours)).isoformat()
    with _connect() as conn:
        conn.execute(
            "UPDATE bg_state SET meal_mutex_text = ?, meal_mutex_until = ?, updated_at = ? WHERE id = 1;",
            (meal_text.strip()[:60], until_str, now.isoformat()),
        )
        conn.commit()


def log_memory(speaker: str, summary: str, category: str = "routine", emotion_tag: str = "neutral") -> None:
    clean_summary = summary.strip()
    if not clean_summary:
        return
    if any(k in clean_summary for k in STALE_BAD_PHRASES):
        return
    init_db()
    now_str = now_sydney().isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO episodic_memories (speaker, summary, category, emotion_tag, created_at)
            VALUES (?, ?, ?, ?, ?);
            """,
            (speaker, clean_summary[:200], category, emotion_tag, now_str),
        )
        conn.execute(
            """
            DELETE FROM episodic_memories
            WHERE id NOT IN (
                SELECT id FROM episodic_memories ORDER BY id DESC LIMIT 60
            );
            """
        )
        conn.commit()


def trigger_routine_action() -> tuple[str, str]:
    init_db()
    now = now_sydney()
    now_str = now.isoformat()
    actions = [
        ("mochi", "剛幫麻糬梳完毛，她現在整隻攤在地毯上翻肚"),
        ("gym", "剛從健身房動完一輪回來，精神超好"),
        ("coffee", "剛自己手沖了一杯冰拿鐵，在雪梨陽台吹風"),
        ("sketch", "隨手畫了兩筆小塗鴉，現在準備窩沙發放空"),
    ]
    kind, line = random.choice(actions)
    with _connect() as conn:
        conn.execute(
            "UPDATE bg_state SET last_bot_msg_at = ?, updated_at = ? WHERE id = 1;",
            (now_str, now_str),
        )
        conn.commit()
    log_memory("Reona", line, category="routine", emotion_tag="neutral")
    return kind, line


def compute_snapshot() -> str:
    init_db()
    now = now_sydney()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM bg_state WHERE id = 1;").fetchone()
        mem_rows = conn.execute(
            "SELECT speaker, summary, emotion_tag, created_at FROM episodic_memories ORDER BY id DESC LIMIT 5;"
        ).fetchall()

    phys_text = "精神不錯，有固定健身習慣"
    if row and row["physical_state"]:
        until_dt = _parse_iso(row["physical_until"])
        if not until_dt or now <= until_dt:
            if not any(k in row["physical_state"] for k in STALE_BAD_PHRASES):
                phys_text = row["physical_state"]

    meal_text = ""
    if row and row["meal_mutex_text"]:
        meal_until = _parse_iso(row["meal_mutex_until"])
        if meal_until and now <= meal_until and not any(k in row["meal_mutex_text"] for k in STALE_BAD_PHRASES):
            meal_text = row["meal_mutex_text"]

    agreement_line = "無"
    if row and row["active_agreement"] and row["agreement_status"] == "pending":
        if not any(k in row["active_agreement"] for k in STALE_BAD_PHRASES):
            agreement_line = f"{row['active_agreement']}（進行中）"

    hook_active = False
    if row and row["decision_hook_until"]:
        hook_dt = _parse_iso(row["decision_hook_until"])
        if hook_dt and now <= hook_dt:
            hook_active = True

    pings = int(row["unanswered_pings"]) if row else 0

    mem_lines: list[str] = []
    for m in reversed(mem_rows):
        s = m["summary"] or ""
        if any(k in s for k in STALE_BAD_PHRASES):
            continue
        mem_lines.append(f"- {m['speaker']}：{s}")

    parts = [
        f"【目前雪梨時間】{now.strftime('%Y-%m-%d %H:%M')}（週{['一','二','三','四','五','六','日'][now.weekday()]}）",
        f"【身體與精神】{phys_text}",
        f"【未完成約定】{agreement_line}",
        f"【未回訊息計數】{pings}",
    ]
    if meal_text:
        parts.append(f"【近期飲食狀態】{meal_text}")
    if hook_active:
        parts.append("【互動節奏】上一句有丟選擇或邀約，Nick 接話時順著往下聊即可")
    if mem_lines:
        parts.append("【近期記憶摘要】\n" + "\n".join(mem_lines))

    return "\n".join(parts)
