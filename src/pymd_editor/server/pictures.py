"""Account-scoped picture analysis and logical views."""

import base64
import hashlib
import io
import json
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import httpx
from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError

executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="filespan-pictures")
_slots = threading.BoundedSemaphore(16)
_active = set()
_lock = threading.Lock()
MAX_BYTES = 50 * 1024 * 1024
MAX_PIXELS = 20_000_000
MAX_RETRIES = 3
RETRY_DELAY = 30


@contextmanager
def _connect(directory):
    if any(path.is_symlink() for path in (directory.parent.parent, directory.parent, directory, directory / "catalog.sqlite3")):
        raise OSError("Picture storage is unavailable")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    connection = sqlite3.connect(directory / "catalog.sqlite3", timeout=10)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("""CREATE TABLE IF NOT EXISTS pictures (
            id TEXT PRIMARY KEY, status TEXT NOT NULL, source TEXT NOT NULL,
            name TEXT, folder TEXT, sha256 TEXT, format TEXT, enhanced INTEGER NOT NULL DEFAULT 0,
            error TEXT, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            retry_count INTEGER NOT NULL DEFAULT 0, retry_at REAL, retryable INTEGER,
            mpo_rechecked INTEGER NOT NULL DEFAULT 1
        )""")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(pictures)")}
        if not {"retry_count", "retry_at", "retryable", "mpo_rechecked"}.issubset(columns):
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(pictures)")}
            for name, definition in (
                ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
                ("retry_at", "REAL"),
                ("retryable", "INTEGER"),
                ("mpo_rechecked", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    connection.execute(f"ALTER TABLE pictures ADD COLUMN {name} {definition}")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _label(value, limit):
    value = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    value = " ".join(value.split()).strip(" .\"'")
    if not value:
        raise ValueError("The picture model returned an empty description")
    return value[:limit]


def describe_image(image, model, gpu_layers):
    preview = image.convert("RGB")
    preview.thumbnail((1024, 1024))
    buffer = io.BytesIO()
    preview.save(buffer, format="JPEG", quality=85)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    schema = {"type": "object", "properties": {
        "name": {"type": "string"}, "folder": {"type": "string"},
    }, "required": ["name", "folder"]}
    response = httpx.post(
        "http://127.0.0.1:11434/api/generate",
        json={"model": model, "prompt": (
            "Identify the main visible subject. Return JSON with name and folder. "
            "Name: a concise, accurate title of 2 to 6 words, no sentence or punctuation. "
            "Folder: a broad category of 1 to 3 words. Do not invent details or copy random text."
        ), "images": [encoded], "stream": False, "format": schema, "think": False,
              "options": {"num_gpu": gpu_layers, "temperature": 0, "num_ctx": 4096, "num_predict": 160},
              "keep_alive": "2m"},
        timeout=180, trust_env=False,
    )
    response.raise_for_status()
    result = json.loads(response.json()["response"])
    if not isinstance(result, dict) or not all(isinstance(result.get(key), str) for key in ("name", "folder")):
        raise ValueError("The picture model returned invalid labels")
    name = _label(result["name"], 120)
    folder = _label(result["folder"], 60)
    if len(name) > 60 or len(name.split()) > 6 or len(folder) > 32 or len(folder.split()) > 3:
        raise ValueError("The picture model returned overly long labels")
    return {"name": name, "folder": folder}


def _run(directory, picture_id, model, enhance, gpu_layers):
    retryable = False
    try:
        with _connect(directory) as database:
            database.execute("UPDATE pictures SET status = ? WHERE id = ?", ("running", picture_id))
            picture = database.execute("SELECT enhanced FROM pictures WHERE id = ?", (picture_id,)).fetchone()
        content = (directory / (picture_id + ".original")).read_bytes()
        with Image.open(io.BytesIO(content)) as image:
            image_format = image.format
            if image_format not in {"JPEG", "MPO", "PNG", "WEBP", "GIF", "BMP", "TIFF", "AVIF"} or image.width * image.height > MAX_PIXELS:
                raise ValueError("Unsupported picture or dimensions")
            if image_format != "MPO" and getattr(image, "n_frames", 1) != 1:
                raise ValueError("Animated pictures are not supported")
            if image_format == "MPO":
                image.seek(0)
            image = ImageOps.exif_transpose(image).convert("RGBA")
        with _connect(directory) as database:
            database.execute("UPDATE pictures SET format=? WHERE id=?", (image_format, picture_id))
        if enhance and not picture["enhanced"]:
            alpha = image.getchannel("A")
            enhanced = ImageOps.autocontrast(image.convert("RGB"), cutoff=1)
            enhanced = enhanced.filter(ImageFilter.UnsharpMask(radius=1, percent=75, threshold=3))
            enhanced.putalpha(alpha)
            enhanced_path = directory / (picture_id + ".png")
            # A crash can leave an incomplete derivative before the catalog is updated.
            enhanced_path.unlink(missing_ok=True)
            with enhanced_path.open("xb") as file:
                enhanced.save(file, format="PNG")
            with _connect(directory) as database:
                database.execute("UPDATE pictures SET enhanced=1 WHERE id=?", (picture_id,))
        try:
            result = describe_image(image, model, gpu_layers)
        except httpx.HTTPStatusError as error:
            retryable = error.response.status_code in (408, 429) or error.response.status_code >= 500
            raise
        except (httpx.RequestError, ValueError, KeyError, TypeError):
            retryable = True
            raise
        name = _label(result["name"], 120)
        folder = _label(result["folder"], 60)
        with _connect(directory) as database:
            database.execute(
                "UPDATE pictures SET status=?, name=?, folder=?, sha256=?, format=?, enhanced=?, error=NULL, retry_at=NULL, retryable=NULL WHERE id=?",
                ("complete", name, folder, hashlib.sha256(content).hexdigest(), image_format, int(enhance), picture_id),
            )
    except Exception:
        with _connect(directory) as database:
            retries = database.execute("SELECT retry_count FROM pictures WHERE id=?", (picture_id,)).fetchone()["retry_count"]
            database.execute(
                "UPDATE pictures SET status=?, error=?, retryable=?, retry_at=? WHERE id=?",
                ("failed", "Picture processing failed; check the image and local model service",
                 int(retryable), time.time() + RETRY_DELAY * (2 ** retries), picture_id),
            )
    finally:
        with _lock:
            _active.discard((str(directory), picture_id))
        _slots.release()


def enqueue(directory, workspace, source, model, enhance, gpu_layers):
    if not _slots.acquire(blocking=False):
        raise RuntimeError("The picture job queue is full")
    picture_id = uuid.uuid4().hex
    original = directory / (picture_id + ".original")
    try:
        source = source.resolve(strict=True)
        if not source.is_relative_to(workspace.resolve()) or not source.is_file():
            raise ValueError("Picture is unavailable")
        with source.open("rb") as file:
            content = file.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            raise ValueError("Picture exceeds the 50 MiB limit")
        with _connect(directory) as database:
            with original.open("xb") as file:
                file.write(content)
            database.execute("INSERT INTO pictures (id, status, source, sha256, mpo_rechecked) VALUES (?, ?, ?, ?, 1)",
                             (picture_id, "queued", str(source.relative_to(workspace)), hashlib.sha256(content).hexdigest()))
        with _lock:
            _active.add((str(directory), picture_id))
        executor.submit(_run, directory, picture_id, model, enhance, gpu_layers)
    except Exception:
        with _lock:
            _active.discard((str(directory), picture_id))
        original.unlink(missing_ok=True)
        _slots.release()
        raise
    return picture_id


def retry_failed(directory, picture_id, model, gpu_layers):
    if not _slots.acquire(blocking=False):
        return False
    active = (str(directory), picture_id)
    try:
        with _connect(directory) as database:
            job = database.execute(
                "SELECT format, mpo_rechecked FROM pictures WHERE id=? AND status='failed'", (picture_id,)
            ).fetchone()
            if job and not job["mpo_rechecked"]:
                is_mpo = False
                if job["format"] is None:
                    try:
                        with Image.open(directory / (picture_id + ".original")) as image:
                            is_mpo = image.format == "MPO"
                    except (UnidentifiedImageError, FileNotFoundError):
                        pass
                database.execute(
                    "UPDATE pictures SET mpo_rechecked=1, "
                    "retryable=CASE WHEN ? THEN 1 ELSE retryable END, "
                    "retry_count=CASE WHEN ? THEN 0 ELSE retry_count END, "
                    "retry_at=CASE WHEN ? THEN NULL ELSE retry_at END "
                    "WHERE id=? AND status='failed' AND mpo_rechecked=0",
                    (is_mpo, is_mpo, is_mpo, picture_id),
                )
            result = database.execute(
                "UPDATE pictures SET status='queued', error=NULL, retry_count=retry_count+1, retry_at=NULL "
                "WHERE id=? AND status='failed' AND COALESCE(retryable, 1)=1 "
                "AND retry_count<? AND (retry_at IS NULL OR retry_at<=?)",
                (picture_id, MAX_RETRIES, time.time()),
            )
            if not result.rowcount:
                _slots.release()
                return False
            with _lock:
                _active.add(active)
        executor.submit(_run, directory, picture_id, model, True, gpu_layers)
    except Exception:
        with _lock:
            _active.discard(active)
        with _connect(directory) as database:
            database.execute("UPDATE pictures SET status='failed', error=?, retry_at=? WHERE id=? AND status='queued'",
                             ("Could not queue picture retry", time.time() + RETRY_DELAY, picture_id))
        _slots.release()
        raise
    return True


def get_picture(directory, picture_id):
    if not re.fullmatch(r"[0-9a-f]{32}", picture_id):
        return None
    with _connect(directory) as database:
        row = database.execute("SELECT * FROM pictures WHERE id = ?", (picture_id,)).fetchone()
        if row and row["status"] in {"queued", "running"}:
            with _lock:
                active = (str(directory), picture_id) in _active
            if not active:
                database.execute("UPDATE pictures SET status=?, error=?, retryable=1, retry_at=? WHERE id=?",
                                 ("failed", "Picture processing was interrupted", time.time() + RETRY_DELAY, picture_id))
                row = database.execute("SELECT * FROM pictures WHERE id = ?", (picture_id,)).fetchone()
        return dict(row) if row else None


def list_pictures(directory):
    with _connect(directory) as database:
        return [dict(row) for row in database.execute(
            "SELECT id, name, folder, source, enhanced FROM pictures WHERE status = 'complete' ORDER BY folder, name"
        )]


def list_jobs(directory):
    with _connect(directory) as database:
        rows = list(database.execute(
            """SELECT current.id
               FROM pictures AS current
               WHERE current.status != 'failed'
                  OR NOT EXISTS (
                      SELECT 1 FROM pictures AS completed
                      WHERE completed.source = current.source
                        AND completed.sha256 = current.sha256
                        AND completed.status = 'complete'
                  )
               ORDER BY current.created DESC, current.rowid DESC
               LIMIT 100"""
        ))
    return [get_picture(directory, row["id"]) for row in rows]


def update_labels(directory, picture_id, name, folder):
    if not re.fullmatch(r"[0-9a-f]{32}", picture_id):
        return False
    name = _label(name, 120)
    folder = _label(folder, 60)
    with _connect(directory) as database:
        result = database.execute("UPDATE pictures SET name=?, folder=? WHERE id=? AND status='complete'",
                                  (name, folder, picture_id))
        return result.rowcount == 1