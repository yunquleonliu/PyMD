"""
PyMD Editor — FastAPI REST API
Provides all backend logic for the web frontend.
Security: server binds to 127.0.0.1 only; all file paths are validated
against BASE_DIR to prevent path traversal.
"""
from __future__ import annotations

import io
import hashlib
import hmac
import importlib.util
import json
import os
import tempfile
import sqlite3
import uuid
from contextvars import ContextVar
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, TYPE_CHECKING

from fastapi import FastAPI, HTTPException, Query, BackgroundTasks, UploadFile, File, Form, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Bootstrap import path so this module can be run standalone or imported
# ---------------------------------------------------------------------------
import sys
_src = Path(__file__).parent.parent.parent
if str(_src) not in sys.path:
    sys.path.insert(0, str(_src))

from pymd_editor.renderer import MarkdownRenderer
from pymd_editor.exporter import WordExporter
from pymd_editor.config import APP_NAME, APP_VERSION
from pymd_editor.server.accounts import AccountStore, SESSION_SECONDS
if TYPE_CHECKING:
    from pymd_editor.server.direct import DirectUploadManager

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_app: FastAPI):
    organizer_stop = None
    if PICTURE_MODEL:
        from pymd_editor.server import organizer
        organizer_stop = organizer.start(BASE_DIR, ACCOUNTS_REQUIRED, PICTURE_MODEL, PICTURE_GPU_LAYERS)
    yield
    if organizer_stop is not None:
        organizer_stop.set()
    if DIRECT_MANAGER is not None:
        await DIRECT_MANAGER.close()


app = FastAPI(title=APP_NAME, version=APP_VERSION, docs_url="/api/docs", lifespan=lifespan)
ACCOUNTS_REQUIRED = os.getenv("PYMD_ACCOUNTS", "").lower() in ("1", "true", "yes")
ACCOUNT_STORE: Optional[AccountStore] = None
DIRECT_ENABLED = os.getenv("FILESPAN_WEBRTC", "").lower() in ("1", "true", "yes")
DIRECT_STUN_URL = os.getenv("FILESPAN_WEBRTC_STUN_URL", "").strip()
PICTURE_MODEL = os.getenv("FILESPAN_PICTURE_MODEL", "").strip()
PICTURE_GPU_LAYERS = int(os.getenv("FILESPAN_PICTURE_GPU_LAYERS", "0"))
DIRECT_MANAGER: Optional[DirectUploadManager] = None
_request_workspace: ContextVar[Optional[Path]] = ContextVar("request_workspace", default=None)


def _session_cookie(request: Request) -> str:
    return "__Host-filespan_session" if request.url.scheme == "https" else "filespan_session"


@app.middleware("http")
async def account_boundary(request: Request, call_next):
    if not ACCOUNTS_REQUIRED or not request.url.path.startswith("/api/"):
        return await call_next(request)
    if ACCOUNT_STORE is None:
        return JSONResponse({"detail": "Account service is not configured"}, status_code=503)
    if request.url.path in ("/api/account/login", "/api/account/register"):
        if request.url.scheme != "https" and request.url.hostname not in ("localhost", "127.0.0.1", "::1"):
            return JSONResponse({"detail": "Account sign-in requires HTTPS or localhost"}, status_code=400)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-FileSpan-Request") != "1":
        return JSONResponse({"detail": "Missing request verification header"}, status_code=403)
    if request.url.path in ("/api/health", "/api/account/login", "/api/account/register") or request.method == "OPTIONS":
        return await call_next(request)
    user = ACCOUNT_STORE.session_user(request.cookies.get(_session_cookie(request), ""))
    if user is None:
        return JSONResponse({"detail": "Sign in required"}, status_code=401)
    request.state.account = user
    token = _request_workspace.set(ACCOUNT_STORE.workspace(user[0]))
    try:
        return await call_next(request)
    finally:
        _request_workspace.reset(token)

def _cors_origins() -> list[str]:
    defaults = [] if ACCOUNTS_REQUIRED else [
        "http://localhost:8765",
        "http://127.0.0.1:8765",
    ]
    extra = [
        origin.strip()
        for origin in os.getenv("PYMD_CORS_ALLOW_ORIGINS", "").split(",")
        if origin.strip()
    ]
    if ACCOUNTS_REQUIRED and "*" in extra:
        raise ValueError("Wildcard CORS origins are not allowed with accounts")
    return defaults + extra


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=ACCOUNTS_REQUIRED,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

_renderer = MarkdownRenderer()
_word_exporter = WordExporter()

# Base directory for ALL file operations — overridden by serve.py at startup
BASE_DIR: Path = Path.home()
DEPLOYMENT_MODE = os.getenv("PYMD_DEPLOYMENT_MODE", "local")
PUBLIC_BASE_URL = os.getenv("PYMD_PUBLIC_BASE_URL", "").strip()


def _feature_flags() -> dict[str, bool]:
    return {
        "markdown_render": True,
        "markdown_export_word": True,
        "folder_browse": True,
        "pdf_info": True,
        "pdf_extract": True,
        "pdf_merge": True,
        "pdf_insert": True,
        "pdf_to_word": True,
        "pdf_to_excel": True,
        "pdf_to_ppt": True,
        "workspace_sync_manifest": True,
        "workspace_sync_diff": True,
        "server_file_upload": True,
        "user_accounts": ACCOUNTS_REQUIRED,
        "image_enhancement": importlib.util.find_spec("PIL") is not None,
        "picture_organization": bool(PICTURE_MODEL) and importlib.util.find_spec("PIL") is not None,
        "logical_view": True,
        "direct_upload": DIRECT_MANAGER is not None and ACCOUNTS_REQUIRED,
        "direct_download": DIRECT_MANAGER is not None and ACCOUNTS_REQUIRED,
        "protected_direct_upload": (
            DIRECT_MANAGER is not None and DIRECT_MANAGER.raw_root is not None and ACCOUNTS_REQUIRED
        ),
    }


def _convert_pdf_path_to_word(pdf_path: Path, out_path: Path) -> None:
    from pdf2docx import Converter

    cv = Converter(str(pdf_path))
    try:
        cv.convert(str(out_path), start=0, end=None)
    finally:
        cv.close()


def _convert_pdf_path_to_excel(pdf_path: Path, out_path: Path) -> None:
    import fitz, openpyxl

    doc = fitz.open(str(pdf_path))
    try:
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for pg_num, page in enumerate(doc, 1):
            ws = wb.create_sheet(title=f"Page {pg_num}")
            blocks = sorted(page.get_text("blocks"), key=lambda b: (round(b[1] / 10) * 10, b[0]))
            row = 1
            for blk in blocks:
                if blk[6] != 0:
                    continue
                for line in blk[4].strip().splitlines():
                    cells = [c.strip() for c in line.split("\t")] if "\t" in line else [line]
                    for col, val in enumerate(cells, 1):
                        ws.cell(row=row, column=col, value=val)
                    row += 1
        wb.save(str(out_path))
    finally:
        doc.close()


def _convert_pdf_path_to_ppt(pdf_path: Path, out_path: Path) -> None:
    import fitz
    from pptx import Presentation
    from pptx.util import Emu

    doc = fitz.open(str(pdf_path))
    try:
        prs = Presentation()
        prs.slide_width = Emu(13_333_333)
        prs.slide_height = Emu(7_500_000)
        blank = prs.slide_layouts[6]

        for page in doc:
            slide = prs.slides.add_slide(blank)
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
            img_bytes = pix.tobytes("png")

            page_rect = page.rect
            page_ratio = page_rect.width / page_rect.height if page_rect.height else 1.0
            slide_ratio = prs.slide_width / prs.slide_height

            if page_ratio >= slide_ratio:
                width = prs.slide_width
                height = int(width / page_ratio)
                left = 0
                top = int((prs.slide_height - height) / 2)
            else:
                height = prs.slide_height
                width = int(height * page_ratio)
                top = 0
                left = int((prs.slide_width - width) / 2)

            slide.shapes.add_picture(io.BytesIO(img_bytes), left, top, width=width, height=height)

        if len(prs.slides) > 1:
            first_slide = prs.slides._sldIdLst[0]
            prs.slides._sldIdLst.remove(first_slide)

        prs.save(str(out_path))
    finally:
        doc.close()


def _tmp_named(suffix: str) -> Path:
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    path = Path(tmp.name)
    tmp.close()
    return path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sync_root() -> Path:
    root = _workspace_root() / ".pymd_sync"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _workspace_dir(workspace_id: str) -> Path:
    if not workspace_id or workspace_id in (".", "..") or any(ch in workspace_id for ch in r'\/:*?"<>|'):
        raise HTTPException(400, "Invalid workspace_id")
    d = _sync_root() / workspace_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _manifest_path(workspace_id: str) -> Path:
    return _workspace_dir(workspace_id) / "manifest.json"


# ---------------------------------------------------------------------------
# Security helper
# ---------------------------------------------------------------------------

def _workspace_root() -> Path:
    if not ACCOUNTS_REQUIRED:
        return BASE_DIR
    root = _request_workspace.get()
    if root is None:
        raise HTTPException(status_code=401, detail="Sign in required")
    return root


def _safe_path(rel_or_abs: str) -> Path:
    """Resolve *rel_or_abs* and verify it stays within BASE_DIR.

    Raises HTTPException 400 for invalid paths and 403 for path-traversal
    attempts.
    """
    try:
        p = Path(rel_or_abs)
        if not p.is_absolute():
            p = _workspace_root() / p
        p = p.resolve()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid path")

    base = _workspace_root().resolve()
    for name in ("picture-index", "organization"):
        internal = (BASE_DIR / ".filespan" / name).resolve()
        if p == internal or p.is_relative_to(internal):
            raise HTTPException(status_code=403, detail="Internal storage is not accessible")
    try:
        p.relative_to(base)
    except ValueError:
        raise HTTPException(status_code=403, detail="Path outside allowed directory")

    return p


def _relative_workspace_path(path: Path) -> str:
    """Return a workspace-relative path using normalized filesystem paths."""
    relative = path.resolve().relative_to(_workspace_root().resolve())
    return "" if relative == Path(".") else str(relative)


MEDIA_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".avif",
    ".bmp", ".tif", ".tiff", ".dng",
    ".mp4", ".mov", ".m4v", ".webm", ".3gp", ".3g2", ".avi", ".mkv",
    ".mpeg", ".mpg",
}
ALLOWED_WORKSPACE_EXTS = {".md", ".pdf", ".docx", ".xlsx", ".pptx"} | MEDIA_EXTS


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class RenderRequest(BaseModel):
    markdown: str
    dark: bool = False
    base_path: Optional[str] = None


class FileWriteRequest(BaseModel):
    path: str
    content: str


class ExportWordRequest(BaseModel):
    markdown: str
    filename: str = "document.docx"


class WorkspaceFileEntry(BaseModel):
    path: str
    size: int = 0
    modified: float = 0
    sha256: str = ""
    deleted: bool = False


class WorkspaceManifestRequest(BaseModel):
    workspace_id: str
    client_id: Optional[str] = None
    files: list[WorkspaceFileEntry]


class WorkspaceDiffRequest(BaseModel):
    workspace_id: str
    client_id: Optional[str] = None
    files: list[WorkspaceFileEntry]


class WorkspaceUploadRequest(BaseModel):
    workspace_id: str
    path: str
    sha256: str = ""


# ---------------------------------------------------------------------------
# Routes — Health
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "version": APP_VERSION,
        "base_dir": None if ACCOUNTS_REQUIRED else str(BASE_DIR),
        "deployment_mode": DEPLOYMENT_MODE,
        "public_base_url": PUBLIC_BASE_URL,
        "features": _feature_flags(),
    }


class AccountCredentials(BaseModel):
    email: str
    password: str


def _account_response(store: AccountStore, response: Response, request: Request, user: tuple[str, str]) -> dict:
    token = store.create_session(user[0])
    secure = request.url.scheme == "https"
    response.set_cookie(
        _session_cookie(request), token, max_age=SESSION_SECONDS, httponly=True,
        secure=secure, samesite="none" if secure else "lax", path="/",
    )
    return {"email": user[1], "display_name": user[1].split("@", 1)[0], "email_verified": False}


@app.post("/api/account/register")
def register_account(req: AccountCredentials, request: Request, response: Response):
    store = ACCOUNT_STORE
    if not ACCOUNTS_REQUIRED or store is None:
        raise HTTPException(404, "Accounts are not enabled")
    client = request.client.host if request.client else "unknown"
    if not store.limit("register", client, 10, 3600):
        raise HTTPException(429, "Too many registration attempts; try again later")
    try:
        user = store.register(req.email, req.password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "Unable to register this account") from exc
    return _account_response(store, response, request, user)


@app.post("/api/account/login")
def login_account(req: AccountCredentials, request: Request, response: Response):
    store = ACCOUNT_STORE
    if not ACCOUNTS_REQUIRED or store is None:
        raise HTTPException(404, "Accounts are not enabled")
    client = request.client.host if request.client else "unknown"
    if not store.limit("login", client, 30, 600):
        raise HTTPException(429, "Too many sign-in attempts; try again later")
    user = store.verify(req.email, req.password)
    if user is None:
        raise HTTPException(401, "Invalid email or password")
    return _account_response(store, response, request, user)


@app.get("/api/account/me")
def account_me(request: Request):
    if not ACCOUNTS_REQUIRED:
        raise HTTPException(404, "Accounts are not enabled")
    user = request.state.account
    return {"email": user[1], "display_name": user[1].split("@", 1)[0], "email_verified": False}


@app.post("/api/account/logout")
def logout_account(request: Request, response: Response):
    if not ACCOUNTS_REQUIRED or ACCOUNT_STORE is None:
        raise HTTPException(404, "Accounts are not enabled")
    ACCOUNT_STORE.revoke(request.cookies.get(_session_cookie(request), ""))
    secure = request.url.scheme == "https"
    response.delete_cookie(_session_cookie(request), path="/", secure=secure, httponly=True,
                           samesite="none" if secure else "lax")
    return {"ok": True}


class DirectOffer(BaseModel):
    sdp: str
    dir: str = ""
    protected: bool = False
    download_path: Optional[str] = None


def _protected_directory(request: Request) -> Path:
    if not ACCOUNTS_REQUIRED or DIRECT_MANAGER is None or DIRECT_MANAGER.raw_root is None:
        raise HTTPException(404, "Protected direct upload is not enabled")
    if DIRECT_MANAGER.raw_root.is_symlink() or not DIRECT_MANAGER.raw_root.is_dir():
        raise HTTPException(503, "Protected storage is unavailable")
    raw_root = DIRECT_MANAGER.raw_root.resolve()
    base = BASE_DIR.resolve()
    if raw_root.is_relative_to(base) or base.is_relative_to(raw_root):
        raise HTTPException(503, "Protected storage must be outside the server workspace")
    directory = raw_root / request.state.account[0]
    if directory.is_symlink():
        raise HTTPException(503, "Invalid protected storage")
    return directory


@app.get("/api/protected/files")
def protected_files(request: Request):
    directory = _protected_directory(request)
    if not directory.exists():
        return {"files": []}
    files = []
    for metadata_path in sorted(directory.glob("*.json")):
        if metadata_path.is_symlink():
            raise HTTPException(500, "Invalid protected file metadata")
        try:
            record = json.loads(metadata_path.read_text(encoding="utf-8"))
            file_id = record["id"]
            if uuid.UUID(hex=file_id).hex != file_id or metadata_path.name != f"{file_id}.json":
                raise ValueError("Invalid file ID")
            original = directory / f"{file_id}.original"
            if original.is_symlink() or not original.is_file():
                raise ValueError("Protected original is unavailable")
            files.append({
                "id": file_id, "name": record["original_name"],
                "size": record["size"], "sha256": record["sha256"],
            })
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(500, "Unable to read protected file metadata") from exc
    return {"files": files}


@app.get("/api/protected/file/{file_id}")
def protected_file(file_id: str, request: Request):
    directory = _protected_directory(request)
    try:
        if uuid.UUID(hex=file_id).hex != file_id:
            raise ValueError("Invalid file ID")
    except ValueError as exc:
        raise HTTPException(400, "Invalid file ID") from exc
    metadata_path = directory / f"{file_id}.json"
    original_path = directory / f"{file_id}.original"
    if metadata_path.is_symlink() or original_path.is_symlink():
        raise HTTPException(503, "Invalid protected file")
    if not metadata_path.is_file() or not original_path.is_file():
        raise HTTPException(404, "Protected file not found")
    try:
        record = json.loads(metadata_path.read_text(encoding="utf-8"))
        name = record["original_name"]
        if record["id"] != file_id or not isinstance(name, str) or Path(name).name != name:
            raise ValueError("Invalid protected file metadata")
        expected = record["sha256"]
        if not isinstance(expected, str) or len(expected) != 64:
            raise ValueError("Invalid protected file checksum")
        digest = hashlib.sha256()
        with original_path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if not hmac.compare_digest(digest.hexdigest(), expected):
            raise ValueError("Protected original checksum does not match")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(500, "Protected original or metadata failed verification") from exc
    return FileResponse(str(original_path), filename=name, headers={"Cache-Control": "private, no-store"})


@app.get("/api/direct/config")
def direct_config():
    if not ACCOUNTS_REQUIRED or DIRECT_MANAGER is None:
        raise HTTPException(404, "Direct upload is not enabled")
    return {"ice_servers": [{"urls": DIRECT_STUN_URL}] if DIRECT_STUN_URL else [], "max_file_size": 64 * 1024 * 1024}


@app.post("/api/direct/offer")
async def direct_offer(offer: DirectOffer, request: Request):
    if not ACCOUNTS_REQUIRED or DIRECT_MANAGER is None or ACCOUNT_STORE is None:
        raise HTTPException(404, "Direct upload is not enabled")
    if request.url.scheme != "https" and request.url.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise HTTPException(400, "Direct signaling requires HTTPS or localhost")
    if not offer.sdp or len(offer.sdp) > 65536:
        raise HTTPException(400, "Invalid WebRTC offer")
    root = _workspace_root()
    directory = _safe_path(offer.dir) if offer.dir else root
    if not directory.is_dir():
        raise HTTPException(400, "Upload target is not a directory")
    store = ACCOUNT_STORE
    user = request.state.account
    token = request.cookies.get(_session_cookie(request), "")
    raw_directory = None
    if offer.protected and offer.download_path is None:
        raw_directory = _protected_directory(request)
    download_path = None
    download_name = None
    download_root = root
    if offer.download_path is not None:
        if not offer.download_path:
            raise HTTPException(400, "Invalid direct download request")
        if offer.protected:
            protected_file(offer.download_path, request)
            download_root = _protected_directory(request)
            download_path = download_root / f"{offer.download_path}.original"
            download_name = json.loads((download_root / f"{offer.download_path}.json").read_text(encoding="utf-8"))["original_name"]
        else:
            download_path = _safe_path(offer.download_path)
            if not download_path.is_file():
                raise HTTPException(404, "File not found")
            if download_path.suffix.lower() not in ALLOWED_WORKSPACE_EXTS:
                raise HTTPException(400, "Unsupported file type")
    try:
        answer = await DIRECT_MANAGER.answer(
            offer.sdp, download_root, directory, ALLOWED_WORKSPACE_EXTS,
            lambda: store.session_user(token) == user,
            raw_directory, download_path, download_name,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"type": "answer", "sdp": answer}


@app.get("/api/workspaces/sync/manifest")
def workspace_manifest(workspace_id: str = Query(...)):
    manifest_file = _manifest_path(workspace_id)
    if not manifest_file.exists():
        return {
            "workspace_id": workspace_id,
            "updated_at": None,
            "client_id": None,
            "files": [],
        }
    return json.loads(manifest_file.read_text(encoding="utf-8"))


@app.post("/api/workspaces/sync/manifest")
def workspace_manifest_upsert(req: WorkspaceManifestRequest):
    manifest_file = _manifest_path(req.workspace_id)
    payload = {
        "workspace_id": req.workspace_id,
        "client_id": req.client_id,
        "updated_at": _utc_now(),
        "files": [entry.model_dump() for entry in req.files],
    }
    manifest_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "workspace_id": req.workspace_id,
        "file_count": len(req.files),
        "updated_at": payload["updated_at"],
    }


@app.post("/api/workspaces/sync/diff")
def workspace_sync_diff(req: WorkspaceDiffRequest):
    manifest_file = _manifest_path(req.workspace_id)
    remote = {
        item["path"]: item
        for item in json.loads(manifest_file.read_text(encoding="utf-8")).get("files", [])
    } if manifest_file.exists() else {}
    local = {item.path: item.model_dump() for item in req.files}

    upload: list[str] = []
    download: list[str] = []
    conflicts: list[str] = []

    all_paths = sorted(set(remote) | set(local))
    for path in all_paths:
        r = remote.get(path)
        l = local.get(path)
        if r is None and l is not None:
            upload.append(path)
            continue
        if l is None and r is not None:
            download.append(path)
            continue
        if not r or not l:
            continue
        if r.get("deleted") and not l.get("deleted"):
            upload.append(path)
            continue
        if l.get("deleted") and not r.get("deleted"):
            download.append(path)
            continue
        if r.get("sha256") == l.get("sha256"):
            continue
        r_m = float(r.get("modified") or 0)
        l_m = float(l.get("modified") or 0)
        if l_m > r_m:
            upload.append(path)
        elif r_m > l_m:
            download.append(path)
        else:
            conflicts.append(path)

    return {
        "workspace_id": req.workspace_id,
        "upload": upload,
        "download": download,
        "conflicts": conflicts,
        "remote_file_count": len(remote),
        "local_file_count": len(local),
    }


# ---------------------------------------------------------------------------
# Routes — Render
# ---------------------------------------------------------------------------

@app.post("/api/render")
def render(req: RenderRequest):
    """Convert markdown text to full HTML (with CSS + MathJax)."""
    base_path: Optional[str] = None
    if req.base_path:
        # Validate; silently ignore if outside BASE_DIR
        try:
            bp = _safe_path(req.base_path)
            base_path = str(bp)
        except HTTPException:
            pass

    html = _renderer.to_html(req.markdown, dark=req.dark, base_path=base_path)
    return {"html": html}


# ---------------------------------------------------------------------------
# Routes — File operations
# ---------------------------------------------------------------------------

@app.get("/api/files")
def list_files(
    dir: str = Query(default=""),
    types: str = Query(default="md"),          # comma-separated file extensions
):
    """List workspace files in a directory."""
    base = _workspace_root()
    target = _safe_path(dir) if dir else base
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="Not a directory")

    allowed_exts = set()
    for t in types.split(","):
        t = t.strip().lower().lstrip(".")
        if ("." + t) in ALLOWED_WORKSPACE_EXTS:
            allowed_exts.add("." + t)

    items = []
    try:
        for item in sorted(target.iterdir()):
            rel = _relative_workspace_path(item)
            if item.is_dir() and not item.name.startswith("."):
                items.append({"name": item.name, "path": rel, "type": "dir"})
            elif item.is_file() and item.suffix.lower() in allowed_exts:
                stat = item.stat()
                items.append({
                    "name": item.name,
                    "path": rel,
                    "type": "file",
                    "ext":  item.suffix.lower().lstrip("."),
                    "size": stat.st_size,
                    "modified": stat.st_mtime,
                })
    except PermissionError:
        raise HTTPException(status_code=403, detail="Permission denied")

    current_rel = _relative_workspace_path(target)
    return {"files": items, "dir": current_rel}


@app.post("/api/files/upload")
def upload_files(
    dir: str = Form(default=""),
    replace: bool = Form(default=True),
    files: list[UploadFile] = File(...),
):
    base = _workspace_root()
    target_dir = _safe_path(dir) if dir else base
    if not target_dir.is_dir():
        raise HTTPException(status_code=400, detail="Upload target is not a directory")

    saved = []
    for upload in files:
        name = Path(upload.filename or "").name
        if not name:
            raise HTTPException(status_code=400, detail="Invalid filename")
        suffix = Path(name).suffix.lower()
        if suffix not in ALLOWED_WORKSPACE_EXTS:
            raise HTTPException(status_code=400, detail=f"Unsupported file type: {suffix or '(none)'}")

        dest = (target_dir / name).resolve()
        try:
            dest.relative_to(base.resolve())
        except ValueError:
            raise HTTPException(status_code=403, detail="Destination outside allowed directory")
        if dest.exists() and (not replace or suffix in MEDIA_EXTS):
            raise HTTPException(status_code=409, detail=f"File already exists: {name}")

        temp_path = None
        try:
            descriptor, temp_name = tempfile.mkstemp(prefix=".filespan-upload-", dir=target_dir)
            temp_path = Path(temp_name)
            with os.fdopen(descriptor, "wb") as out:
                while True:
                    chunk = upload.file.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
            if suffix in MEDIA_EXTS or not replace:
                os.link(temp_path, dest)
            else:
                os.replace(temp_path, dest)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=f"File already exists: {name}") from exc
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

        stat = dest.stat()
        saved.append({
            "name": dest.name,
            "path": _relative_workspace_path(dest),
            "size": stat.st_size,
            "modified": stat.st_mtime,
            "ext": suffix.lstrip("."),
        })

    return {"ok": True, "dir": _relative_workspace_path(target_dir), "files": saved}


@app.get("/api/file/download")
def download_file(path: str = Query(...)):
    p = _safe_path(path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(str(p), filename=p.name)


@app.get("/api/file/preview")
def preview_media(path: str = Query(...)):
    p = _safe_path(path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if p.suffix.lower() not in MEDIA_EXTS:
        raise HTTPException(status_code=400, detail="Unsupported media type")
    return FileResponse(str(p), filename=p.name, content_disposition_type="inline",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


class ImageEnhanceRequest(BaseModel):
    path: str


class PictureJobRequest(BaseModel):
    path: str
    enhance: bool = True


class PictureLabelRequest(BaseModel):
    name: str
    folder: str


def _organization_directory(request: Request) -> Path:
    owner = request.state.account[0] if ACCOUNTS_REQUIRED else "single"
    root = BASE_DIR / ".filespan"
    index = root / "organization"
    directory = index / owner
    if any(path.is_symlink() for path in (root, index, directory, directory / "catalog.sqlite3")):
        raise HTTPException(503, "Organization storage is unavailable")
    return directory


@app.get("/api/organized")
def organized_view(request: Request):
    from pymd_editor.server import organizer
    return organizer.list_groups(_organization_directory(request))


@app.get("/api/organized/status")
def organized_status(request: Request):
    from pymd_editor.server import organizer
    return organizer.list_problems(_organization_directory(request))


def _sync_logical_view(request: Request):
    from pymd_editor.server import logical, organizer
    directory = _organization_directory(request)
    with organizer._connect(directory):
        pass
    logical.sync(directory, _workspace_root())
    return directory


@app.get("/api/logical")
def logical_view(
    request: Request,
    folder_id: Optional[str] = Query(default=None),
    media: Optional[str] = Query(default=None),
):
    from pymd_editor.server import logical
    directory = _sync_logical_view(request)
    try:
        return logical.view(directory, folder_id, media)
    except ValueError as exc:
        status_code = 400 if "media" in str(exc).lower() else 404
        raise HTTPException(status_code, str(exc)) from exc


@app.get("/api/logical/folders")
def logical_folders(request: Request):
    from pymd_editor.server import logical
    return logical.folder_tree(_sync_logical_view(request))


class LogicalFolderRequest(BaseModel):
    name: str
    parent_id: Optional[str] = None


class LogicalFolderMoveRequest(BaseModel):
    parent_id: Optional[str] = None


class LogicalEntryRequest(BaseModel):
    name: str


class LogicalEntryMoveRequest(BaseModel):
    folder_id: Optional[str] = None


class LogicalAssignRequest(BaseModel):
    source_path: str
    folder_id: Optional[str] = None
    name: Optional[str] = None


@app.post("/api/logical/folders")
def create_logical_folder(req: LogicalFolderRequest, request: Request):
    from pymd_editor.server import logical
    try:
        return logical.create_folder(_sync_logical_view(request), req.name, req.parent_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/logical/folders/{folder_id}/rename")
def rename_logical_folder(folder_id: str, req: LogicalEntryRequest, request: Request):
    from pymd_editor.server import logical
    try:
        return logical.rename_folder(_sync_logical_view(request), folder_id, req.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/logical/folders/{folder_id}/move")
def move_logical_folder(folder_id: str, req: LogicalFolderMoveRequest, request: Request):
    from pymd_editor.server import logical
    try:
        return logical.move_folder(_sync_logical_view(request), folder_id, req.parent_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/logical/folders/{folder_id}/archive")
def archive_logical_folder(folder_id: str, request: Request):
    from pymd_editor.server import logical
    try:
        logical.archive_folder(_sync_logical_view(request), folder_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@app.get("/api/logical/removed")
def removed_logical_items(request: Request):
    from pymd_editor.server import logical
    return logical.removed(_sync_logical_view(request), _workspace_root())


@app.post("/api/logical/folders/{folder_id}/restore")
def restore_logical_folder(folder_id: str, request: Request):
    from pymd_editor.server import logical
    try:
        return logical.restore_folder(_sync_logical_view(request), folder_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/logical/entries/{entry_id}/rename")
def rename_logical_entry(entry_id: str, req: LogicalEntryRequest, request: Request):
    from pymd_editor.server import logical
    try:
        return logical.rename_entry(_sync_logical_view(request), entry_id, req.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/logical/entries/{entry_id}/move")
def move_logical_entry(entry_id: str, req: LogicalEntryMoveRequest, request: Request):
    from pymd_editor.server import logical
    try:
        return logical.move_entry(_sync_logical_view(request), entry_id, req.folder_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/logical/entries/{entry_id}/archive")
def archive_logical_entry(entry_id: str, request: Request):
    from pymd_editor.server import logical
    try:
        logical.archive_entry(_sync_logical_view(request), entry_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@app.post("/api/logical/entries/{entry_id}/restore")
def restore_logical_entry(entry_id: str, request: Request):
    from pymd_editor.server import logical
    try:
        return logical.restore_entry(_sync_logical_view(request), entry_id, _workspace_root())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/logical/entries/assign")
def assign_logical_entry(req: LogicalAssignRequest, request: Request):
    from pymd_editor.server import logical
    source = _safe_path(req.source_path)
    if not source.is_file():
        raise HTTPException(404, "File not found")
    directory = _sync_logical_view(request)
    try:
        return logical.assign_source(directory, _relative_workspace_path(source), req.folder_id, req.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _picture_directory(request: Request) -> Path:
    if not PICTURE_MODEL:
        raise HTTPException(503, "Picture organization is not configured")
    owner = request.state.account[0] if ACCOUNTS_REQUIRED else "single"
    root = BASE_DIR / ".filespan"
    index = root / "picture-index"
    directory = index / owner
    if any(path.is_symlink() for path in (root, index, directory, directory / "catalog.sqlite3")):
        raise HTTPException(503, "Picture storage is unavailable")
    return directory


@app.post("/api/pictures/jobs", status_code=202)
def create_picture_job(req: PictureJobRequest, request: Request):
    from pymd_editor.server import pictures

    directory = _picture_directory(request)
    workspace = _workspace_root().resolve()
    source = _safe_path(req.path)
    if not source.is_file():
        raise HTTPException(404, "File not found")
    if source.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise HTTPException(400, "Unsupported picture type")
    try:
        picture_id = pictures.enqueue(directory, workspace, source, PICTURE_MODEL, req.enhance, PICTURE_GPU_LAYERS)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"id": picture_id}


@app.get("/api/pictures/view")
def picture_view(request: Request):
    from pymd_editor.server import pictures
    return pictures.list_pictures(_picture_directory(request))


@app.get("/api/pictures/jobs")
def picture_jobs(request: Request):
    from pymd_editor.server import pictures
    return pictures.list_jobs(_picture_directory(request))


@app.get("/api/pictures/jobs/{picture_id}")
def picture_job(picture_id: str, request: Request):
    from pymd_editor.server import pictures
    picture = pictures.get_picture(_picture_directory(request), picture_id)
    if picture is None:
        raise HTTPException(404, "Picture not found")
    return picture


@app.post("/api/pictures/{picture_id}/label")
def update_picture_label(picture_id: str, req: PictureLabelRequest, request: Request):
    from pymd_editor.server import organizer, pictures
    try:
        updated = pictures.update_labels(_picture_directory(request), picture_id, req.name, req.folder)
        if updated:
            saved = pictures.get_picture(_picture_directory(request), picture_id)
            assert saved is not None
            organizer.update_picture_labels(
                _organization_directory(request), picture_id, saved["name"], saved["folder"]
            )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not updated:
        raise HTTPException(404, "Picture not found")
    return pictures.get_picture(_picture_directory(request), picture_id)


@app.get("/api/pictures/{picture_id}/{variant}")
def picture_content(picture_id: str, variant: str, request: Request):
    from pymd_editor.server import pictures
    directory = _picture_directory(request)
    picture = pictures.get_picture(directory, picture_id)
    if picture is None or variant not in {"original", "enhanced"}:
        raise HTTPException(404, "Picture not found")
    path = directory / (picture_id + (".original" if variant == "original" else ".png"))
    if not path.is_file() or path.is_symlink() or (variant == "enhanced" and not picture["enhanced"]):
        raise HTTPException(404, "Picture not found")
    if variant == "original":
        try:
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            if not hmac.compare_digest(digest.hexdigest(), picture["sha256"] or ""):
                raise HTTPException(409, "Original picture failed integrity verification")
        except OSError as exc:
            raise HTTPException(503, "Original picture is unavailable") from exc
    media_type = {"JPEG": "image/jpeg", "MPO": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp",
                  "GIF": "image/gif", "BMP": "image/bmp", "TIFF": "image/tiff", "AVIF": "image/avif"}.get(picture["format"])
    return FileResponse(str(path), media_type=media_type if variant == "original" else "image/png",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


@app.post("/api/image/enhance")
def enhance_image(req: ImageEnhanceRequest):
    try:
        from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise HTTPException(503, "Image enhancement is unavailable") from exc

    source = _safe_path(req.path)
    if not source.is_file():
        raise HTTPException(404, "File not found")
    if source.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise HTTPException(400, "Unsupported image type")
    if source.stat().st_size > 50 * 1024 * 1024:
        raise HTTPException(400, "Image exceeds the size limit")
    try:
        with Image.open(source) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"} or image.width * image.height > 20_000_000:
                raise HTTPException(400, "Unsupported image or image dimensions")
            if getattr(image, "n_frames", 1) != 1:
                raise HTTPException(400, "Animated images are not supported")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            alpha = image.getchannel("A")
            enhanced = ImageOps.autocontrast(image.convert("RGB"), cutoff=1)
            enhanced = enhanced.filter(ImageFilter.UnsharpMask(radius=1, percent=75, threshold=3))
            enhanced.putalpha(alpha)
            output = source.with_name(f"{source.stem}-enhanced-{uuid.uuid4().hex[:8]}.png")
            with output.open("xb") as target:
                try:
                    enhanced.save(target, format="PNG")
                except Exception:
                    target.close()
                    output.unlink(missing_ok=True)
                    raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise HTTPException(400, "Could not process image") from exc
    return {"path": _relative_workspace_path(output)}


@app.get("/api/file")
def read_file(path: str = Query(...)):
    p = _safe_path(path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if p.suffix.lower() != ".md":
        raise HTTPException(status_code=400, detail="Only .md files are supported")

    content = p.read_text(encoding="utf-8")
    rel = _relative_workspace_path(p)
    return {"content": content, "path": rel, "name": p.name}


@app.post("/api/file")
def write_file(req: FileWriteRequest):
    p = _safe_path(req.path)
    if p.suffix.lower() != ".md":
        raise HTTPException(status_code=400, detail="Only .md files are supported")

    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(req.content, encoding="utf-8")
    return {"ok": True, "path": _relative_workspace_path(p)}


@app.delete("/api/file")
def delete_file(path: str = Query(...)):
    p = _safe_path(path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if p.suffix.lower() != ".md":
        raise HTTPException(status_code=400, detail="Only .md files are supported")

    p.unlink()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Routes — Export
# ---------------------------------------------------------------------------

@app.post("/api/export/word")
def export_word(req: ExportWordRequest, background_tasks: BackgroundTasks):
    """Export markdown as a .docx file (streamed download)."""
    # Strip any path components from the requested filename
    fname = Path(req.filename).name
    if not fname.lower().endswith(".docx"):
        fname += ".docx"

    tmp = tempfile.NamedTemporaryFile(suffix=".docx", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()

    try:
        _word_exporter.export(req.markdown, tmp_path)
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=str(exc))

    # Clean up temp file after FastAPI finishes streaming the response
    background_tasks.add_task(tmp_path.unlink, True)

    return FileResponse(
        path=str(tmp_path),
        filename=fname,
        media_type=(
            "application/vnd.openxmlformats-officedocument"
            ".wordprocessingml.document"
        ),
    )


# ===========================================================================
# PDF helpers & endpoints
# ===========================================================================

def _require_pdf(p: Path) -> None:
    if p.suffix.lower() != ".pdf":
        raise HTTPException(400, "Only .pdf files are supported")
    if not p.is_file():
        raise HTTPException(404, "File not found")


def _parse_page_ranges(spec: str, total: int) -> list[int]:
    """'1-3, 5, 7' → [0,1,2,4,6] (0-indexed, clamped to valid range)."""
    result: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            for i in range(int(lo_s.strip()) - 1, int(hi_s.strip())):
                if 0 <= i < total:
                    result.add(i)
        elif part.isdigit():
            i = int(part) - 1
            if 0 <= i < total:
                result.add(i)
    return sorted(result)


def _pdf_tmp() -> Path:
    t = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
    p = Path(t.name); t.close(); return p


# ── PDF request models ────────────────────────────────────────────────────────

class PDFExtractRequest(BaseModel):
    path: str
    pages: str           # "1-3, 5, 7"
    filename: str = ""

class PDFMergeRequest(BaseModel):
    paths: list[str]
    filename: str = "merged.pdf"

class PDFInsertRequest(BaseModel):
    base: str
    insert: str
    after_page: int      # 1-indexed; 0 = before page 1
    filename: str = ""

class PDFToWordRequest(BaseModel):
    path: str
    filename: str = ""

class PDFToExcelRequest(BaseModel):
    path: str
    filename: str = ""


# ── PDF stream (in-browser viewer) ──────────────────────────────────────────

@app.get("/api/pdf/stream")
def pdf_stream(path: str = Query(...)):
    """Serve a PDF inline so the browser can render it in an <iframe>."""
    p = _safe_path(path)
    _require_pdf(p)
    return FileResponse(
        str(p),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{p.name}"'},
    )


# ── PDF info & thumbnail ──────────────────────────────────────────────────────

@app.get("/api/pdf/info")
def pdf_info(path: str = Query(...)):
    p = _safe_path(path)
    _require_pdf(p)
    try:
        import fitz
        doc  = fitz.open(str(p))
        meta = doc.metadata
        result = {
            "pages":       len(doc),
            "title":       meta.get("title", ""),
            "author":      meta.get("author", ""),
            "size_bytes":  p.stat().st_size,
            "name":        p.name,
            "path":        _relative_workspace_path(p),
        }
        doc.close()
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/pdf/thumb")
def pdf_thumb(path: str = Query(...), page: int = Query(default=1)):
    """Return a PNG thumbnail of a PDF page."""
    from fastapi.responses import Response as _Resp
    p = _safe_path(path)
    _require_pdf(p)
    try:
        import fitz
        doc   = fitz.open(str(p))
        total = len(doc)
        if page < 1 or page > total:
            raise HTTPException(400, f"Page must be 1–{total}")
        pix = doc.load_page(page - 1).get_pixmap(matrix=fitz.Matrix(0.8, 0.8))
        data = pix.tobytes("png")
        doc.close()
        return _Resp(content=data, media_type="image/png")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


# ── PDF operations ────────────────────────────────────────────────────────────

@app.post("/api/pdf/extract")
def pdf_extract(req: PDFExtractRequest, bg: BackgroundTasks):
    p = _safe_path(req.path);  _require_pdf(p)
    try:
        import fitz
        doc   = fitz.open(str(p))
        pages = _parse_page_ranges(req.pages, len(doc))
        if not pages:
            raise HTTPException(400, "No valid pages in that range")
        out = fitz.open()
        for i in pages:
            out.insert_pdf(doc, from_page=i, to_page=i)
        tmp = _pdf_tmp()
        out.save(str(tmp));  out.close();  doc.close()
        fname = Path(req.filename or (p.stem + "_extract.pdf")).name
        bg.add_task(tmp.unlink, True)
        return FileResponse(str(tmp), filename=fname, media_type="application/pdf")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/pdf/merge")
def pdf_merge(req: PDFMergeRequest, bg: BackgroundTasks):
    if len(req.paths) < 2:
        raise HTTPException(400, "Need at least 2 PDFs to merge")
    paths = [_safe_path(p) for p in req.paths]
    for p in paths:
        _require_pdf(p)
    try:
        import fitz
        merged = fitz.open()
        for p in paths:
            d = fitz.open(str(p));  merged.insert_pdf(d);  d.close()
        tmp = _pdf_tmp()
        merged.save(str(tmp));  merged.close()
        fname = Path(req.filename or "merged.pdf").name
        bg.add_task(tmp.unlink, True)
        return FileResponse(str(tmp), filename=fname, media_type="application/pdf")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/pdf/insert")
def pdf_insert(req: PDFInsertRequest, bg: BackgroundTasks):
    base_p = _safe_path(req.base);    _require_pdf(base_p)
    ins_p  = _safe_path(req.insert);  _require_pdf(ins_p)
    try:
        import fitz
        base = fitz.open(str(base_p))
        ins  = fitz.open(str(ins_p))
        at   = max(0, min(req.after_page, len(base)))
        base.insert_pdf(ins, start_at=at);  ins.close()
        tmp  = _pdf_tmp()
        base.save(str(tmp));  base.close()
        fname = Path(req.filename or (base_p.stem + "_inserted.pdf")).name
        bg.add_task(tmp.unlink, True)
        return FileResponse(str(tmp), filename=fname, media_type="application/pdf")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/pdf/to-word")
def pdf_to_word(req: PDFToWordRequest, bg: BackgroundTasks):
    p = _safe_path(req.path);  _require_pdf(p)
    try:
        tmp_path = _tmp_named(".docx")
        _convert_pdf_path_to_word(p, tmp_path)
        fname = Path(req.filename or (p.stem + ".docx")).name
        bg.add_task(tmp_path.unlink, True)
        return FileResponse(
            str(tmp_path), filename=fname,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/pdf/to-excel")
def pdf_to_excel(req: PDFToExcelRequest, bg: BackgroundTasks):
    p = _safe_path(req.path);  _require_pdf(p)
    try:
        tmp_path = _tmp_named(".xlsx")
        _convert_pdf_path_to_excel(p, tmp_path)
        fname = Path(req.filename or (p.stem + ".xlsx")).name
        bg.add_task(tmp_path.unlink, True)
        return FileResponse(
            str(tmp_path), filename=fname,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


class PDFToPptRequest(BaseModel):
    path: str
    filename: Optional[str] = None


@app.post("/api/pdf/to-ppt")
def pdf_to_ppt(req: PDFToPptRequest, bg: BackgroundTasks):
    p = _safe_path(req.path);  _require_pdf(p)
    try:
        tmp_path = _tmp_named(".pptx")
        _convert_pdf_path_to_ppt(p, tmp_path)
        fname = Path(req.filename or (p.stem + ".pptx")).name
        bg.add_task(tmp_path.unlink, True)
        return FileResponse(
            str(tmp_path), filename=fname,
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


def _uploaded_pdf_to_temp(upload: UploadFile) -> tuple[Path, str]:
    suffix = Path(upload.filename or "upload.pdf").suffix or ".pdf"
    tmp_path = _tmp_named(suffix)
    with tmp_path.open("wb") as f:
        while True:
            chunk = upload.file.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
    return tmp_path, Path(upload.filename or "document.pdf").stem


@app.post("/api/pdf/upload/to-word")
def pdf_upload_to_word(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    filename: Optional[str] = Form(default=None),
):
    src_path, stem = _uploaded_pdf_to_temp(file)
    try:
        _require_pdf(src_path)
        out_path = _tmp_named(".docx")
        _convert_pdf_path_to_word(src_path, out_path)
        out_name = Path(filename or (stem + ".docx")).name
        bg.add_task(src_path.unlink, True)
        bg.add_task(out_path.unlink, True)
        return FileResponse(
            str(out_path), filename=out_name,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    except Exception:
        src_path.unlink(missing_ok=True)
        raise


@app.post("/api/pdf/upload/to-excel")
def pdf_upload_to_excel(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    filename: Optional[str] = Form(default=None),
):
    src_path, stem = _uploaded_pdf_to_temp(file)
    try:
        _require_pdf(src_path)
        out_path = _tmp_named(".xlsx")
        _convert_pdf_path_to_excel(src_path, out_path)
        out_name = Path(filename or (stem + ".xlsx")).name
        bg.add_task(src_path.unlink, True)
        bg.add_task(out_path.unlink, True)
        return FileResponse(
            str(out_path), filename=out_name,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except Exception:
        src_path.unlink(missing_ok=True)
        raise


@app.post("/api/pdf/upload/to-ppt")
def pdf_upload_to_ppt(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    filename: Optional[str] = Form(default=None),
):
    src_path, stem = _uploaded_pdf_to_temp(file)
    try:
        _require_pdf(src_path)
        out_path = _tmp_named(".pptx")
        _convert_pdf_path_to_ppt(src_path, out_path)
        out_name = Path(filename or (stem + ".pptx")).name
        bg.add_task(src_path.unlink, True)
        bg.add_task(out_path.unlink, True)
        return FileResponse(
            str(out_path), filename=out_name,
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )
    except Exception:
        src_path.unlink(missing_ok=True)
        raise


# ===========================================================================
# File management endpoints
# ===========================================================================

class FileRenameRequest(BaseModel):
    path: str
    new_name: str    # bare filename only

class FolderCreateRequest(BaseModel):
    path: str        # relative path for new folder

class FileMoveRequest(BaseModel):
    path: str
    dest: str
    do_copy: bool = False   # renamed from 'copy' to avoid Pydantic BaseModel clash


@app.post("/api/file/rename")
def rename_file(req: FileRenameRequest):
    src = _safe_path(req.path)
    if not src.is_file():
        raise HTTPException(404, "File not found")
    new_name = Path(req.new_name).name
    if not new_name or new_name in (".", ".."):
        raise HTTPException(400, "Invalid filename")
    dst = (src.parent / new_name).resolve()
    try:
        dst.relative_to(_workspace_root().resolve())
    except ValueError:
        raise HTTPException(403, "Destination outside allowed directory")
    if dst.exists():
        raise HTTPException(409, "A file with that name already exists")
    src.rename(dst)
    return {"ok": True, "path": _relative_workspace_path(dst)}


@app.post("/api/folder")
def create_folder(req: FolderCreateRequest):
    p = _safe_path(req.path)
    if p.exists():
        raise HTTPException(409, "Already exists")
    p.mkdir(parents=True)
    return {"ok": True, "path": _relative_workspace_path(p)}


@app.post("/api/file/move")
def move_file(req: FileMoveRequest):
    import shutil
    src  = _safe_path(req.path)
    dest = _safe_path(req.dest)
    if not src.is_file():
        raise HTTPException(404, "Source not found")
    if dest.exists() and not req.do_copy:
        raise HTTPException(409, "Destination already exists")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if req.do_copy:
        shutil.copy2(str(src), str(dest))
    else:
        src.rename(dest)
    return {"ok": True, "path": _relative_workspace_path(dest)}
