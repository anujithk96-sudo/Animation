"""Standalone Telegram recording bot using Pyrogram/Pyrofork with inline <tg-emoji> support."""

import asyncio
import html
import inspect
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
import urllib.request
from urllib.parse import urljoin, urlparse

from pyrogram import Client, filters
from pyrogram.enums import MessageEntityType, ParseMode
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MessageEntity,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "recordings")
DB_PATH = os.path.join(BASE_DIR, "recordings.sqlite3")

EMOJI_PACK_URL = "https://t.me/addemoji/XivoBotsEmojis"

XIVO_BOTS_EMOJIS = {
    "🥉": "6147949894121299149",
    "🥈": "6147703719480794950",
    "🥇": "6147569145270510084",
    "👑": "6147458691596558550",
    "⭐️": "6147855293171641115",
    "❓": "6145557416948802121",
    "❗️": "6145179936568123525",
    "🔥": "6145624504337965443",
    "➡️": "6145220236246261391",
    "🙏": "6145649728680894452",
    "🤑": "6147439566107189159",
    "💭": "6147938624127114743",
    "👎": "6147920550904734215",
    "👋": "6145524268391211798",
    "🛡": "6147630589072646235",
    "🖋": "6147704393790659969",
    "🎁": "6147716119051382478",
    "😎": "6147538522153690111",
    "👍": "6147815186767029040",
    "✔️": "6147660112677839433",
    "😭": "6145566505099600314",
    "🍿": "6147423863706754623",
    "📌": "6145272269775053701",
    "🔔": "6145210164547952130",
    "🔖": "6145434494984790189",
    "⚠️": "6147430465071488588",
    "☄️": "6147907992420360080",
    "💥": "6147683189537119162",
    "❤️": "6147539230823292517",
    "🔗": "6147858754915279162",
    "✨": "6145199568863634197",
    "🔈": "6244356147386523275",
    "🎶": "6147550135745256701",
    "💯": "6145504103519755795",
    "📣": "6147458326524338968",
    "🌐": "6147669926678110285",
    "🎉": "6145702556778635704",
    "💲": "6147844439789282001",
    "💎": "6145677263716229648",
    "⬅️": "6147727187182100122",
    "▶️": "6244439890658861146",
    "📄": "6244681388079981966",
    "✅": "6255572415825329274",
    "⬇️": "6257904291009274553",
    "⬆️": "6258127212696839377",
    "⏱": "6258166219589820624",
}


def tg_emoji(char: str) -> str:
    emoji_id = XIVO_BOTS_EMOJIS.get(char)
    if not emoji_id:
        return char
    return f'<tg-emoji emoji-id="{emoji_id}">{char}</tg-emoji>'


API_ID = int(os.environ.get("API_ID", "29340327") or "29340327")
API_HASH = (os.environ.get("API_HASH") or "d963ddbf88030085b72cb3250195a12b").strip()
BOT_TOKEN = (os.environ.get("BOT_TOKEN") or "").strip()

ADMINS = {1727225499}
OWNER_ID = int(os.environ.get("OWNER_ID", "1727225499") or "1727225499")
if OWNER_ID:
    ADMINS.add(OWNER_ID)

SEGMENT_SECONDS = 40 * 60
MAX_URL_RECORD_SECONDS = 3600
MAX_RECORD_SECONDS = 24 * 60 * 60
MAX_PLAYLIST_BYTES = 30 * 1024 * 1024
MAX_USER_TASKS = 2
CHANNELS_PER_PAGE = 8
THUMB_SEEK_SECONDS = int(os.environ.get("THUMB_SEEK_SECONDS", "5"))
FORCE_SUB_CHANNEL = (
    os.environ.get("FORCE_SUB_CHANNEL") or "Allu_Otts"
).lstrip("@").strip()

NO_SUB_MESSAGE = (
    f"{tg_emoji('🛡')} You haven't subscribed yet.\n\n"
    "Check /plan and contact the owner to get a subscription."
)

os.makedirs(OUTPUT_DIR, exist_ok=True)

ACTIVE_RECORDING_TASKS = {}
CHANNEL_LIST_SESSIONS = {}
USER_TASK_EVENTS = {}
ACTIVE_TASKS = {}
USER_THUMBNAILS = {}
BANNED_USERS = set()

_TG_EMOJI_RE = re.compile(
    r'<tg-emoji\s+emoji-id=["\'](\d+)["\']\s*>(.*?)</tg-emoji>',
    flags=re.DOTALL | re.IGNORECASE,
)


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _extract_custom_emoji_entities(html_text: str):
    entities = []
    out = []
    pos = 0
    for match in _TG_EMOJI_RE.finditer(html_text):
        before = html_text[pos:match.start()]
        out.append(html.unescape(re.sub(r"<[^>]+>", "", before)))
        emoji_id = int(match.group(1))
        inner = html.unescape(re.sub(r"<[^>]+>", "", match.group(2))) or "😀"
        offset = _utf16_len("".join(out))
        length = _utf16_len(inner)
        entities.append(
            MessageEntity(
                type=MessageEntityType.CUSTOM_EMOJI,
                offset=offset,
                length=length,
                custom_emoji_id=emoji_id,
            )
        )
        out.append(inner)
        pos = match.end()
    out.append(html.unescape(re.sub(r"<[^>]+>", "", html_text[pos:])))
    return "".join(out), entities


def _supports_entities_kwarg(func) -> bool:
    try:
        return "entities" in inspect.signature(func).parameters
    except Exception:
        return False


async def send_styled_text(client, chat_id, html_text: str, reply_markup=None, reply_to_message_id=None):
    plain_text, emoji_entities = _extract_custom_emoji_entities(html_text)
    kwargs = {"reply_markup": reply_markup}
    if reply_to_message_id:
        kwargs["reply_to_message_id"] = reply_to_message_id
    if emoji_entities and _supports_entities_kwarg(client.send_message):
        try:
            return await client.send_message(
                chat_id=chat_id, text=plain_text, entities=emoji_entities, **kwargs
            )
        except Exception:
            log.debug("Falling back to HTML parse_mode for send_message", exc_info=True)
    return await client.send_message(chat_id=chat_id, text=html_text, parse_mode=ParseMode.HTML, **kwargs)


async def edit_styled_text(client, message, html_text: str, reply_markup=None):
    plain_text, emoji_entities = _extract_custom_emoji_entities(html_text)
    if emoji_entities and _supports_entities_kwarg(message.edit_text):
        try:
            return await message.edit_text(plain_text, entities=emoji_entities, reply_markup=reply_markup)
        except Exception:
            log.debug("Falling back to HTML parse_mode for edit_text", exc_info=True)
    try:
        return await message.edit_text(html_text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    except TypeError:
        return await client.edit_message_text(
            chat_id=message.chat.id, message_id=message.id,
            text=html_text, parse_mode=ParseMode.HTML, reply_markup=reply_markup,
        )


def _db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _init_db():
    with _db_connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL, url TEXT NOT NULL UNIQUE,
                added_by INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_id INTEGER NOT NULL, name TEXT NOT NULL, stream_url TEXT NOT NULL,
                headers TEXT DEFAULT '', group_title TEXT DEFAULT '',
                UNIQUE(playlist_id, name, stream_url),
                FOREIGN KEY(playlist_id) REFERENCES playlists(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS premium_users (
                user_id INTEGER PRIMARY KEY, expires_at REAL NOT NULL,
                added_by INTEGER NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS rec_premium_users (
                user_id INTEGER PRIMARY KEY, added_by INTEGER NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.commit()


def register_task(user_id: int) -> asyncio.Event:
    event = asyncio.Event()
    USER_TASK_EVENTS[user_id] = event
    ACTIVE_TASKS[user_id] = ACTIVE_TASKS.get(user_id, 0) + 1
    return event


def finish_task(user_id: int):
    if ACTIVE_TASKS.get(user_id, 0) > 1:
        ACTIVE_TASKS[user_id] -= 1
    else:
        ACTIVE_TASKS.pop(user_id, None)
    event = USER_TASK_EVENTS.get(user_id)
    if event and event.is_set() and ACTIVE_TASKS.get(user_id, 0) == 0:
        USER_TASK_EVENTS.pop(user_id, None)


def task_cancelled(user_id: int) -> bool:
    event = USER_TASK_EVENTS.get(user_id)
    return bool(event and event.is_set())


def raise_if_task_cancelled(user_id: int):
    if task_cancelled(user_id):
        raise asyncio.CancelledError()


def human_bytes(num_bytes: int) -> str:
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.2f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return "0 B"


def _parse_duration(value: str, max_seconds: int = MAX_RECORD_SECONDS) -> int:
    parts = [int(part) for part in value.split(":")]
    if len(parts) == 3:
        h, m, s = parts
        if m > 59 or s > 59:
            raise ValueError("Invalid HH:MM:SS duration")
        total = h * 3600 + m * 60 + s
    elif len(parts) == 2:
        m, s = parts
        if s > 59:
            raise ValueError("Invalid MM:SS duration")
        total = m * 60 + s
    elif len(parts) == 1:
        total = parts[0]
    else:
        raise ValueError("Invalid duration")
    if not 1 <= total <= max_seconds:
        raise ValueError("Duration out of range")
    return total


def _safe_title(value: str) -> str:
    value = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", value or "recording")
    value = re.sub(r"\s+", " ", value).strip(" ._")
    return (value or "recording")[:120]


def _format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _format_eta(seconds: float) -> str:
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return "--:--"
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def _build_hexagon_bar(percent: float, length: int = 12) -> str:
    clamped = max(0.0, min(100.0, float(percent)))
    filled = max(0, min(length, int(round((clamped / 100.0) * length))))
    return ("⬢" * filled) + ("⬡" * (length - filled))


def _normalize_footer_html(footer_text: str = "") -> str:
    heart = tg_emoji("❤️")
    default_footer = f"\n\n<b>Powered by Anujith &amp; Vishnu</b> {heart}\n@Allu_Otts"
    if not footer_text:
        return default_footer
    cleaned = re.sub(r"</?blockquote[^>]*>", "", footer_text, flags=re.I)
    cleaned = re.sub(r"(?m)^\s*>\s*", "", cleaned)
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"<b>\1</b>", cleaned)
    cleaned = cleaned.replace("❤️", heart)
    cleaned = re.sub(r"&(?!amp;|lt;|gt;|quot;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", cleaned)
    cleaned = cleaned.strip()
    return default_footer if (not cleaned or cleaned == "@Allu_Otts") else f"\n\n{cleaned}"


def _build_video_caption(title, channel_name, channel_id, duration_text, size_text, part_index=None, total_parts=None, footer_text=""):
    title_line = f"{title} (Part {part_index}/{total_parts})" if total_parts and total_parts > 1 else title
    footer = _normalize_footer_html(footer_text)
    return (
        f"{tg_emoji('🎬')} Title: {html.escape(title_line)}\n\n"
        f"{tg_emoji('🛜')} Channel Name {tg_emoji('😎')} {html.escape(channel_name)}\n"
        f"🆔 Channel ID: <code>{html.escape(str(channel_id))}</code>\n"
        f"{tg_emoji('⏱')} Time: {html.escape(duration_text)}\n"
        f"{tg_emoji('📄')} Size: <code>{html.escape(size_text)}</code>{footer}"
    )


def _save_playlist(title: str, url: str, added_by: int) -> int:
    with _db_connect() as conn:
        conn.execute(
            "INSERT INTO playlists(title,url,added_by) VALUES(?,?,?) "
            "ON CONFLICT(url) DO UPDATE SET title=excluded.title, added_by=excluded.added_by",
            (title, url, int(added_by)),
        )
        row = conn.execute("SELECT id FROM playlists WHERE url=?", (url,)).fetchone()
        conn.commit()
        return int(row["id"])


def _replace_channels(playlist_id: int, channels: list) -> int:
    with _db_connect() as conn:
        conn.execute("DELETE FROM channels WHERE playlist_id=?", (playlist_id,))
        conn.executemany(
            "INSERT OR IGNORE INTO channels(playlist_id,name,stream_url,headers,group_title) VALUES(?,?,?,?,?)",
            [(playlist_id, n, u, h, g) for n, u, h, g in channels],
        )
        count = conn.execute("SELECT COUNT(*) AS cnt FROM channels WHERE playlist_id=?", (playlist_id,)).fetchone()["cnt"]
        conn.commit()
        return int(count)


def _search_channels(query: str):
    with _db_connect() as conn:
        return conn.execute(
            "SELECT c.id, c.name, c.group_title, p.title AS playlist_title "
            "FROM channels c JOIN playlists p ON p.id=c.playlist_id "
            "WHERE c.name LIKE ? OR c.group_title LIKE ? ORDER BY c.name COLLATE NOCASE",
            (f"%{query}%", f"%{query}%"),
        ).fetchall()


def _get_channel(channel_id: int):
    with _db_connect() as conn:
        return conn.execute(
            "SELECT c.id, c.name, c.stream_url, c.headers, c.group_title, p.title AS playlist_title "
            "FROM channels c JOIN playlists p ON p.id=c.playlist_id WHERE c.id=?",
            (int(channel_id),),
        ).fetchone()


def _parse_m3u(content: str, base_url: str):
    result, pending_name, group, headers = [], None, "", {}
    for raw in content.replace("\r", "").split("\n"):
        line = raw.strip().lstrip("\ufeff")
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            meta = line[len("#EXTINF:"):]
            parts = meta.split(",", 1)
            pending_name = parts[-1].strip().strip('"') if len(parts) > 1 else "Unnamed channel"
            match = re.search(r'group-title="([^"]*)"', meta, re.I)
            group = match.group(1).strip() if match else ""
            headers = {}
        elif line.startswith("#EXTVLCOPT:"):
            opt = line.split(":", 1)[1]
            if "=" in opt:
                k, v = [x.strip() for x in opt.split("=", 1)]
                if k.lower() in ("http-user-agent", "http-referrer", "http-referer"):
                    headers["User-Agent" if k.lower() == "http-user-agent" else "Referer"] = v
        elif not line.startswith("#") and pending_name is not None:
            result.append((pending_name[:250] or "Unnamed channel", urljoin(base_url, line), "\r\n".join(f"{k}: {v}" for k, v in headers.items()), group[:120]))
            pending_name, group, headers = None, "", {}
    return result


def _fetch_playlist(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=35) as resp:
        raw = resp.read(MAX_PLAYLIST_BYTES + 1)
    if len(raw) > MAX_PLAYLIST_BYTES:
        raise RuntimeError("Playlist exceeds the 30 MB import limit.")
    return raw.decode("utf-8-sig", errors="replace")


def get_video_info(video_path: str):
    duration = width = height = 0
    if not shutil.which("ffprobe"):
        return duration, width, height
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration", "-of", "json", video_path],
            capture_output=True, timeout=20,
        )
        if res.returncode == 0:
            data = json.loads(res.stdout.decode("utf-8", "ignore") or "{}")
            duration = int(float((data.get("format") or {}).get("duration") or 0))
            streams = data.get("streams") or []
            if streams:
                width = int(streams[0].get("width") or 0)
                height = int(streams[0].get("height") or 0)
    except Exception:
        log.exception("ffprobe failed for %s", video_path)
    return duration, width, height


def _extract_thumbnail(video_path: str, seek_seconds: int = THUMB_SEEK_SECONDS):
    if not shutil.which("ffmpeg"):
        return None
    thumb_path = video_path + ".thumb.jpg"
    for ss in [max(1, int(seek_seconds)), 0]:
        try:
            res = subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", str(ss), "-i", video_path, "-frames:v", "1", "-vf", "scale=640:-1:force_original_aspect_ratio=decrease", "-q:v", "2", thumb_path],
                capture_output=True, timeout=30,
            )
            if res.returncode == 0 and os.path.isfile(thumb_path) and os.path.getsize(thumb_path) > 512:
                return thumb_path
        except Exception:
            log.exception("Thumbnail extraction failed at ss=%s", ss)
    return None


def _split_recording(path: str):
    if not shutil.which("ffmpeg"):
        return [path]
    stem, _ = os.path.splitext(path)
    pattern = stem + ".part%03d.mp4"
    try:
        completed = subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "segment", "-segment_time", str(SEGMENT_SECONDS), "-reset_timestamps", "1", "-segment_format", "mp4", pattern],
            capture_output=True, timeout=1800,
        )
        parent = os.path.dirname(path) or "."
        parts = [os.path.join(parent, n) for n in sorted(os.listdir(parent)) if n.startswith(os.path.basename(stem) + ".part") and n.endswith(".mp4")]
        parts = [p for p in parts if os.path.isfile(p) and os.path.getsize(p) > 1024]
        if completed.returncode == 0 and parts:
            return parts
    except Exception:
        log.exception("Could not split recording")
    return [path]


def _channel_list_keyboard(token: str, rows, page: int) -> InlineKeyboardMarkup:
    start = page * CHANNELS_PER_PAGE
    keyboard = [
        [InlineKeyboardButton((f"🆔 {r['id']} — {r['name']}" + (f" [{r['group_title']}]" if r["group_title"] else ""))[:60], callback_data=f"cl|s|{token}|{r['id']}")]
        for r in rows[start : start + CHANNELS_PER_PAGE]
    ]
    total_pages = max(1, (len(rows) + CHANNELS_PER_PAGE - 1) // CHANNELS_PER_PAGE)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("❮ BACK", callback_data=f"cl|p|{token}|{page - 1}"))
    nav.append(InlineKeyboardButton("PAGE", callback_data="cl|noop"))
    nav.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="cl|noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton("NEXT ❯", callback_data=f"cl|p|{token}|{page + 1}"))
    if nav:
        keyboard.append(nav)
    return InlineKeyboardMarkup(keyboard)


def _cancel_keyboard(user_id: int, task_id: str, label: str = "✖️ Cancel Recording") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=f"cancel_rec_{user_id}_{task_id}")]])


async def _terminate_process(process):
    if process and process.returncode is None:
        try:
            process.terminate()
            await asyncio.wait_for(process.wait(), timeout=3)
        except Exception:
            try:
                process.kill()
                await process.wait()
            except Exception:
                pass


def _cleanup_task_files(state: dict):
    for thumb in list(state.get("thumbs") or ()):
        try:
            if thumb and os.path.isfile(thumb) and thumb not in USER_THUMBNAILS.values():
                os.remove(thumb)
        except OSError:
            pass
    output_path = state.get("output_path")
    for item in list(state.get("parts") or ()):
        if item != output_path and item and os.path.isfile(item):
            try:
                os.remove(item)
            except OSError:
                pass
    if output_path and os.path.isfile(output_path):
        try:
            os.remove(output_path)
        except OSError:
            pass


async def _force_cancel_state(state: dict):
    state["cancelled"] = True
    if state.get("event"):
        state["event"].set()
    await _terminate_process(state.get("process"))
    current = asyncio.current_task()
    for key in ("upload_task", "worker_task"):
        task = state.get(key)
        if task and task is not current and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5)
            except asyncio.TimeoutError:
                pass
    _cleanup_task_files(state)


def _data_prefix_filter(prefix: str):
    if hasattr(filters, "create"):
        return filters.create(lambda _, __, q: bool(getattr(q, "data", None) and str(q.data).startswith(prefix)))
    return filters.regex(rf"^{re.escape(prefix)}")


def is_admin(uid: int) -> bool:
    return int(uid or 0) in ADMINS


def add_premium(user_id: int, days: int, added_by: int) -> float:
    expires_at = time.time() + (days * 86400)
    with _db_connect() as conn:
        conn.execute(
            "INSERT INTO premium_users(user_id, expires_at, added_by) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at, added_by=excluded.added_by, updated_at=CURRENT_TIMESTAMP",
            (int(user_id), float(expires_at), int(added_by)),
        )
        conn.commit()
    return expires_at


def remove_premium(user_id: int) -> bool:
    with _db_connect() as conn:
        cur = conn.execute("DELETE FROM premium_users WHERE user_id=?", (int(user_id),))
        conn.commit()
        return cur.rowcount > 0


def has_active_premium(user_id: int) -> bool:
    uid = int(user_id or 0)
    if is_admin(uid):
        return True
    now = time.time()
    with _db_connect() as conn:
        row = conn.execute("SELECT expires_at FROM premium_users WHERE user_id=?", (uid,)).fetchone()
        if not row:
            return False
        if float(row["expires_at"]) <= now:
            conn.execute("DELETE FROM premium_users WHERE user_id=?", (uid,))
            conn.commit()
            return False
        return True


def add_rec_premium(user_id: int, added_by: int):
    with _db_connect() as conn:
        conn.execute(
            "INSERT INTO rec_premium_users(user_id, added_by) VALUES(?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET added_by=excluded.added_by",
            (int(user_id), int(added_by)),
        )
        conn.commit()


def remove_rec_premium(user_id: int) -> bool:
    with _db_connect() as conn:
        cur = conn.execute("DELETE FROM rec_premium_users WHERE user_id=?", (int(user_id),))
        conn.commit()
        return cur.rowcount > 0


def has_rec_access(user_id: int) -> bool:
    uid = int(user_id or 0)
    if has_active_premium(uid):
        return True
    with _db_connect() as conn:
        return conn.execute("SELECT 1 FROM rec_premium_users WHERE user_id=?", (uid,)).fetchone() is not None


async def is_user_in_force_sub_channel(client, user_id: int) -> bool:
    if not FORCE_SUB_CHANNEL:
        return True
    try:
        member = await client.get_chat_member(FORCE_SUB_CHANNEL, user_id)
        return str(getattr(member, "status", "")).lower() not in ("left", "banned", "kicked")
    except Exception:
        return True


async def check_access(client, message, require_rec: bool = True) -> bool:
    user = message.from_user
    if not user:
        return False
    uid = user.id
    if is_admin(uid):
        return True
    if uid in BANNED_USERS:
        await send_styled_text(client, message.chat.id, f"{tg_emoji('⚠️')} You are not allowed to use this bot.", reply_to_message_id=message.id)
        return False
    if FORCE_SUB_CHANNEL and not await is_user_in_force_sub_channel(client, uid):
        await send_styled_text(
            client, message.chat.id,
            f"{tg_emoji('🛡')} <b>Join Our Channel First!</b>\n\nYou must join @{html.escape(FORCE_SUB_CHANNEL)} to use this bot.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📢 Update Channel", url=f"https://t.me/{FORCE_SUB_CHANNEL}")]]),
            reply_to_message_id=message.id,
        )
        return False
    if require_rec and not has_rec_access(uid):
        await send_styled_text(client, message.chat.id, NO_SUB_MESSAGE, reply_to_message_id=message.id)
        return False
    return True


async def run_recording_job(client, message, user_id, stream_url, seconds, title, channel_name="Direct Stream", channel_id="URL", headers=""):
    if not is_admin(user_id) and ACTIVE_TASKS.get(user_id, 0) >= MAX_USER_TASKS:
        await send_styled_text(client, message.chat.id, f"{tg_emoji('⏱')} Task limit reached! Max {MAX_USER_TASKS} tasks.", reply_to_message_id=message.id)
        return
    if not shutil.which("ffmpeg"):
        await send_styled_text(client, message.chat.id, f"{tg_emoji('❗️')} FFmpeg is not installed on the server.", reply_to_message_id=message.id)
        return

    task_id = secrets.token_hex(4)
    task_key = (user_id, task_id)
    task_event = register_task(user_id)
    output_path = os.path.abspath(os.path.join(OUTPUT_DIR, f"{_safe_title(title)}_{user_id}_{int(time.time())}.mp4"))
    state = {"cancelled": False, "process": None, "event": task_event, "user_id": user_id, "chat_id": message.chat.id, "status_msg": None, "output_path": output_path, "parts": [], "thumbs": [], "upload_task": None, "worker_task": asyncio.current_task()}
    ACTIVE_RECORDING_TASKS[task_key] = state

    def is_cancelled() -> bool:
        return bool(state["cancelled"] or task_cancelled(user_id) or task_event.is_set())

    try:
        status = await send_styled_text(
            client, message.chat.id,
            f"{tg_emoji('🔥')} <b>Recording Starting...</b>\n"
            f"{tg_emoji('🎬')} Title: <code>{html.escape(title)}</code>\n"
            f"{tg_emoji('🛜')} Channel: <code>{html.escape(channel_name)}</code> (<code>{html.escape(str(channel_id))}</code>)\n"
            f"{tg_emoji('⏱')} Duration: <code>{_format_duration(seconds)}</code>\n\n"
            f"{tg_emoji('➡️')} Connecting to stream...",
            reply_markup=_cancel_keyboard(user_id, task_id),
            reply_to_message_id=message.id,
        )
        state["status_msg"] = status

        command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5", "-user_agent", "Mozilla/5.0"]
        if headers:
            command += ["-headers", headers.rstrip("\r\n") + "\r\n"]
        command += ["-i", stream_url, "-t", str(seconds), "-map", "0:v:0", "-map", "0:a?", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", output_path]

        process = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        state["process"] = process
        started_at = time.monotonic()
        while process.returncode is None:
            if is_cancelled():
                await _terminate_process(process)
                raise asyncio.CancelledError()
            if time.monotonic() - started_at > seconds + 120:
                await _terminate_process(process)
                raise RuntimeError("Recording timed out")
            try:
                await asyncio.wait_for(process.wait(), timeout=0.4)
            except asyncio.TimeoutError:
                pass

        stderr = await process.stderr.read() if process.stderr else b""
        if process.returncode != 0:
            raise RuntimeError(stderr.decode("utf-8", "ignore").strip()[-900:] or f"FFmpeg exited with {process.returncode}")
        raise_if_task_cancelled(user_id)

        if not os.path.isfile(output_path) or os.path.getsize(output_path) < 1024:
            raise RuntimeError("No video was recorded.")

        parts = await asyncio.to_thread(_split_recording, output_path)
        state["parts"] = parts
        total_parts = len(parts)
        recorded_duration, width, height = get_video_info(output_path)
        if recorded_duration <= 0:
            recorded_duration = seconds

        for index, part_path in enumerate(parts, 1):
            if is_cancelled():
                raise asyncio.CancelledError()
            part_duration = max(1, recorded_duration // total_parts)
            caption_html = _build_video_caption(title, channel_name, channel_id, _format_duration(part_duration), human_bytes(os.path.getsize(part_path)), index if total_parts > 1 else None, total_parts if total_parts > 1 else None)
            caption_plain, caption_entities = _extract_custom_emoji_entities(caption_html)
            thumb_path = USER_THUMBNAILS.get(user_id)
            if not thumb_path or not os.path.isfile(thumb_path):
                thumb_path = await asyncio.to_thread(_extract_thumbnail, part_path, THUMB_SEEK_SECONDS)
            if thumb_path:
                state["thumbs"].append(thumb_path)
            upload_state = {"last_edit": 0.0, "start": time.monotonic()}

            async def upload_progress(current, total):
                if is_cancelled():
                    raise asyncio.CancelledError()
                now = time.monotonic()
                if now - upload_state["last_edit"] < 2.0 and current < total:
                    return
                upload_state["last_edit"] = now
                pct = (current / total * 100.0) if total > 0 else 0.0
                speed = current / max(0.001, now - upload_state["start"])
                eta = (total - current) / speed if speed > 0 else float("inf")
                part_label = f" (Part {index}/{total_parts})" if total_parts > 1 else ""
                text = (
                    f"{tg_emoji('⬆️')} <b>Uploading{html.escape(part_label)}...</b>\n"
                    f"<code>{_build_hexagon_bar(pct)}</code> <b>{pct:.1f}%</b>\n"
                    f"{tg_emoji('📄')} <code>{html.escape(human_bytes(current))}</code> / <code>{html.escape(human_bytes(total))}</code>\n"
                    f"{tg_emoji('☄️')} <code>{html.escape(human_bytes(int(speed)))}/s</code> | {tg_emoji('⏱')} <code>{_format_eta(eta)}</code>"
                )
                try:
                    await edit_styled_text(client, status, text, reply_markup=_cancel_keyboard(user_id, task_id, "✖️ Cancel Upload"))
                except Exception:
                    pass

            send_kwargs = {"chat_id": message.chat.id, "video": part_path, "duration": part_duration, "width": width or 0, "height": height or 0, "thumb": thumb_path if thumb_path and os.path.isfile(thumb_path) else None, "supports_streaming": True, "progress": upload_progress}
            upload_coro = client.send_video(caption=caption_plain, caption_entities=caption_entities, **send_kwargs) if (caption_entities and _supports_entities_kwarg(client.send_video)) else client.send_video(caption=caption_html, parse_mode=ParseMode.HTML, **send_kwargs)
            upload_task = asyncio.create_task(upload_coro)
            state["upload_task"] = upload_task
            try:
                await upload_task
            finally:
                state["upload_task"] = None

        if state["status_msg"]:
            await state["status_msg"].delete()
    except asyncio.CancelledError:
        if state["status_msg"]:
            try:
                await state["status_msg"].delete()
            except Exception:
                pass
    except Exception as exc:
        err = f"{tg_emoji('❗️')} <b>Recording failed</b>\n\n<code>{html.escape(str(exc)[:900])}</code>"
        if state["status_msg"]:
            try:
                await edit_styled_text(client, state["status_msg"], err, reply_markup=None)
            except Exception:
                pass
        else:
            await send_styled_text(client, message.chat.id, err, reply_to_message_id=message.id)
        log.exception("Recording task %s failed for user %s", task_id, user_id)
    finally:
        await _terminate_process(state.get("process"))
        _cleanup_task_files(state)
        ACTIVE_RECORDING_TASKS.pop(task_key, None)
        finish_task(user_id)


def create_bot() -> Client:
    if not API_ID or not API_HASH or not BOT_TOKEN:
        raise RuntimeError("Set API_ID, API_HASH, and BOT_TOKEN environment variables.")
    _init_db()
    app = Client("allu_recording_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

    @app.on_message(filters.command("start") & (filters.private | filters.group))
    async def start_cmd(client, message):
        await send_styled_text(
            client, message.chat.id,
            f"{tg_emoji('👑')} <b>Recording Bot Ready!</b>\n\n"
            f"{tg_emoji('▶️')} <code>/Channel_list NAME</code>\n"
            f"{tg_emoji('🔥')} <code>/liverecord CHANNEL_ID HH:MM:SS Title</code>\n"
            f"{tg_emoji('🔗')} <code>/record URL HH:MM:SS Title</code>\n"
            f"{tg_emoji('🔖')} <code>/addplaylist URL</code> (Admin)\n"
            f"{tg_emoji('✨')} <code>/xivtest</code> (Emoji test)",
            reply_to_message_id=message.id,
        )

    @app.on_message(filters.command("xivtest") & (filters.private | filters.group))
    async def xivtest_cmd(client, message):
        sample = (
            f"{tg_emoji('👑')} {tg_emoji('🥇')} {tg_emoji('🔥')} {tg_emoji('✅')} {tg_emoji('❤️')}\n"
            f"Pack: {html.escape(EMOJI_PACK_URL)}"
        )
        msg = await send_styled_text(client, message.chat.id, sample, reply_to_message_id=message.id)
        log.info("xivtest entities: %s", getattr(msg, "entities", None))

    @app.on_message(filters.command(["record", "rec", "recording"]) & (filters.private | filters.group))
    async def record_command(client, message):
        if not await check_access(client, message, require_rec=True):
            return
        parts = (message.text or "").strip().split(maxsplit=3)
        if len(parts) < 4:
            await send_styled_text(client, message.chat.id, f"{tg_emoji('▶️')} Usage: <code>/record URL DURATION TITLE</code>", reply_to_message_id=message.id)
            return
        url, duration_text, title = parts[1], parts[2], _safe_title(parts[3])
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            await send_styled_text(client, message.chat.id, f"{tg_emoji('❗️')} Invalid URL.", reply_to_message_id=message.id)
            return
        try:
            seconds = _parse_duration(duration_text, MAX_URL_RECORD_SECONDS)
        except ValueError:
            await send_styled_text(client, message.chat.id, f"{tg_emoji('❗️')} Invalid duration.", reply_to_message_id=message.id)
            return
        await run_recording_job(client, message, message.from_user.id, url, seconds, title, parsed.hostname, "URL", "")

    @app.on_message(filters.command("liverecord") & (filters.private | filters.group))
    async def liverecord_command(client, message):
        if not await check_access(client, message, require_rec=True):
            return
        parts = (message.text or "").strip().split(maxsplit=3)
        if len(parts) < 4 or not parts[1].isdigit():
            await send_styled_text(client, message.chat.id, f"{tg_emoji('▶️')} Usage: <code>/liverecord CHANNEL_ID HH:MM:SS Title</code>", reply_to_message_id=message.id)
            return
        channel = _get_channel(int(parts[1]))
        if not channel:
            await send_styled_text(client, message.chat.id, f"{tg_emoji('❗️')} Channel not found.", reply_to_message_id=message.id)
            return
        try:
            seconds = _parse_duration(parts[2], MAX_RECORD_SECONDS)
        except ValueError:
            await send_styled_text(client, message.chat.id, f"{tg_emoji('❗️')} Invalid duration.", reply_to_message_id=message.id)
            return
        await run_recording_job(client, message, message.from_user.id, channel["stream_url"], seconds, _safe_title(parts[3]), channel["name"], channel["id"], channel["headers"] or "")

    @app.on_message(filters.command("addplaylist") & (filters.private | filters.group))
    async def add_playlist_cmd(client, message):
        if not message.from_user or not is_admin(message.from_user.id):
            await send_styled_text(client, message.chat.id, f"{tg_emoji('⚠️')} Admin only.", reply_to_message_id=message.id)
            return
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2:
            await send_styled_text(client, message.chat.id, "Usage: <code>/addplaylist URL</code>", reply_to_message_id=message.id)
            return
        url = args[1].strip()
        status = await send_styled_text(client, message.chat.id, f"{tg_emoji('🌐')} Importing...", reply_to_message_id=message.id)
        try:
            channels = _parse_m3u(await asyncio.to_thread(_fetch_playlist, url), url)
            if not channels:
                raise RuntimeError("No channel entries found.")
            title = urlparse(url).hostname or "M3U Playlist"
            playlist_id = _save_playlist(title, url, message.from_user.id)
            count = _replace_channels(playlist_id, channels)
            await edit_styled_text(client, status, f"{tg_emoji('✅')} <b>Playlist imported</b>\n{tg_emoji('🔖')} <code>{html.escape(title)}</code>\n🆔 <code>{playlist_id}</code>\n{tg_emoji('💎')} Channels: <code>{count}</code>")
        except Exception as exc:
            await edit_styled_text(client, status, f"{tg_emoji('❗️')} <code>{html.escape(str(exc)[:300])}</code>")

    @app.on_message(filters.command("Channel_list") & (filters.private | filters.group))
    async def channel_list_cmd(client, message):
        if not await check_access(client, message, require_rec=True):
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await send_styled_text(client, message.chat.id, f"{tg_emoji('🌐')} Usage: <code>/Channel_list NAME</code>", reply_to_message_id=message.id)
            return
        query = parts[1].strip()
        rows = _search_channels(query)
        if not rows:
            await send_styled_text(client, message.chat.id, f"{tg_emoji('❗️')} No matching channels.", reply_to_message_id=message.id)
            return
        token = secrets.token_hex(4)
        CHANNEL_LIST_SESSIONS[token] = {"user_id": message.from_user.id, "query": query, "rows": rows, "created": time.time()}
        total_pages = max(1, (len(rows) + CHANNELS_PER_PAGE - 1) // CHANNELS_PER_PAGE)
        await send_styled_text(client, message.chat.id, f"{tg_emoji('🌐')} Matching: <code>{html.escape(query)}</code>\nFound: <code>{len(rows)}</code>\nPage 1/{total_pages}", reply_markup=_channel_list_keyboard(token, rows, 0), reply_to_message_id=message.id)

    @app.on_callback_query(_data_prefix_filter("cancel_rec_"), group=-1)
    async def cancel_recording_callback(client, callback_query: CallbackQuery):
        m = re.match(r"^cancel_rec_(\d+)_([0-9a-fA-F]+)$", callback_query.data or "")
        if not m:
            await callback_query.answer("Invalid cancel button.", show_alert=True)
            return
        target_uid, task_id = int(m.group(1)), m.group(2)
        clicker_uid = callback_query.from_user.id if callback_query.from_user else 0
        if clicker_uid != target_uid and not is_admin(clicker_uid):
            await callback_query.answer("Not your task.", show_alert=True)
            return
        state = ACTIVE_RECORDING_TASKS.get((target_uid, task_id))
        if state:
            await _force_cancel_state(state)
        try:
            await callback_query.message.delete()
        except Exception:
            await edit_styled_text(client, callback_query.message, f"{tg_emoji('⚠️')} <b>Cancelled!</b>", reply_markup=None)
        await callback_query.answer("Cancelled!", show_alert=False)

    @app.on_callback_query(_data_prefix_filter("cl|"), group=-1)
    async def channel_list_callback(client, callback_query: CallbackQuery):
        data = (callback_query.data or "").split("|")
        if len(data) == 2 and data[1] == "noop":
            await callback_query.answer()
            return
        if len(data) != 4:
            await callback_query.answer("Invalid menu.", show_alert=True)
            return
        action, token, value = data[1], data[2], data[3]
        session = CHANNEL_LIST_SESSIONS.get(token)
        if not session or time.time() - session["created"] > 1800:
            CHANNEL_LIST_SESSIONS.pop(token, None)
            await callback_query.answer("Expired.", show_alert=True)
            return
        rows = session["rows"]
        if action == "p":
            page = int(value)
            total_pages = max(1, (len(rows) + CHANNELS_PER_PAGE - 1) // CHANNELS_PER_PAGE)
            await edit_styled_text(client, callback_query.message, f"{tg_emoji('🌐')} Matching: <code>{html.escape(session['query'])}</code>\nPage {page + 1}/{total_pages}", reply_markup=_channel_list_keyboard(token, rows, page))
            await callback_query.answer()
        elif action == "s":
            channel_id = int(value)
            selected = next((r for r in rows if int(r["id"]) == channel_id), None)
            if not selected:
                await callback_query.answer("Not found.", show_alert=True)
                return
            safe_title = re.sub(r"\s+", " ", selected["name"]).strip()[:100]
            await edit_styled_text(
                client, callback_query.message,
                f"{tg_emoji('✅')} <b>Selected</b>\n<code>{html.escape(selected['name'])}</code> (<code>{channel_id}</code>)\n\n<code>/liverecord {channel_id} 00:01:00 {html.escape(safe_title)}</code>",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data=f"cl|p|{token}|0")]]),
            )
            await callback_query.answer("Selected")

    return app


if __name__ == "__main__":
    create_bot().run()
