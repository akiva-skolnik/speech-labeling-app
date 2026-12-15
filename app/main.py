import csv
import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles


APP_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_CONFIG_PATH = os.path.join(APP_ROOT, "config.json")


def load_config() -> Dict[str, Any]:
    config_path = os.environ.get("LABELING_CONFIG", DEFAULT_CONFIG_PATH)
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Config not found: {config_path}")
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_path(path: str) -> str:
    if os.path.isabs(path):
        return path
    return os.path.abspath(os.path.join(APP_ROOT, path))


def read_json_or_jsonl(path: str) -> List[Dict[str, Any]]:
    if not os.path.exists(path):
        return []
    if path.lower().endswith(".jsonl"):
        rows: List[Dict[str, Any]] = []
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
        if isinstance(data, list):
            return data
    return []


def normalize_rel_path(path: str) -> str:
    p = path.replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def relpath_if_under(path: str, root: str) -> Optional[str]:
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return None
    if rel.startswith(".."):
        return None
    return normalize_rel_path(rel)


def resolve_file_path(raw_path: str, audio_roots: List[str], dataset_base: str) -> str:
    if not raw_path:
        return ""
    raw_path = raw_path.replace("\\", "/")
    if os.path.isabs(raw_path) and os.path.exists(raw_path):
        for root in audio_roots:
            rel = relpath_if_under(raw_path, root)
            if rel is not None:
                return rel
        return normalize_rel_path(os.path.basename(raw_path))

    cand = os.path.abspath(os.path.join(dataset_base, raw_path))
    if os.path.exists(cand):
        for root in audio_roots:
            rel = relpath_if_under(cand, root)
            if rel is not None:
                return rel
        return normalize_rel_path(os.path.relpath(cand, dataset_base))

    for root in audio_roots:
        cand = os.path.abspath(os.path.join(root, raw_path))
        if os.path.exists(cand):
            return normalize_rel_path(raw_path)
        root_base = os.path.basename(os.path.normpath(root)).replace("\\", "/")
        if raw_path.lower().startswith(root_base.lower() + "/"):
            stripped = raw_path.split("/", 1)[1]
            cand2 = os.path.abspath(os.path.join(root, stripped))
            if os.path.exists(cand2):
                return normalize_rel_path(stripped)

    return normalize_rel_path(raw_path)


def find_rel_by_basename(basename: str, audio_roots: List[str]) -> Optional[str]:
    basename = basename.strip()
    if not basename:
        return None
    matches: List[str] = []
    for root in audio_roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                if name.lower() == basename.lower():
                    rel = os.path.relpath(os.path.join(dirpath, name), root)
                    matches.append(normalize_rel_path(rel))
            if len(matches) > 1:
                break
        if len(matches) > 1:
            break
    if len(matches) == 1:
        return matches[0]
    return None


def find_item_by_basename(conn: sqlite3.Connection, basename: str) -> Optional[str]:
    if not basename:
        return None
    basename = basename.replace("\\", "/").split("/")[-1]
    rows = conn.execute(
        "SELECT file FROM items WHERE file = ? OR file LIKE ?",
        (basename, f"%/{basename}"),
    ).fetchall()
    if len(rows) == 1:
        return rows[0][0]
    return None


def resolve_label_file(
    conn: sqlite3.Connection,
    file_path: str,
    audio_roots: List[str],
    dataset_base: str,
) -> str:
    file_rel = resolve_file_path(file_path, audio_roots, dataset_base)
    exists = conn.execute(
        "SELECT 1 FROM items WHERE file = ?",
        (file_rel,),
    ).fetchone()
    if exists:
        return file_rel
    basename_match = find_item_by_basename(conn, file_rel)
    if basename_match:
        return basename_match
    return file_rel


def connect_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS items (
            file TEXT PRIMARY KEY,
            duration REAL,
            disagreement REAL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS labels (
            file TEXT PRIMARY KEY,
            fix_text TEXT,
            notes TEXT,
            not_her INTEGER,
            skip INTEGER,
            consumed INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT
        )
        """
    )
    conn.commit()


def migrate_consumed_column(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(labels)")}
    if "consumed" in columns:
        return

    # Existing labels have already been incorporated into the current dataset.
    conn.execute("ALTER TABLE labels ADD COLUMN consumed INTEGER NOT NULL DEFAULT 0")
    conn.execute("UPDATE labels SET consumed = 1")
    conn.commit()


def migrate_labeler_columns(conn: sqlite3.Connection) -> None:
    """Who labeled/reviewed each row, a review priority per item, and an append-only edit history."""
    label_cols = {row[1] for row in conn.execute("PRAGMA table_info(labels)")}
    for col in ("labeler", "reviewed_by", "reviewed_at"):
        if col not in label_cols:
            conn.execute(f"ALTER TABLE labels ADD COLUMN {col} TEXT")
    item_cols = {row[1] for row in conn.execute("PRAGMA table_info(items)")}
    if "review_priority" not in item_cols:
        conn.execute("ALTER TABLE items ADD COLUMN review_priority REAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS label_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file TEXT,
            fix_text TEXT,
            notes TEXT,
            not_her INTEGER,
            skip INTEGER,
            labeler TEXT,
            mode TEXT,
            saved_at TEXT
        )
        """
    )
    conn.commit()


def import_items(conn: sqlite3.Connection, rows: Iterable[Dict[str, Any]], audio_roots: List[str], dataset_base: str) -> None:
    to_insert: List[Tuple[str, Optional[float], Optional[float]]] = []
    for row in rows:
        raw_file = row.get("file") or row.get("audio")
        if not isinstance(raw_file, str) or not raw_file:
            continue
        file_rel = resolve_file_path(raw_file, audio_roots, dataset_base)
        duration = row.get("duration")
        disagreement = row.get("disagreement")
        try:
            duration_val = float(duration) if duration is not None else None
        except (TypeError, ValueError):
            duration_val = None
        try:
            disagreement_val = float(disagreement) if disagreement is not None else None
        except (TypeError, ValueError):
            disagreement_val = None
        to_insert.append((file_rel, duration_val, disagreement_val))
    # Upsert so a dataset added/changed later fills in durations on an existing DB.
    conn.executemany(
        """
        INSERT INTO items (file, duration, disagreement) VALUES (?, ?, ?)
        ON CONFLICT(file) DO UPDATE SET
            duration = COALESCE(excluded.duration, items.duration),
            disagreement = COALESCE(excluded.disagreement, items.disagreement)
        """,
        to_insert,
    )
    conn.commit()


def import_fixes(conn: sqlite3.Connection, fixes_path: str, audio_roots: List[str], dataset_base: str) -> None:
    if not os.path.exists(fixes_path):
        return
    rows = read_json_or_jsonl(fixes_path)
    if not rows:
        return
    now = datetime.utcnow().isoformat()
    for row in rows:
        raw_file = row.get("file")
        if not isinstance(raw_file, str) or not raw_file:
            continue
        file_rel = resolve_label_file(conn, raw_file, audio_roots, dataset_base)
        fix_text = row.get("fix_text") or ""
        notes = row.get("notes") or ""
        not_her = 1 if row.get("not_her") else 0
        skip = 1 if row.get("skip") else 0
        consumed = 1 if row.get("consumed") else 0
        conn.execute(
            """
            INSERT INTO labels (file, fix_text, notes, not_her, skip, consumed, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(file) DO UPDATE SET
                fix_text=excluded.fix_text,
                notes=excluded.notes,
                not_her=excluded.not_her,
                skip=excluded.skip,
                consumed=MAX(labels.consumed, excluded.consumed),
                updated_at=excluded.updated_at
            """,
            (file_rel, fix_text, notes, not_her, skip, consumed, row.get("updated_at") or now),
        )
    conn.commit()


AUDIO_EXTS = {".opus", ".wav", ".mp3", ".m4a", ".flac", ".ogg"}


def scan_audio_items(conn: sqlite3.Connection, audio_roots: List[str]) -> None:
    """Register every audio file under the roots as an item (no-op for known ones)."""
    to_insert = []
    for root in audio_roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                if os.path.splitext(name)[1].lower() in AUDIO_EXTS:
                    rel = normalize_rel_path(os.path.relpath(os.path.join(dirpath, name), root))
                    to_insert.append((rel, None, None))
    conn.executemany("INSERT OR IGNORE INTO items (file, duration, disagreement) VALUES (?, ?, ?)", to_insert)
    conn.commit()


def load_suggestions(path: Optional[str]) -> Dict[str, str]:
    """Load model transcripts (CSV with file + text column, or JSON/JSONL) keyed by lowercase basename.

    The stem is used (extension dropped) since predictions may refer to .wav copies of the .opus files.
    """
    if not path or not os.path.exists(path):
        return {}
    if path.lower().endswith(".csv"):
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    else:
        rows = read_json_or_jsonl(path)
    out: Dict[str, str] = {}
    for row in rows:
        name = row.get("file") or row.get("audio")
        text = row.get("suggestion") or row.get("finetuned") or row.get("text") or row.get("pred")
        if not isinstance(name, str) or not isinstance(text, str) or not text.strip():
            continue
        out[suggestion_key(name)] = text.strip()
    return out


def suggestion_key(name: str) -> str:
    base = name.replace("\\", "/").split("/")[-1]
    return os.path.splitext(base)[0].lower()


def migrate_label_basenames(conn: sqlite3.Connection, audio_roots: List[str]) -> None:
    rows = conn.execute(
        "SELECT file, fix_text, notes, not_her, skip, updated_at FROM labels"
    ).fetchall()
    for (file_val, _fix_text, _notes, _not_her, _skip, _updated_at) in rows:
        if not isinstance(file_val, str):
            continue
        match_rel = None
        if "/" not in file_val and "\\" not in file_val:
            match_rel = find_rel_by_basename(file_val, audio_roots)
        if not match_rel:
            match_rel = find_item_by_basename(conn, file_val)
        if not match_rel or match_rel == file_val:
            continue
        # If the target already exists, merge and delete the basename row.
        existing = conn.execute(
            "SELECT fix_text, notes, not_her, skip, updated_at FROM labels WHERE file = ?",
            (match_rel,),
        ).fetchone()
        if existing:
            src = conn.execute(
                "SELECT fix_text, notes, not_her, skip, updated_at FROM labels WHERE file = ?",
                (file_val,),
            ).fetchone()
            if src:
                fix_text, notes, not_her, skip, updated_at = src
                tgt_fix, tgt_notes, tgt_not_her, tgt_skip, tgt_updated = existing
                merged_fix = tgt_fix or fix_text
                merged_notes = tgt_notes or notes
                merged_not_her = tgt_not_her if tgt_not_her is not None else not_her
                merged_skip = tgt_skip if tgt_skip is not None else skip
                merged_updated = max(
                    (tgt_updated or ""), (updated_at or "")
                )
                conn.execute(
                    """
                    UPDATE labels
                    SET fix_text = ?, notes = ?, not_her = ?, skip = ?, updated_at = ?
                    WHERE file = ?
                    """,
                    (
                        merged_fix,
                        merged_notes,
                        merged_not_her,
                        merged_skip,
                        merged_updated,
                        match_rel,
                    ),
                )
            conn.execute("DELETE FROM labels WHERE file = ?", (file_val,))
        else:
            conn.execute(
                "UPDATE labels SET file = ? WHERE file = ?",
                (match_rel, file_val),
            )
    conn.commit()


def media_type_for(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".opus":
        return "audio/ogg"
    if ext == ".wav":
        return "audio/wav"
    if ext == ".mp3":
        return "audio/mpeg"
    if ext == ".m4a":
        return "audio/mp4"
    if ext == ".flac":
        return "audio/flac"
    return "application/octet-stream"


config = load_config()
AUDIO_ROOTS = [resolve_path(p) for p in config.get("audio_folders", [])]
DATASET_PATH = resolve_path(config.get("dataset_path", "./data/dataset.json"))
LABELS_PATH = resolve_path(config.get("labels_path", "./data/labels.db"))
FIXES_PATH = resolve_path(config.get("fixes_path", "./data/review_fixes.jsonl"))
DISPLAY_NAME = config.get("display_name", "")
ORDER_BY_DURATION = config.get("order") == "duration"
# One path or a list; earlier files win (e.g. the newest model first, an older one as fallback).
_sugg = config.get("suggestions_path") or []
SUGGESTIONS_PATHS = [resolve_path(p) for p in ([_sugg] if isinstance(_sugg, str) else _sugg)]
# Optional: limit the unlabeled queue (and its stats) to these top folders, e.g. ["whatsapp_5", ...],
# so a merged DB can hold old folders without putting their leftovers in front of labelers.
QUEUE_FOLDERS = [str(f).strip("/") for f in config.get("queue_folders", []) if str(f).strip("/")]
QUEUE_SQL = (
    " AND (" + " OR ".join("i.file LIKE ?" for _ in QUEUE_FOLDERS) + ")" if QUEUE_FOLDERS else ""
)
QUEUE_PARAMS = tuple(f"{f}/%" for f in QUEUE_FOLDERS)

os.makedirs(os.path.dirname(LABELS_PATH), exist_ok=True)

conn = connect_db(LABELS_PATH)
init_db(conn)
migrate_consumed_column(conn)
migrate_labeler_columns(conn)

rows = read_json_or_jsonl(DATASET_PATH)
import_items(conn, rows, AUDIO_ROOTS, os.path.dirname(DATASET_PATH))
if config.get("scan_audio"):
    scan_audio_items(conn, AUDIO_ROOTS)
SUGGESTIONS: Dict[str, str] = {}
for _p in reversed(SUGGESTIONS_PATHS):
    SUGGESTIONS.update(load_suggestions(_p))
SOURCES: Dict[str, str] = {}  # e.g. "keyboard:com.whatsapp" for recordings from her phone
CHATS: Dict[str, str] = {}  # WhatsApp chat she dictated into (phone recordings)
for _p in SUGGESTIONS_PATHS:
    if _p.lower().endswith(".csv") and os.path.exists(_p):
        with open(_p, "r", encoding="utf-8-sig", newline="") as _f:
            for _r in csv.DictReader(_f):
                # only phone-app sources ("keyboard:<app>"); model CSVs also have a plain top-folder "source"
                if _r.get("source", "").startswith("keyboard:") and _r.get("file"):
                    SOURCES[suggestion_key(_r["file"])] = _r["source"]
                if _r.get("chat") and _r.get("file"):
                    CHATS[suggestion_key(_r["file"])] = _r["chat"]
HAS_WA = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wa_meta'").fetchone() is not None
# ?chat=<chat_jid>: only clips from that WhatsApp chat (so each family member can do the notes sent to them).
CHAT_SQL = " AND (? = '' OR EXISTS (SELECT 1 FROM wa_meta w WHERE w.file = i.file AND w.chat_jid = ?))" if HAS_WA else ""


def chat_params(chat: str) -> tuple:
    return (chat, chat) if HAS_WA else ()


# ?src=<top folder>: only clips from that source folder (e.g. phone_1 = recordings from her phone's voice keyboard).
SRC_SQL = " AND (? = '' OR i.file LIKE ?)"
FILTER_SQL = CHAT_SQL + SRC_SQL


def filter_params(chat: str, src: str) -> tuple:
    src = src.strip("/")
    return chat_params(chat) + (src, f"{src}/%")
import_fixes(conn, FIXES_PATH, AUDIO_ROOTS, os.path.dirname(DATASET_PATH))
migrate_label_basenames(conn, AUDIO_ROOTS)

app = FastAPI()


@app.on_event("shutdown")
def close_db() -> None:
    # Fold the WAL into labels_all.db and close, so after `docker stop` the .db alone is complete (no -wal/-shm left).
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    except Exception as e:
        print("db close failed:", e)
static_dir = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=static_dir), name="static")


NO_CACHE = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}


@app.middleware("http")
async def no_cache_headers(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith("/") or "/static/" in path or path.startswith("/api/items") or path.startswith("/api/item") or path.startswith("/api/stats"):
        for k, v in NO_CACHE.items():
            response.headers[k] = v
    return response


@app.get("/")
def index() -> FileResponse:
    return FileResponse(os.path.join(static_dir, "index.html"), headers=NO_CACHE)


# "duration": shortest first (sub-second clips are mostly noise, so they go last; unknown durations last).
UNLABELED_ORDER = (
    "(i.duration IS NULL), (i.duration < 1.0), i.duration, i.file"
    if ORDER_BY_DURATION
    else "i.disagreement, i.file"  # clips without a score (e.g. new phone recordings) in time order
)
# "confidence_mid": the model's mid-confidence clips first (0.5-0.8: partly right, so quick to correct and useful),
# then confident ones (quick to confirm), then low ones (often not her or unintelligible). Clips with no score (the
# newest real-use recordings) come before all of them.
# Confidence comes from the first suggestions CSV that has one for the clip (put the newest model first).
if config.get("order") == "confidence_mid":
    _conf: Dict[str, float] = {}
    for _p in SUGGESTIONS_PATHS:
        if _p.lower().endswith(".csv") and os.path.exists(_p):
            with open(_p, "r", encoding="utf-8-sig", newline="") as _f:
                for _r in csv.DictReader(_f):
                    try:
                        _conf.setdefault(suggestion_key(_r["file"]), float(_r.get("confidence") or ""))
                    except (KeyError, ValueError):
                        pass

    def _tier(c: Optional[float]) -> float:
        if c is None:
            return -10  # new real-use clips (phone app, newest WhatsApp) have no score yet: they come first
        tier = 0 if 0.5 <= c < 0.8 else 1 if c >= 0.8 else 2
        return tier * 10 + (1 - c)  # within a tier: more confident first

    conn.execute("CREATE TEMP TABLE IF NOT EXISTS queue_prio (file TEXT PRIMARY KEY, p REAL)")
    conn.execute("DELETE FROM queue_prio")
    conn.executemany(
        "INSERT INTO queue_prio VALUES (?, ?)",
        [(f, _tier(_conf.get(suggestion_key(f)))) for (f,) in conn.execute("SELECT file FROM items").fetchall()],
    )
    conn.commit()
    UNLABELED_ORDER = "COALESCE((SELECT q.p FROM queue_prio q WHERE q.file = i.file), 30), i.file"


def labeler_from(request: Request, payload: Any = None) -> str:
    """Labeler name from the X-Labeler header (URL-encoded, so Hebrew works) or the payload."""
    name = unquote(request.headers.get("x-labeler", "")).strip()
    if not name and isinstance(payload, dict):
        name = str(payload.get("labeler") or "").strip()
    return name[:80]


# Review queue: labeled rows not reviewed yet, most suspicious first (review_priority high = the
# model disagrees most with the label), then oldest. Skip / not-her rows are not labels to review.
REVIEW_WHERE = """
    l.fix_text IS NOT NULL AND TRIM(l.fix_text) <> ''
    AND COALESCE(l.skip, 0) = 0 AND COALESCE(l.not_her, 0) = 0
    AND l.reviewed_at IS NULL
    AND (? = '' OR l.updated_at >= ?) AND (? = '' OR l.updated_at < ?)
"""


WA_COLS = ["direction", "chat_type", "chat_name", "sender_phone", "sender_name", "wa_time",
           "forwarded", "reply_to_text", "context"]


def wa_meta(file: str) -> Optional[Dict[str, Any]]:
    """WhatsApp metadata (filled by tools/wa_meta_to_labels_db.py), or None if absent."""
    try:
        r = conn.execute(f"SELECT {', '.join(WA_COLS)} FROM wa_meta WHERE file = ? AND matched = 1",
                         (file,)).fetchone()
    except sqlite3.OperationalError:  # table not created in this DB
        return None
    return dict(zip(WA_COLS, r)) if r else None


def label_row_json(r) -> Dict[str, Any]:
    return {
        "wa": wa_meta(r[0]),
        "file": r[0],
        "duration": r[1],
        "disagreement": r[2],
        "fix_text": r[3],
        "notes": r[4],
        "not_her": bool(r[5]) if r[5] is not None else False,
        "skip": bool(r[6]) if r[6] is not None else False,
        "consumed": bool(r[7]) if r[7] is not None else False,
        "labeler": r[8],
        "updated_at": r[9],
        "reviewed_by": r[10],
        "reviewed_at": r[11],
        "review_priority": r[12],
        "suggestion": SUGGESTIONS.get(suggestion_key(r[0])),
    }


LABEL_COLS = """i.file, i.duration, i.disagreement, l.fix_text, l.notes, l.not_her, l.skip, l.consumed,
    l.labeler, l.updated_at, l.reviewed_by, l.reviewed_at, i.review_priority"""


@app.get("/api/items")
def get_items(only_unlabeled: bool = True, limit: int = 20, offset: int = 0,
              mode: str = "", since: str = "", until: str = "", chat: str = "", src: str = ""):
    if limit > 200:
        limit = 200
    if offset < 0:
        offset = 0
    if mode == "review":
        rows = conn.execute(
            f"""
            SELECT {LABEL_COLS}
            FROM labels l JOIN items i ON i.file = l.file
            WHERE {REVIEW_WHERE}{FILTER_SQL}
            ORDER BY (i.review_priority IS NULL), i.review_priority DESC, l.updated_at
            LIMIT ? OFFSET ?
            """,
            (since, since, until, until) + filter_params(chat, src) + (limit, offset),
        ).fetchall()
        return [label_row_json(r) for r in rows]
    if only_unlabeled:
        rows = conn.execute(
            """
            SELECT i.file, i.duration, i.disagreement
            FROM items i
            WHERE NOT EXISTS (SELECT 1 FROM labels l WHERE l.file = i.file){queue}{chat}
            ORDER BY {order}
            LIMIT ? OFFSET ?
            """.format(order=UNLABELED_ORDER, queue=QUEUE_SQL, chat=FILTER_SQL),
            QUEUE_PARAMS + filter_params(chat, src) + (limit, offset),
        ).fetchall()
        return [
            {
                "file": r[0],
                "duration": r[1],
                "disagreement": r[2],
                "suggestion": SUGGESTIONS.get(suggestion_key(r[0])),
                "source": SOURCES.get(suggestion_key(r[0])),
                "chat": CHATS.get(suggestion_key(r[0])),
                "wa": wa_meta(r[0]),
            }
            for r in rows
        ]
    rows = conn.execute(
        """
        SELECT i.file, i.duration, i.disagreement, l.fix_text, l.notes, l.not_her, l.skip, l.consumed
        FROM items i
        LEFT JOIN labels l ON i.file = l.file
        ORDER BY i.rowid
        LIMIT ? OFFSET ?
        """,
        (limit, offset),
    ).fetchall()
    return [
        {
            "file": r[0],
            "duration": r[1],
            "disagreement": r[2],
            "fix_text": r[3],
            "notes": r[4],
            "not_her": bool(r[5]) if r[5] is not None else False,
            "skip": bool(r[6]) if r[6] is not None else False,
            "consumed": bool(r[7]) if r[7] is not None else False,
            "suggestion": SUGGESTIONS.get(suggestion_key(r[0])),
            "wa": wa_meta(r[0]),
        }
        for r in rows
    ]


@app.get("/api/config")
def get_config():
    # The speaker's name and grammatical gender, for the page's texts ("מה <name> אמרה").
    return {"display_name": DISPLAY_NAME, "gender": config.get("speaker_gender", "f")}


@app.get("/api/stats")
def get_stats(mode: str = "", since: str = "", until: str = "", chat: str = "", src: str = ""):
    cp = filter_params(chat, src)
    if mode == "review":
        remaining = conn.execute(
            f"SELECT COUNT(*) FROM labels l JOIN items i ON i.file = l.file WHERE {REVIEW_WHERE}{FILTER_SQL}",
            (since, since, until, until) + cp,
        ).fetchone()[0]
        # Same time window (and chat) as the queue, so "remaining of total" describes that queue only.
        reviewed = conn.execute(
            "SELECT COUNT(*) FROM labels l JOIN items i ON i.file = l.file WHERE l.reviewed_at IS NOT NULL"
            " AND (? = '' OR l.updated_at >= ?) AND (? = '' OR l.updated_at < ?)" + FILTER_SQL,
            (since, since, until, until) + cp,
        ).fetchone()[0]
        return {"total": remaining + reviewed, "labeled": reviewed, "remaining": remaining}
    total = conn.execute(f"SELECT COUNT(*) FROM items i WHERE 1=1{QUEUE_SQL}{FILTER_SQL}",
                         QUEUE_PARAMS + cp).fetchone()[0]
    labeled = conn.execute(
        "SELECT COUNT(*) FROM items i WHERE EXISTS (SELECT 1 FROM labels l WHERE l.file = i.file)"
        + QUEUE_SQL + FILTER_SQL,
        QUEUE_PARAMS + cp,
    ).fetchone()[0]
    return {"total": total, "labeled": labeled, "remaining": total - labeled}


@app.get("/api/chats")
def get_chats():
    """Chats with clips still to label (queue folders) or to review, busiest first."""
    if not HAS_WA:
        return []
    in_queue = "(1=1" + QUEUE_SQL + ")"  # the label queue is limited to queue_folders; review is not
    rows = conn.execute(
        f"""
        SELECT w.chat_jid, MAX(w.chat_name), MAX(w.chat_type),
            SUM(l.file IS NULL AND {in_queue}),
            SUM(l.file IS NOT NULL AND TRIM(COALESCE(l.fix_text, '')) <> '' AND COALESCE(l.skip, 0) = 0
                AND COALESCE(l.not_her, 0) = 0 AND l.reviewed_at IS NULL)
        FROM wa_meta w JOIN items i ON i.file = w.file LEFT JOIN labels l ON l.file = i.file
        WHERE w.matched = 1 AND w.chat_jid IS NOT NULL
        GROUP BY w.chat_jid
        """,
        QUEUE_PARAMS,
    ).fetchall()
    chats = [{"jid": r[0], "name": r[1] or r[0], "type": r[2], "unlabeled": r[3] or 0, "to_review": r[4] or 0}
             for r in rows if (r[3] or 0) + (r[4] or 0) > 0]
    return sorted(chats, key=lambda c: (-c["unlabeled"], -c["to_review"], c["name"]))


@app.get("/api/sources")
def get_sources():
    """Queue folders with how many clips are left to label in each (for the source filter)."""
    out = []
    for f in QUEUE_FOLDERS:
        n = conn.execute("SELECT COUNT(*) FROM items i WHERE i.file LIKE ? AND NOT EXISTS "
                         "(SELECT 1 FROM labels l WHERE l.file = i.file)", (f"{f}/%",)).fetchone()[0]
        out.append({"name": f, "unlabeled": n})
    return out


@app.get("/api/item")
def get_item(file: str):
    if not file:
        raise HTTPException(status_code=400, detail="file is required")
    file_rel = resolve_label_file(conn, file, AUDIO_ROOTS, os.path.dirname(DATASET_PATH))
    row = conn.execute(
        f"""
        SELECT {LABEL_COLS}
        FROM items i
        LEFT JOIN labels l ON i.file = l.file
        WHERE i.file = ?
        """,
        (file_rel,),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Item not found")
    return label_row_json(row)


@app.post("/api/labels")
def save_labels(payload: Dict[str, Any], request: Request):
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if rows is None:
        rows = [payload]
    if not isinstance(rows, list):
        raise HTTPException(status_code=400, detail="rows must be a list")
    labeler = labeler_from(request, payload)
    if not labeler:
        raise HTTPException(status_code=400, detail="labeler name is required")
    review = bool(payload.get("review")) if isinstance(payload, dict) else False
    now = datetime.utcnow().isoformat()
    saved = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        file_path = row.get("file")
        if not isinstance(file_path, str) or not file_path:
            continue
        file_rel = resolve_label_file(conn, file_path, AUDIO_ROOTS, os.path.dirname(DATASET_PATH))
        fix_text = row.get("fix_text") or ""
        notes = row.get("notes") or ""
        not_her = 1 if row.get("not_her") else 0
        skip = 1 if row.get("skip") else 0
        if review:
            # A review keeps the original labeler and timestamp; it records who reviewed it and when.
            conn.execute(
                """
                UPDATE labels SET fix_text = ?, notes = ?, not_her = ?, skip = ?,
                    reviewed_by = ?, reviewed_at = ?
                WHERE file = ?
                """,
                (fix_text, notes, not_her, skip, labeler, now, file_rel),
            )
        else:
            conn.execute(
                """
                INSERT INTO labels (file, fix_text, notes, not_her, skip, labeler, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file) DO UPDATE SET
                    fix_text=excluded.fix_text,
                    notes=excluded.notes,
                    not_her=excluded.not_her,
                    skip=excluded.skip,
                    labeler=excluded.labeler,
                    updated_at=excluded.updated_at
                """,
                (file_rel, fix_text, notes, not_her, skip, labeler, now),
            )
        conn.execute(
            """
            INSERT INTO label_history (file, fix_text, notes, not_her, skip, labeler, mode, saved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (file_rel, fix_text, notes, not_her, skip, labeler, "review" if review else "label", now),
        )
        saved += 1
    conn.commit()
    return {"saved": saved}


@app.get("/api/labels/export")
def export_labels() -> PlainTextResponse:
    rows = conn.execute(
        "SELECT file, fix_text, notes, not_her, skip, consumed, updated_at, labeler, reviewed_by, reviewed_at"
        " FROM labels ORDER BY updated_at"
    ).fetchall()
    lines = []
    for r in rows:
        lines.append(
            json.dumps(
                {
                    "file": r[0],
                    "fix_text": r[1],
                    "notes": r[2],
                    "not_her": bool(r[3]),
                    "skip": bool(r[4]),
                    "consumed": bool(r[5]),
                    "updated_at": r[6],
                    "labeler": r[7],
                    "reviewed_by": r[8],
                    "reviewed_at": r[9],
                },
                ensure_ascii=False,
            )
        )
    return PlainTextResponse("\n".join(lines), media_type="application/jsonl")


@app.get("/api/audio/{file_path:path}")
def get_audio(file_path: str) -> FileResponse:
    if not file_path:
        raise HTTPException(status_code=404, detail="Not found")
    file_path = unquote(file_path).lstrip("/").replace("\\", "/")
    for root in AUDIO_ROOTS:
        cand = os.path.abspath(os.path.join(root, file_path))
        if not cand.startswith(os.path.abspath(root)):
            continue
        if os.path.exists(cand):
            return FileResponse(cand, media_type=media_type_for(cand))
        root_base = os.path.basename(os.path.normpath(root)).replace("\\", "/")
        if file_path.lower().startswith(root_base.lower() + "/"):
            stripped = file_path.split("/", 1)[1]
            cand2 = os.path.abspath(os.path.join(root, stripped))
            if cand2.startswith(os.path.abspath(root)) and os.path.exists(cand2):
                return FileResponse(cand2, media_type=media_type_for(cand2))
    raise HTTPException(status_code=404, detail="Not found")
