"""Non-destructive, account-scoped catalog of workspace files."""

import hashlib
import io
import json
import os
import sqlite3
import subprocess
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import httpx
from PIL import Image

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".3gp", ".3g2", ".avi", ".mkv", ".mpeg", ".mpg"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".avif", ".bmp", ".tif", ".tiff", ".dng"}
DOCUMENT_PROMPT_CHARS = 3000
ANALYSIS_VERSION = 1


@contextmanager
def _connect(directory):
    if any(path.is_symlink() for path in (directory.parent.parent, directory.parent, directory, directory / "catalog.sqlite3")):
        raise OSError("Organization storage is unavailable")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    connection = sqlite3.connect(directory / "catalog.sqlite3", timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("""CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY, size INTEGER NOT NULL, modified INTEGER NOT NULL,
            sha256 TEXT NOT NULL, name TEXT, folder TEXT, status TEXT NOT NULL, error TEXT, picture_id TEXT,
            retry_count INTEGER NOT NULL DEFAULT 0, retry_at REAL, analysis_version INTEGER NOT NULL DEFAULT 1
        )""")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(files)")}
        if not {"retry_count", "retry_at", "analysis_version"}.issubset(columns):
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(files)")}
            for name, definition in (
                ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
                ("retry_at", "REAL"),
                ("analysis_version", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    connection.execute(f"ALTER TABLE files ADD COLUMN {name} {definition}")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def describe_text(text, model, gpu_layers):
    schema = {"type": "object", "properties": {
        "name": {"type": "string"}, "folder": {"type": "string"},
    }, "required": ["name", "folder"]}
    response = httpx.post(
        "http://127.0.0.1:11434/api/generate",
        json={"model": model, "prompt": (
            "Classify this document from its contents. Return JSON: name is a concise title "
            "of at most six words, folder is a broad category of at most three words. "
            "Do not invent details. Document content follows:\n" + text[:DOCUMENT_PROMPT_CHARS]
        ), "stream": False, "format": schema, "think": False,
              "options": {"num_gpu": gpu_layers, "temperature": 0, "num_ctx": 4096, "num_predict": 160},
              "keep_alive": "2m"}, timeout=180, trust_env=False,
    )
    response.raise_for_status()
    value = json.loads(response.json()["response"])
    if not isinstance(value, dict) or not all(isinstance(value.get(key), str) and value[key].strip() for key in ("name", "folder")):
        raise ValueError("Invalid organization labels")
    name = " ".join(value["name"].split())
    folder = " ".join(value["folder"].split())
    if len(name) > 60 or len(name.split()) > 6 or len(folder) > 32 or len(folder.split()) > 3:
        raise ValueError("Organization labels are too long")
    return {"name": name, "folder": folder}


def _hash_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def video_frame(path):
    import imageio_ffmpeg

    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
         "-i", str(path), "-vf", "scale=1024:1024:force_original_aspect_ratio=decrease",
         "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
        capture_output=True, check=True, timeout=60,
    )
    with Image.open(io.BytesIO(result.stdout)) as image:
        return image.convert("RGB")


def document_text(path):
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import fitz
        with fitz.open(path) as document:
            return "\n".join(document.load_page(index).get_text() for index in range(min(len(document), 5)))[:12000]
    if suffix in {".docx", ".xlsx", ".pptx"}:
        with zipfile.ZipFile(path) as archive:
            if sum(item.file_size for item in archive.infolist()) > 50 * 1024 * 1024:
                raise ValueError("Document is too large to analyze")
    if suffix == ".docx":
        from docx import Document
        return "\n".join(paragraph.text for paragraph in Document(path).paragraphs)[:12000]
    if suffix == ".xlsx":
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            return "\n".join(" ".join(str(value) for value in row if value is not None)
                             for sheet in workbook.worksheets[:3]
                             for row in sheet.iter_rows(max_row=100, max_col=30, values_only=True))[:12000]
        finally:
            workbook.close()
    if suffix == ".pptx":
        from pptx import Presentation
        return "\n".join(shape.text for slide in list(Presentation(path).slides)[:10]
                         for shape in slide.shapes if shape.has_text_frame)[:12000]
    if suffix in {".md", ".txt", ".csv", ".json", ".xml", ".html", ".py", ".js", ".ts"}:
        with path.open("r", encoding="utf-8", errors="replace") as source:
            return source.read(12000)
    return ""


def scan_workspace(workspace, directory, model, gpu_layers, picture_directory=None):
    from pymd_editor.server import pictures

    workspace = workspace.resolve()
    seen = set()
    for current, directories, filenames in os.walk(workspace, followlinks=False):
        directories[:] = [name for name in directories if not name.startswith(".") and not (workspace / current / name).is_symlink()]
        for filename in filenames:
            if filename.startswith("."):
                continue
            path = workspace / current / filename
            if path.is_symlink() or not path.is_file():
                continue
            relative = str(path.relative_to(workspace))
            seen.add(relative)
            after = None
            sha256 = None
            prior_retries = 0
            try:
                before = path.stat()
                with _connect(directory) as database:
                    existing = database.execute("SELECT * FROM files WHERE path=?", (relative,)).fetchone()
                unchanged = bool(existing and existing["size"] == before.st_size
                                 and existing["modified"] == before.st_mtime_ns)
                analysis_changed = bool(existing and existing["analysis_version"] < ANALYSIS_VERSION)
                retry_due = bool(existing and unchanged and existing["status"] == "failed"
                                 and existing["picture_id"] is None
                                 and (analysis_changed or existing["retry_count"] < pictures.MAX_RETRIES)
                                 and (analysis_changed or existing["retry_at"] is None
                                      or existing["retry_at"] <= time.time()))
                if (existing and existing["size"] == before.st_size and existing["modified"] == before.st_mtime_ns
                    and (existing["status"] != "pending" or existing["picture_id"])
                    and not retry_due):
                    if existing["picture_id"] and picture_directory:
                        job = pictures.get_picture(picture_directory, existing["picture_id"])
                        if job and job["status"] == "failed":
                            if pictures.retry_failed(picture_directory, existing["picture_id"], model, gpu_layers):
                                job = pictures.get_picture(picture_directory, existing["picture_id"])
                        if job:
                            with _connect(directory) as database:
                                database.execute("UPDATE files SET status=?, name=?, folder=?, error=? WHERE path=?",
                                                 (job["status"] if job["status"] in ("complete", "failed") else "pending",
                                                  job["name"], job["folder"], job["error"], relative))
                    continue
                if retry_due:
                    prior_retries = 0 if analysis_changed else existing["retry_count"]
                sha256 = _hash_file(path)
                after = path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    continue
                with _connect(directory) as database:
                    duplicate = database.execute("SELECT name, folder, picture_id, status FROM files WHERE sha256=? AND path!=? AND (status='complete' OR (status='pending' AND picture_id IS NOT NULL)) LIMIT 1", (sha256, relative)).fetchone()
                    database.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                     (relative, after.st_size, after.st_mtime_ns, sha256,
                                      None, None, "pending", None, None, prior_retries, None, ANALYSIS_VERSION))
                if duplicate:
                    labels = dict(duplicate)
                    picture_id = labels["picture_id"]
                    status = labels["status"]
                elif picture_directory and path.suffix.lower() in IMAGE_EXTS:
                    try:
                        picture_id = pictures.enqueue(picture_directory, workspace, path, model, True, gpu_layers)
                    except RuntimeError as error:
                        if str(error) == "The picture job queue is full":
                            continue
                        raise
                    job = pictures.get_picture(picture_directory, picture_id)
                    if job["sha256"] != sha256:
                        continue
                    status = job["status"] if job["status"] in ("complete", "failed") else "pending"
                    labels = {"name": job["name"], "folder": job["folder"]}
                elif path.suffix.lower() in VIDEO_EXTS:
                    picture_id = None
                    status = "complete"
                    labels = pictures.describe_image(video_frame(path), model, gpu_layers)
                else:
                    picture_id = None
                    status = "complete"
                    text = document_text(path)
                    labels = describe_text(text, model, gpu_layers) if text.strip() else {
                        "name": path.name, "folder": "Other files",
                    }
                latest = path.stat()
                if (latest.st_size, latest.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    continue
                with _connect(directory) as database:
                    database.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                     (relative, after.st_size, after.st_mtime_ns, sha256,
                                      labels["name"], labels["folder"], status,
                                      job["error"] if picture_id and status == "failed" and not duplicate else None,
                                      picture_id, prior_retries, None, ANALYSIS_VERSION))
            except Exception as error:
                if after is not None and sha256 is not None:
                    retries = prior_retries + 1
                    with _connect(directory) as database:
                        database.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                         (relative, after.st_size, after.st_mtime_ns, sha256,
                                          None, None, "failed", "Could not analyze this file", None,
                                          retries, time.time() + pictures.RETRY_DELAY * (2 ** prior_retries),
                                          ANALYSIS_VERSION))
    with _connect(directory) as database:
        for row in database.execute("SELECT path FROM files").fetchall():
            if row["path"] not in seen:
                database.execute("DELETE FROM files WHERE path=?", (row["path"],))
    from pymd_editor.server import logical
    logical.sync(directory, workspace)


def list_groups(directory):
    with _connect(directory) as database:
        rows = database.execute("SELECT * FROM files WHERE status IN ('complete', 'failed') ORDER BY status, folder, name, path").fetchall()
    groups = {}
    for row in rows:
        name = row["name"] or Path(row["path"]).name
        folder = row["folder"] or "Other files"
        entry = groups.setdefault(row["sha256"], {"name": name, "folder": folder, "picture_id": row["picture_id"], "paths": []})
        entry["paths"].append(row["path"])
    return list(groups.values())


def list_problems(directory):
    with _connect(directory) as database:
        return [dict(row) for row in database.execute(
            "SELECT path, status, error FROM files WHERE status != 'complete' ORDER BY path"
        )]


def update_picture_labels(directory, picture_id, name, folder):
    with _connect(directory) as database:
        database.execute(
            "UPDATE files SET name=?, folder=? WHERE picture_id=? AND status='complete'",
            (name, folder, picture_id),
        )
    from pymd_editor.server import logical
    logical.update_picture_labels(directory, picture_id, name, folder)


def start(base_dir, accounts, model, gpu_layers):
    stop = threading.Event()

    def run():
        while not stop.is_set():
            if accounts:
                users = base_dir / ".filespan" / "users"
                workspaces = [(path.name, path) for path in users.iterdir()
                              if len(path.name) == 32 and all(char in "0123456789abcdef" for char in path.name)
                              and path.is_dir() and not path.is_symlink()]
            else:
                workspaces = [("single", base_dir)]
            for owner, workspace in workspaces:
                if stop.is_set():
                    break
                try:
                    scan_workspace(workspace, base_dir / ".filespan" / "organization" / owner, model, gpu_layers,
                                   base_dir / ".filespan" / "picture-index" / owner)
                except (OSError, sqlite3.Error):
                    continue
            stop.wait(15)

    threading.Thread(target=run, daemon=True, name="filespan-organizer").start()
    return stop