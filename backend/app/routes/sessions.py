import time
import uuid
import json
import asyncio
import io
import re
import base64
from pathlib import Path
import httpx
from PIL import Image
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, HTTPException, BackgroundTasks, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..config import NANOGPT_API_KEY, NANOGPT_BASE_URL, UPLOADS_DIR
from ..database import get_db
from ..models_store import get_models_config
from ..prompts import build_system_prompt, SYSTEM_PROMPT

router = APIRouter(prefix="/api/sessions", tags=["sessions"])

class CreateSessionRequest(BaseModel):
    id: Optional[str] = None
    title: Optional[str] = "New Session"
    model: Optional[str] = None
    target_words: Optional[int] = 300

class UpdateSessionRequest(BaseModel):
    title: Optional[str] = None
    model: Optional[str] = None
    target_words: Optional[int] = None

class ChatRequest(BaseModel):
    message: Optional[str] = ""
    model: Optional[str] = None
    thinking: Optional[str] = None
    image_url: Optional[str] = None
    target_words: Optional[int] = Field(default=300, ge=100, le=2000)
    user_message_id: Optional[str] = None
    assistant_message_id: Optional[str] = None

class MessageSchema(BaseModel):
    id: str
    session_id: str
    role: str
    content: str
    thinking: Optional[str] = ""
    image_url: Optional[str] = ""
    target_words: Optional[int] = None
    created_at: int

class SessionDetailSchema(BaseModel):
    id: str
    title: str
    model: str
    target_words: Optional[int] = 300
    created_at: int
    updated_at: int
    messages: List[MessageSchema]

class RewindRequest(BaseModel):
    message_id: str
    include_target: bool = False

class BranchRequest(BaseModel):
    message_id: str

# Global strong-reference set to prevent Python GC from dropping active background tasks
_active_background_tasks: set[asyncio.Task] = set()
_active_session_tasks: Dict[str, set[asyncio.Task]] = {}

def cancel_session_tasks(session_id: str):
    """Cancel any active background LLM generation tasks for this session."""
    tasks = _active_session_tasks.pop(session_id, None)
    if tasks:
        for t in tasks:
            if not t.done():
                t.cancel()

# Vercel serverless functions (used by NanoGPT upstream) enforce a 4.5 MB request body limit.
# Keep serialized LLM messages safely below that ceiling.
MAX_UPSTREAM_PAYLOAD_BYTES = 3_500_000
MAX_TOTAL_IMAGE_BUDGET_BYTES = 2_800_000


def _compress_image_for_llm(
    img_bytes: bytes, max_data_uri_bytes: int, max_dim: int = 1536
) -> Optional[str]:
    """
    Downscales and re-encodes an image as JPEG so the resulting base64 data URI
    fits within `max_data_uri_bytes`.
    """
    try:
        img = Image.open(io.BytesIO(img_bytes))
        if img.mode in ("RGBA", "LA", "P"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[3])
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")
    except Exception as e:
        print(f"[WARN] Failed to decode image for compression: {e}")
        return None

    smallest_uri: Optional[str] = None
    for dim in (max_dim, 1024, 768, 512):
        candidate = img
        if max(candidate.size) > dim:
            w, h = candidate.size
            if w >= h:
                new_size = (dim, max(1, int(h * (dim / w))))
            else:
                new_size = (max(1, int(w * (dim / h))), dim)
            candidate = candidate.resize(new_size, Image.Resampling.LANCZOS)

        for quality in (85, 72, 58, 42):
            buf = io.BytesIO()
            candidate.save(buf, format="JPEG", quality=quality, optimize=True)
            b64_str = base64.b64encode(buf.getvalue()).decode("ascii")
            data_uri = f"data:image/jpeg;base64,{b64_str}"
            smallest_uri = data_uri
            if len(data_uri) <= max_data_uri_bytes:
                return data_uri

    return smallest_uri


def resolve_image_data_uri(
    image_url: Optional[str], max_data_uri_bytes: Optional[int] = None
) -> Optional[str]:
    """
    Resolves an image URL (relative upload path, data URI, or external URL)
    into an OpenAI-compatible data:image/...;base64,... URI.
    When `max_data_uri_bytes` is provided, oversized images are compressed as JPEG.
    """
    if not image_url:
        return None

    image_url = image_url.strip()
    if image_url.startswith("data:image/"):
        if max_data_uri_bytes and len(image_url) > max_data_uri_bytes and "," in image_url:
            try:
                _, encoded = image_url.split(",", 1)
                raw_bytes = base64.b64decode(encoded)
                compressed = _compress_image_for_llm(raw_bytes, max_data_uri_bytes)
                if compressed:
                    return compressed
            except Exception as e:
                print(f"[WARN] Failed to compress inline data URI: {e}")
        return image_url

    # Check for relative uploads path: e.g. /api/uploads/<filename> or /uploads/<filename> or direct filename
    filename = None
    if "/api/uploads/" in image_url:
        filename = image_url.split("/api/uploads/")[1].strip()
    elif "/uploads/" in image_url:
        filename = image_url.split("/uploads/")[1].strip()
    else:
        candidate = Path(image_url).name.strip()
        if candidate and (UPLOADS_DIR / candidate).exists():
            filename = candidate

    if filename:
        filename = filename.split("?")[0].split("#")[0].strip()
        file_path = UPLOADS_DIR / filename
        if file_path.exists() and file_path.is_file():
            ext = file_path.suffix.lower()
            mime_map = {
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".webp": "image/webp",
                ".gif": "image/gif",
            }
            mime = mime_map.get(ext, "image/jpeg")
            try:
                raw_bytes = file_path.read_bytes()
                b64_str = base64.b64encode(raw_bytes).decode("utf-8")
                data_uri = f"data:{mime};base64,{b64_str}"
                if max_data_uri_bytes and len(data_uri) > max_data_uri_bytes:
                    compressed = _compress_image_for_llm(raw_bytes, max_data_uri_bytes)
                    if compressed:
                        return compressed
                return data_uri
            except Exception as e:
                print(f"[WARN] Failed to read image file {file_path}: {e}")

    # Pass through external http/https URLs directly if applicable
    if image_url.startswith("http://") or image_url.startswith("https://"):
        return image_url

    return None

@router.get("")
async def list_sessions():
    """List all sessions sorted by updated_at DESC."""
    query = """
    SELECT 
        s.id, s.title, s.model, s.target_words, s.created_at, s.updated_at,
        COUNT(m.id) as message_count,
        (SELECT content FROM messages WHERE session_id = s.id ORDER BY created_at DESC, rowid DESC LIMIT 1) as last_message
    FROM sessions s
    LEFT JOIN messages m ON s.id = m.session_id
    GROUP BY s.id
    ORDER BY s.updated_at DESC
    """
    async with get_db() as db:
        async with db.execute(query) as cursor:
            rows = await cursor.fetchall()
            return [
                {
                    "id": row["id"],
                    "title": row["title"],
                    "model": row["model"],
                    "target_words": row["target_words"] if "target_words" in row.keys() else 300,
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                    "message_count": row["message_count"],
                    "last_message": row["last_message"] or ""
                }
                for row in rows
            ]

@router.post("")
async def create_session(payload: CreateSessionRequest):
    """Create a new session."""
    session_id = payload.id or uuid.uuid4().hex
    now = int(time.time() * 1000)

    # Resolve default model if not provided
    model = payload.model
    if not model:
        cfg = await get_models_config()
        model = cfg.default_model

    title = payload.title or "New Session"
    target_words = payload.target_words or 300

    async with get_db() as db:
        await db.execute(
            "INSERT INTO sessions (id, title, model, target_words, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, title, model, target_words, now, now)
        )
        await db.commit()

    return {
        "id": session_id,
        "title": title,
        "model": model,
        "target_words": target_words,
        "created_at": now,
        "updated_at": now
    }

@router.get("/{session_id}")
async def get_session(session_id: str):
    """Retrieve session metadata and chronological messages."""
    async with get_db() as db:
        async with db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)) as cursor:
            sess_row = await cursor.fetchone()
            if not sess_row:
                raise HTTPException(status_code=404, detail="Session not found")

        async with db.execute(
            "SELECT id, session_id, role, content, thinking, image_url, target_words, created_at FROM messages WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (session_id,)
        ) as cursor:
            msg_rows = await cursor.fetchall()

    target_words = sess_row["target_words"] if "target_words" in sess_row.keys() else 300

    return {
        "id": sess_row["id"],
        "title": sess_row["title"],
        "model": sess_row["model"],
        "target_words": target_words,
        "created_at": sess_row["created_at"],
        "updated_at": sess_row["updated_at"],
        "messages": [
            {
                "id": row["id"],
                "session_id": row["session_id"],
                "role": row["role"],
                "content": row["content"],
                "thinking": row["thinking"] or "",
                "image_url": row["image_url"] if "image_url" in row.keys() else "",
                "target_words": row["target_words"] if "target_words" in row.keys() else None,
                "created_at": row["created_at"]
            }
            for row in msg_rows
        ]
    }

@router.delete("/{session_id}")
async def delete_session(session_id: str):
    """Delete session and cascade delete messages."""
    cancel_session_tasks(session_id)
    async with get_db() as db:
        # PRAGMA foreign_keys is ON, cascade delete will remove messages
        cursor = await db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        await db.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Session not found")
    return {"success": True, "id": session_id}

@router.post("/{session_id}/cancel")
async def cancel_session_generation(session_id: str):
    """Explicitly cancel any active generation for this session."""
    cancel_session_tasks(session_id)
    return {"success": True, "session_id": session_id}

@router.patch("/{session_id}")
async def update_session(session_id: str, payload: UpdateSessionRequest):
    """Update session title, active model, or target verbosity."""
    now = int(time.time() * 1000)
    updates = []
    params = []

    if payload.title is not None:
        updates.append("title = ?")
        params.append(payload.title)
    if payload.model is not None:
        updates.append("model = ?")
        params.append(payload.model)
    if payload.target_words is not None:
        updates.append("target_words = ?")
        params.append(payload.target_words)

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    updates.append("updated_at = ?")
    params.append(now)
    params.append(session_id)

    async with get_db() as db:
        cursor = await db.execute(
            f"UPDATE sessions SET {', '.join(updates)} WHERE id = ?",
            params
        )
        await db.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Session not found")

        async with db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)) as cur:
            row = await cur.fetchone()

    return {
        "id": row["id"],
        "title": row["title"],
        "model": row["model"],
        "target_words": row["target_words"] if "target_words" in row.keys() else 300,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"]
    }

@router.delete("/{session_id}/messages/{message_id}")
async def delete_message(session_id: str, message_id: str):
    """Delete an individual chat message from a session."""
    cancel_session_tasks(session_id)
    async with get_db() as db:
        async with db.execute("SELECT id FROM sessions WHERE id = ?", (session_id,)) as cursor:
            if not await cursor.fetchone():
                raise HTTPException(status_code=404, detail="Session not found")

        async with db.execute(
            "SELECT id FROM messages WHERE id = ? AND session_id = ?",
            (message_id, session_id)
        ) as cursor:
            if not await cursor.fetchone():
                raise HTTPException(status_code=404, detail="Message not found")

        await db.execute(
            "DELETE FROM messages WHERE id = ? AND session_id = ?",
            (message_id, session_id)
        )

        async with db.execute(
            "SELECT COUNT(*) as count FROM messages WHERE session_id = ?",
            (session_id,)
        ) as cursor:
            count_row = await cursor.fetchone()
            remaining_count = count_row["count"] if count_row else 0

        now = int(time.time() * 1000)
        if remaining_count == 0:
            await db.execute("UPDATE sessions SET title = 'New Session', updated_at = ? WHERE id = ?", (now, session_id))
        else:
            await db.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        await db.commit()

    return {"success": True, "deleted_id": message_id}

@router.post("/{session_id}/rewind")
async def rewind_session(session_id: str, payload: RewindRequest):
    """
    Rewind session history to a target message.
    - If include_target=True: deletes target message and all subsequent messages.
    - If include_target=False: deletes all messages subsequent to target message, preserving target.
    """
    cancel_session_tasks(session_id)
    async with get_db() as db:
        async with db.execute("SELECT id FROM sessions WHERE id = ?", (session_id,)) as cursor:
            if not await cursor.fetchone():
                raise HTTPException(status_code=404, detail="Session not found")

        async with db.execute(
            "SELECT id, created_at, rowid FROM messages WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (session_id,)
        ) as cursor:
            msg_rows = await cursor.fetchall()

        target_idx = -1
        for idx, r in enumerate(msg_rows):
            if r["id"] == payload.message_id:
                target_idx = idx
                break

        if target_idx == -1:
            raise HTTPException(status_code=404, detail="Message not found")

        if payload.include_target:
            to_delete = msg_rows[target_idx:]
        else:
            to_delete = msg_rows[target_idx + 1:]

        if to_delete:
            del_ids = [r["id"] for r in to_delete]
            placeholders = ",".join("?" for _ in del_ids)
            await db.execute(
                f"DELETE FROM messages WHERE id IN ({placeholders}) AND session_id = ?",
                (*del_ids, session_id)
            )

        async with db.execute(
            "SELECT COUNT(*) as count FROM messages WHERE session_id = ?",
            (session_id,)
        ) as cursor:
            count_row = await cursor.fetchone()
            remaining_count = count_row["count"] if count_row else 0

        now = int(time.time() * 1000)
        if remaining_count == 0:
            await db.execute("UPDATE sessions SET title = 'New Session', updated_at = ? WHERE id = ?", (now, session_id))
        else:
            await db.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        await db.commit()

    return {"success": True, "remaining_count": remaining_count}

@router.post("/{session_id}/branch", response_model=SessionDetailSchema)
async def branch_session(session_id: str, payload: BranchRequest):
    """
    Branch a session from a chosen message:
    - Clones all messages up to and including target message into a new session.
    - Assigns collision-resistant suffix e.g. '[Title] (Branch 1)', '[Title] (Branch 2)'.
    - Leaves original session intact.
    """
    async with get_db() as db:
        async with db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)) as cursor:
            orig_session = await cursor.fetchone()
            if not orig_session:
                raise HTTPException(status_code=404, detail="Session not found")

        async with db.execute(
            "SELECT id, session_id, role, content, thinking, image_url, target_words, created_at, rowid FROM messages WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (session_id,)
        ) as cursor:
            msg_rows = await cursor.fetchall()

        target_idx = -1
        for idx, r in enumerate(msg_rows):
            if r["id"] == payload.message_id:
                target_idx = idx
                break

        if target_idx == -1:
            raise HTTPException(status_code=404, detail="Message not found")

        messages_to_clone = msg_rows[:target_idx + 1]

        # Calculate collision-free branch title
        orig_title = orig_session["title"]
        base_title = re.sub(r"(?:\s*\(Branch\s+\d+\))+$", "", orig_title, flags=re.IGNORECASE).strip()
        if not base_title:
            base_title = "Session"

        escaped_base = base_title.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        async with db.execute(
            "SELECT title FROM sessions WHERE title = ? OR title LIKE ? ESCAPE '\\'",
            (base_title, f"{escaped_base} (Branch %)")
        ) as cursor:
            existing_rows = await cursor.fetchall()

        used_numbers = set()
        pattern = re.compile(rf"^{re.escape(base_title)}\s+\(Branch\s+(\d+)\)$", re.IGNORECASE)
        for er in existing_rows:
            t = er["title"]
            m = pattern.match(t)
            if m:
                try:
                    used_numbers.add(int(m.group(1)))
                except ValueError:
                    pass

        next_num = 1
        while next_num in used_numbers:
            next_num += 1

        new_title = f"{base_title} (Branch {next_num})"
        new_session_id = uuid.uuid4().hex
        now = int(time.time() * 1000)
        target_words = orig_session["target_words"] if "target_words" in orig_session.keys() else 300
        model = orig_session["model"]

        # Insert new branched session
        await db.execute(
            "INSERT INTO sessions (id, title, model, target_words, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (new_session_id, new_title, model, target_words, now, now)
        )

        # Clone messages up to target
        cloned_messages = []
        for r in messages_to_clone:
            cloned_id = uuid.uuid4().hex
            r_thinking = r["thinking"] if "thinking" in r.keys() else ""
            r_image_url = r["image_url"] if "image_url" in r.keys() else ""
            r_target_words = r["target_words"] if "target_words" in r.keys() else None
            r_created_at = r["created_at"]

            await db.execute(
                "INSERT INTO messages (id, session_id, role, content, thinking, image_url, target_words, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cloned_id, new_session_id, r["role"], r["content"], r_thinking or "", r_image_url or "", r_target_words, r_created_at)
            )
            cloned_messages.append({
                "id": cloned_id,
                "session_id": new_session_id,
                "role": r["role"],
                "content": r["content"],
                "thinking": r_thinking or "",
                "image_url": r_image_url or "",
                "target_words": r_target_words,
                "created_at": r_created_at
            })

        await db.commit()

    return {
        "id": new_session_id,
        "title": new_title,
        "model": model,
        "target_words": target_words,
        "created_at": now,
        "updated_at": now,
        "messages": cloned_messages
    }

class StreamThinkParser:
    """
    Stateful streaming parser that inspects content deltas in real-time.
    Routes inline <think>, <thought>, or <thinking> text to 'thinking' events,
    and actual prompt generation text to 'content' events, preventing think tags
    from leaking into the prompt display while streaming.
    """
    def __init__(self):
        self.in_think = False
        self.pending = ""

    def process_chunk(self, chunk: str) -> List[tuple[str, str]]:
        text = self.pending + chunk
        self.pending = ""
        events: List[tuple[str, str]] = []

        while text:
            if not self.in_think:
                # Look for opening think tag
                m = re.search(r"<\s*(?:think|thought|thinking)(?:\s+[^>]*)?>", text, re.IGNORECASE)
                if m:
                    content_part = text[:m.start()]
                    if content_part:
                        events.append(("content", content_part))
                    self.in_think = True
                    text = text[m.end():]
                else:
                    # Look for potential partial opening tag at the end (e.g. "<", "<th", "<think")
                    partial_m = re.search(r"<\s*(?:t(?:h(?:i(?:n(?:k(?:i(?:n(?:g)?)?)?)?)?)?)?)?$", text, re.IGNORECASE)
                    if partial_m and partial_m.start() > 0:
                        events.append(("content", text[:partial_m.start()]))
                        self.pending = text[partial_m.start():]
                        text = ""
                    elif partial_m and partial_m.start() == 0:
                        self.pending = text
                        text = ""
                    else:
                        events.append(("content", text))
                        text = ""
            else:
                # Inside think tag, look for closing tag
                m = re.search(r"<\s*\/\s*(?:think|thought|thinking)\s*>", text, re.IGNORECASE)
                if m:
                    think_part = text[:m.start()]
                    if think_part:
                        events.append(("thinking", think_part))
                    self.in_think = False
                    text = text[m.end():]
                else:
                    # Look for partial closing tag at the end
                    partial_m = re.search(r"<\s*\/\s*(?:t(?:h(?:i(?:n(?:k(?:i(?:n(?:g)?)?)?)?)?)?)?)?$", text, re.IGNORECASE)
                    if partial_m and partial_m.start() > 0:
                        events.append(("thinking", text[:partial_m.start()]))
                        self.pending = text[partial_m.start():]
                        text = ""
                    elif partial_m and partial_m.start() == 0:
                        self.pending = text
                        text = ""
                    else:
                        events.append(("thinking", text))
                        text = ""
        return events

    def flush(self) -> List[tuple[str, str]]:
        events: List[tuple[str, str]] = []
        if self.pending:
            target = "thinking" if self.in_think else "content"
            events.append((target, self.pending))
            self.pending = ""
        return events

def clean_prompt_and_thinking(content: str, thinking: str = "") -> tuple[str, str]:
    """
    Extracts any inline thinking/thought tags (<think>...</think>, <thought>...</thought>, <thinking>...</thinking>),
    including unclosed or orphaned closing tags and <details> tags.
    Strips enclosing markdown code blocks (e.g. ```markdown ... ``` or ```text ... ```),
    and returns (cleaned_prompt, combined_thinking).
    """
    if not content:
        return "", thinking or ""

    cleaned = content.strip()
    extracted_thoughts: List[str] = []

    def extract_and_remove_tag(match: re.Match) -> str:
        th = match.group(1).strip()
        if th:
            extracted_thoughts.append(th)
        return ""

    # 1. Closed tags: <think>...</think>, <thought>...</thought>, <thinking>...</thinking>
    tag_regex = re.compile(
        r"<\s*(?:think|thought|thinking)(?:\s+[^>]*)?>([\s\S]*?)<\s*\/\s*(?:think|thought|thinking)\s*>",
        re.IGNORECASE
    )
    cleaned = tag_regex.sub(extract_and_remove_tag, cleaned).strip()

    # 2. Orphaned closing tag at start: e.g. "Some reasoning...</think> Actual prompt"
    orphaned_close_regex = re.compile(
        r"^([\s\S]*?)<\s*\/\s*(?:think|thought|thinking)\s*>",
        re.IGNORECASE
    )
    close_m = orphaned_close_regex.search(cleaned)
    if close_m:
        th = close_m.group(1).strip()
        if th:
            extracted_thoughts.append(th)
        cleaned = cleaned[close_m.end():].strip()

    # 3. Orphaned opening tag: e.g. "Prompt <think> Unfinished reasoning..."
    orphaned_open_regex = re.compile(
        r"<\s*(?:think|thought|thinking)(?:\s+[^>]*)?>([\s\S]*)$",
        re.IGNORECASE
    )
    open_m = orphaned_open_regex.search(cleaned)
    if open_m:
        th = open_m.group(1).strip()
        if th:
            extracted_thoughts.append(th)
        cleaned = cleaned[:open_m.start()].strip()

    # 4. Strip <details> thinking blocks if present: <details...><summary>...</summary>...</details>
    details_regex = re.compile(
        r"<\s*details(?:\s+[^>]*)?>[\s\S]*?<\s*\/\s*details\s*>",
        re.IGNORECASE
    )
    cleaned = details_regex.sub("", cleaned).strip()

    # 5. Extract prompt from enclosing markdown code block if present
    codeblock_full = re.match(r"^```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n```$", cleaned)
    if codeblock_full:
        cleaned = codeblock_full.group(1).strip()
    elif cleaned.startswith("```") and cleaned.endswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2:
            cleaned = "\n".join(lines[1:-1]).strip()
    else:
        embedded_cb = re.search(r"```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n```", cleaned)
        if embedded_cb and (cleaned.lower().startswith("here is") or cleaned.lower().startswith("prompt:") or cleaned.lower().startswith("enhanced prompt:")):
            cleaned = embedded_cb.group(1).strip()

    # 6. Re-run tag check in case think tags were inside the code block
    cleaned = tag_regex.sub(extract_and_remove_tag, cleaned).strip()

    # 7. Normalize whitespace
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n\s*\n\s*\n+", "\n\n", cleaned)
    cleaned = re.sub(r" ?\n ?", "\n", cleaned).strip()

    # 8. Merge thinking
    combined_parts = []
    if thinking and thinking.strip():
        combined_parts.append(thinking.strip())
    for t in extracted_thoughts:
        t_clean = t.strip()
        if t_clean and t_clean not in combined_parts:
            combined_parts.append(t_clean)

    combined_thinking = "\n\n".join(combined_parts)
    return cleaned, combined_thinking

async def save_assistant_message(
    session_id: str,
    msg_id: str,
    content: str,
    created_at: int,
    thinking: str = "",
    target_words: Optional[int] = None
):
    """Commit completed assistant prompt to SQLite."""
    cleaned_content, merged_thinking = clean_prompt_and_thinking(content, thinking)

    now = int(time.time() * 1000)
    try:
        async with get_db() as db:
            await db.execute(
                "INSERT OR REPLACE INTO messages (id, session_id, role, content, thinking, image_url, target_words, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (msg_id, session_id, "assistant", cleaned_content, merged_thinking or "", "", target_words, created_at)
            )
            await db.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, session_id)
            )
            await db.commit()
    except Exception as e:
        print(f"[ERROR] Failed to save assistant message: {e}")

def _serialized_size_bytes(messages: List[Dict[str, Any]]) -> int:
    return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))


def _enforce_payload_budget(
    messages: List[Dict[str, Any]], max_bytes: int = MAX_UPSTREAM_PAYLOAD_BYTES
) -> List[Dict[str, Any]]:
    """
    Ensures the serialized messages array stays below `max_bytes` (Vercel's 4.5 MB limit)
    by stripping older image_url blocks first, keeping the most recent images intact.
    """
    if _serialized_size_bytes(messages) <= max_bytes:
        return messages

    # Drop oldest inline image blocks first (skip system message at index 0)
    for msg in messages[1:]:
        if _serialized_size_bytes(messages) <= max_bytes:
            break
        content = msg.get("content")
        if isinstance(content, list):
            text_parts = [
                b.get("text", "")
                for b in content
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
            ]
            had_image = any(
                isinstance(b, dict) and b.get("type") == "image_url" for b in content
            )
            if had_image:
                if text_parts:
                    msg["content"] = "\n\n".join(text_parts).strip()
                else:
                    msg["content"] = "[Earlier reference image omitted to fit upstream payload limit]"

    return messages


def build_sanitized_llm_messages(all_msgs: List[Any], target_words: int) -> List[Dict[str, Any]]:
    """
    Constructs an OpenAI-compatible messages array with dynamic system prompt budgeting,
    resolving image attachments into data URIs.
    Sanitizes conversation history after any deletions or rewinds:
    1. System prompt at index 0.
    2. Drops empty messages.
    3. Guarantees first non-system message is 'user' (injecting synthetic seed if needed).
    4. Merges consecutive messages of the same role (user+user or assistant+assistant),
       safely combining text and multimodal image blocks.
    5. Guarantees strict alternating roles (system, user, assistant, user, assistant... user).
    6. Enforces upstream payload size budget to prevent 413 FUNCTION_PAYLOAD_TOO_LARGE.
    """
    system_prompt = build_system_prompt(target_words)
    raw_conv: List[Dict[str, Any]] = []

    image_count = sum(
        1
        for m in all_msgs
        if m["role"] == "user" and ("image_url" in m.keys() and (m["image_url"] or "").strip())
    )
    per_image_budget = (
        max(250_000, MAX_TOTAL_IMAGE_BUDGET_BYTES // image_count)
        if image_count > 0
        else MAX_TOTAL_IMAGE_BUDGET_BYTES
    )

    for m in all_msgs:
        m_role = m["role"]
        m_content = (m["content"] or "").strip()
        m_image = m["image_url"] if "image_url" in m.keys() else ""

        if m_role == "user" and m_image:
            data_uri = resolve_image_data_uri(m_image, max_data_uri_bytes=per_image_budget)
            if data_uri:
                blocks = []
                if m_content:
                    blocks.append({"type": "text", "text": m_content})
                blocks.append({
                    "type": "image_url",
                    "image_url": {"url": data_uri}
                })
                raw_conv.append({"role": "user", "content": blocks})
            else:
                if m_content:
                    raw_conv.append({"role": "user", "content": m_content})
        elif m_role == "assistant":
            if m_content:
                raw_conv.append({"role": "assistant", "content": m_content})
        elif m_role == "user":
            if m_content:
                raw_conv.append({"role": "user", "content": m_content})

    if not raw_conv:
        raw_conv = [{"role": "user", "content": "Generate high-quality vision prompt."}]

    # Ensure starts with user
    if raw_conv[0]["role"] == "assistant":
        raw_conv.insert(0, {"role": "user", "content": "Generate high-quality vision prompt."})

    # Merge consecutive identical roles to guarantee strict alternating sequence
    merged: List[Dict[str, Any]] = []
    for item in raw_conv:
        if not merged:
            merged.append(item)
            continue

        prev = merged[-1]
        if prev["role"] == item["role"]:
            if item["role"] == "assistant":
                prev["content"] = f"{prev['content'].strip()}\n\n{item['content'].strip()}".strip()
            else:
                # Merge user messages (may be str or list of multimodal blocks)
                prev_blocks = prev["content"] if isinstance(prev["content"], list) else ([{"type": "text", "text": prev["content"]}] if prev["content"] else [])
                item_blocks = item["content"] if isinstance(item["content"], list) else ([{"type": "text", "text": item["content"]}] if item["content"] else [])
                combined = prev_blocks + item_blocks
                if all(b.get("type") == "text" for b in combined):
                    prev["content"] = "\n\n".join(b["text"] for b in combined if b.get("text")).strip()
                else:
                    prev["content"] = combined
        else:
            merged.append(item)

    # Ensure last message is user
    if merged and merged[-1]["role"] != "user":
        merged.append({"role": "user", "content": "Continue enhancing the prompt."})

    return _enforce_payload_budget([{"role": "system", "content": system_prompt}] + merged)

@router.post("/{session_id}/chat")
async def chat_stream(session_id: str, payload: ChatRequest, request: Request):
    """
    Chat completion with SSE streaming.
    Saves user message immediately to SQLite.
    Loads chronological history with dynamic system prompt budgeting.
    Builds multimodal OpenAI payload if reference image is present.
    Dispatches to NanoGPT with extended thinking.
    Streams SSE to client and guarantees SQLite persistence even on disconnect.
    """
    now = int(time.time() * 1000)
    user_msg_id = payload.user_message_id or uuid.uuid4().hex
    assistant_msg_id = payload.assistant_message_id or uuid.uuid4().hex

    target_words = payload.target_words or 300
    user_text = (payload.message or "").strip()
    image_url = (payload.image_url or "").strip()

    # Default message if only image is uploaded without text
    if not user_text and image_url:
        user_text = "Analyze this reference image and convert it into a prompt."
    elif not user_text and not image_url:
        raise HTTPException(status_code=400, detail="Message or image is required")

    # 1. Verify session exists & save user message
    async with get_db() as db:
        async with db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)) as cursor:
            sess_row = await cursor.fetchone()
            if not sess_row:
                raise HTTPException(status_code=404, detail="Session not found")

        # Save user message immediately with image_url and target_words
        await db.execute(
            "INSERT OR REPLACE INTO messages (id, session_id, role, content, thinking, image_url, target_words, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_msg_id, session_id, "user", user_text, "", image_url, target_words, now)
        )

        # Auto-update session title if it's default or this is the first message in the session
        current_title = sess_row["title"]
        async with db.execute("SELECT COUNT(*) as count FROM messages WHERE session_id = ?", (session_id,)) as cur:
            c_row = await cur.fetchone()
            msg_count = c_row["count"] if c_row else 0

        if msg_count <= 1 or current_title in ("New Session", "Untitled", ""):
            if image_url and user_text.startswith("Analyze this reference image"):
                new_title = "Image-to-Prompt Analysis"
            else:
                new_title = user_text.split("\n")[0][:45]
                if len(user_text.split("\n")[0]) > 45:
                    new_title += "..."
            await db.execute(
                "UPDATE sessions SET title = ?, target_words = ?, updated_at = ? WHERE id = ?",
                (new_title, target_words, now, session_id)
            )
        else:
            await db.execute(
                "UPDATE sessions SET target_words = ?, updated_at = ? WHERE id = ?",
                (target_words, now, session_id)
            )
        await db.commit()

        # Load complete chronological messages
        async with db.execute(
            "SELECT role, content, image_url FROM messages WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (session_id,)
        ) as cursor:
            all_msgs = await cursor.fetchall()

    # 2. Determine model and thinking level
    cfg = await get_models_config()
    model = payload.model or sess_row["model"] or cfg.default_model
    thinking_level = payload.thinking or cfg.default_thinking or "high"

    # 3. Construct NanoGPT OpenAI-compatible payload with sanitized alternating context and multimodal blocks
    messages_payload = build_sanitized_llm_messages(all_msgs, target_words)

    api_payload: Dict[str, Any] = {
        "model": model,
        "messages": messages_payload,
        "stream": True,
    }

    # Pass extended thinking according to NanoGPT docs
    if thinking_level and thinking_level != "none":
        api_payload["reasoning_effort"] = thinking_level

    # 4. Asynchronous resilient stream consumer
    queue: asyncio.Queue[Optional[dict]] = asyncio.Queue()
    completed_event = asyncio.Event()

    async def fetch_upstream_and_persist():
        buffer_content = []
        buffer_thinking = []
        stream_parser = StreamThinkParser()
        target_url = f"{NANOGPT_BASE_URL}/chat/completions"
        headers = {
            "Authorization": f"Bearer {NANOGPT_API_KEY}",
            "Content-Type": "application/json"
        }
        upstream_error: Optional[str] = None
        is_cancelled = False

        try:
            # Emit initial start event with confirmed message IDs
            await queue.put({
                "type": "start",
                "user_message_id": user_msg_id,
                "assistant_message_id": assistant_msg_id
            })

            timeout = httpx.Timeout(connect=15.0, read=120.0, write=15.0, pool=15.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream("POST", target_url, headers=headers, json=api_payload) as response:
                    if response.status_code != 200:
                        error_body = await response.aread()
                        err_text = error_body.decode("utf-8", errors="replace")
                        upstream_error = f"NanoGPT upstream error {response.status_code}: {err_text}"
                        await queue.put({
                            "type": "error",
                            "error": upstream_error
                        })
                        return

                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        line = line.strip()
                        if line == "data: [DONE]":
                            break
                        if line.startswith("data: "):
                            raw_json = line[6:]
                            try:
                                chunk_obj = json.loads(raw_json)
                                choices = chunk_obj.get("choices", [])
                                if not choices:
                                    continue
                                delta = choices[0].get("delta", {})

                                # Extract reasoning / thinking delta if present
                                reasoning_delta = delta.get("reasoning") or delta.get("reasoning_content") or ""
                                if not reasoning_delta and delta.get("reasoning_details"):
                                    details = delta.get("reasoning_details")
                                    if isinstance(details, list):
                                        reasoning_delta = "".join(d.get("text", "") for d in details if isinstance(d, dict))

                                if reasoning_delta:
                                    buffer_thinking.append(reasoning_delta)
                                    await queue.put({
                                        "type": "thinking",
                                        "delta": reasoning_delta
                                    })

                                # Extract prompt content delta and route inline thinking if present
                                content_delta = delta.get("content") or ""
                                if content_delta:
                                    for ev_type, ev_text in stream_parser.process_chunk(content_delta):
                                        if ev_type == "thinking":
                                            buffer_thinking.append(ev_text)
                                            await queue.put({
                                                "type": "thinking",
                                                "delta": ev_text
                                            })
                                        else:
                                            buffer_content.append(ev_text)
                                            await queue.put({
                                                "type": "content",
                                                "delta": ev_text
                                            })
                            except Exception:
                                pass

                    # Flush any remaining parser buffer
                    for ev_type, ev_text in stream_parser.flush():
                        if ev_type == "thinking":
                            buffer_thinking.append(ev_text)
                            await queue.put({
                                "type": "thinking",
                                "delta": ev_text
                            })
                        else:
                            buffer_content.append(ev_text)
                            await queue.put({
                                "type": "content",
                                "delta": ev_text
                            })
        except asyncio.CancelledError:
            is_cancelled = True
            # Persist any partially generated assistant content so message exists in SQLite
            full_content = "".join(buffer_content)
            full_thinking = "".join(buffer_thinking)
            cleaned_content, merged_thinking = clean_prompt_and_thinking(full_content, full_thinking)
            if cleaned_content:
                created_time = int(time.time() * 1000)
                await save_assistant_message(
                    session_id,
                    assistant_msg_id,
                    cleaned_content,
                    created_time,
                    merged_thinking,
                    target_words
                )
            await queue.put(None)
            completed_event.set()
            return
        except Exception as e:
            upstream_error = f"Upstream connection failure: {str(e)}"
            await queue.put({
                "type": "error",
                "error": upstream_error
            })
        finally:
            if not is_cancelled:
                full_content = "".join(buffer_content)
                full_thinking = "".join(buffer_thinking)
                cleaned_content, merged_thinking = clean_prompt_and_thinking(full_content, full_thinking)
                # CRITICAL: Always persist completed prompt or error into SQLite regardless of client disconnect
                created_time = int(time.time() * 1000)
                if cleaned_content:
                    await save_assistant_message(
                        session_id,
                        assistant_msg_id,
                        cleaned_content,
                        created_time,
                        merged_thinking,
                        target_words
                    )
                elif upstream_error:
                    await save_assistant_message(
                        session_id,
                        assistant_msg_id,
                        f"⚠️ Error: {upstream_error}",
                        created_time,
                        "",
                        target_words
                    )
                
                await queue.put({
                    "type": "done",
                    "id": assistant_msg_id,
                    "user_message_id": user_msg_id,
                    "content": cleaned_content,
                    "thinking": merged_thinking,
                    "target_words": target_words
                })
                await queue.put(None)  # Sentinel to close consumer
                completed_event.set()

    # Launch background fetch task and retain strong reference so disconnect or GC cannot cancel the DB write
    bg_task = asyncio.create_task(fetch_upstream_and_persist())
    _active_background_tasks.add(bg_task)
    _active_session_tasks.setdefault(session_id, set()).add(bg_task)

    def _task_done(t: asyncio.Task):
        _active_background_tasks.discard(t)
        tasks = _active_session_tasks.get(session_id)
        if tasks:
            tasks.discard(t)
            if not tasks:
                _active_session_tasks.pop(session_id, None)

    bg_task.add_done_callback(_task_done)

    async def sse_event_generator():
        try:
            while True:
                # Check if client disconnected
                if await request.is_disconnected():
                    # Stop SSE generator; background task continues running to save SQLite prompt
                    break

                try:
                    item = await asyncio.wait_for(queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    if completed_event.is_set() and queue.empty():
                        break
                    # Send keep-alive comment
                    yield ": ping\n\n"
                    continue

                if item is None:
                    break

                event_type = item.get("type", "message")
                data_str = json.dumps(item)
                yield f"event: {event_type}\ndata: {data_str}\n\n"
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        sse_event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )
