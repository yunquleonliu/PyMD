"""
PyMD Editor — Web Server Entry Point

Usage:
    python -m pymd_editor serve [--port 8765] [--dir PATH] [--no-browser]
    python -m pymd_editor.server.serve [--port 8765] [--dir PATH]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import threading
import time
import webbrowser
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pymd serve",
        description="Start the FileSpanweb server (local mode)",
    )
    parser.add_argument(
        "--port", type=int, default=8765,
        help="Port to listen on (default: 8765)",
    )
    parser.add_argument(
        "--dir", type=str, default=str(Path.home()),
        help="Base directory for file operations (default: home)",
    )
    parser.add_argument(
        "--host", type=str, default="127.0.0.1",
        help=(
            "Host/IP to bind to (default: 127.0.0.1 — localhost only). "
            "Use 0.0.0.0 for Docker / server deployments."
        ),
    )
    parser.add_argument(
        "--no-browser", action="store_true",
        help="Do not open a browser window automatically",
    )
    parser.add_argument(
        "--accounts", action="store_true",
        help="Require accounts and keep each account in a separate workspace",
    )
    parser.add_argument(
        "--raw-dir", type=str, default=None,
        help="Separate directory for protected direct-upload originals",
    )
    parser.add_argument(
        "--trusted-proxies", type=str, default=None,
        help="Comma-separated trusted proxy IPs or networks for forwarded headers",
    )
    parser.add_argument(
        "--reload", action="store_true",
        help="Reload on Python and frontend source changes (development only)",
    )
    args = parser.parse_args(argv)

    base_dir = Path(args.dir).expanduser().resolve()
    if not base_dir.is_dir():
        print(f"Error: '{base_dir}' is not a directory.")
        return 1

    _start_server(
        port=args.port,
        host=args.host,
        base_dir=base_dir,
        open_browser=not args.no_browser,
        accounts=args.accounts,
        trusted_proxies=args.trusted_proxies,
        raw_dir=Path(args.raw_dir).expanduser() if args.raw_dir else None,
        reload=args.reload,
    )
    return 0


def _create_app(base_dir: Path, accounts: bool, trusted_proxies: str | None, raw_dir: Path | None):
    from fastapi.staticfiles import StaticFiles

    if accounts:
        os.environ["PYMD_ACCOUNTS"] = "1"
    # Import the shared app + configure base directory
    from pymd_editor.server import api as api_module
    if accounts and not api_module.ACCOUNTS_REQUIRED:
        raise RuntimeError("Account mode must be configured before importing the API")
    if trusted_proxies is not None and not trusted_proxies.strip():
        raise ValueError("--trusted-proxies cannot be empty")
    if api_module.ACCOUNTS_REQUIRED and "*" in (trusted_proxies or os.getenv("FORWARDED_ALLOW_IPS", "")):
        raise ValueError("Wildcard trusted proxies are not allowed with accounts")
    api_module.BASE_DIR = base_dir
    if api_module.ACCOUNTS_REQUIRED:
        api_module.ACCOUNT_STORE = api_module.AccountStore(base_dir)
    elif (base_dir / ".filespan" / "accounts.sqlite3").exists():
        raise RuntimeError("This directory contains accounts. Start with --accounts or choose a separate --dir.")
    if raw_dir is not None and not api_module.DIRECT_ENABLED:
        raise ValueError("--raw-dir requires FILESPAN_WEBRTC=1")
    if api_module.DIRECT_ENABLED:
        if not api_module.ACCOUNTS_REQUIRED:
            raise RuntimeError("Direct uploads require --accounts")
        if api_module.DIRECT_STUN_URL and not api_module.DIRECT_STUN_URL.startswith("stun:"):
            raise ValueError("FILESPAN_WEBRTC_STUN_URL must be a stun: URL")
        if raw_dir is not None:
            if raw_dir.is_symlink():
                raise ValueError("Protected storage must not be a symlink")
            raw_dir = raw_dir.resolve()
            if raw_dir.is_relative_to(base_dir) or base_dir.is_relative_to(raw_dir):
                raise ValueError("Protected storage must be outside the server workspace")
            raw_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        from pymd_editor.server.direct import DirectUploadManager
        api_module.DIRECT_MANAGER = DirectUploadManager(api_module.DIRECT_STUN_URL, raw_dir)

    # Mount the static web frontend AFTER API routes so /api/* takes priority
    static_dir = Path(__file__).parent / "static"
    if static_dir.is_dir():
        api_module.app.mount(
            "/", StaticFiles(directory=str(static_dir), html=True), name="static"
        )
    return api_module.app


def create_reload_app():
    config = json.loads(os.environ["FILESPAN_RELOAD_CONFIG"])
    return _create_app(Path(config["base_dir"]), config["accounts"], config["trusted_proxies"],
                       Path(config["raw_dir"]) if config["raw_dir"] is not None else None)


def _start_server(port: int, base_dir: Path, host: str = "127.0.0.1", open_browser: bool = True,
                  accounts: bool = False, trusted_proxies: str | None = None,
                  raw_dir: Path | None = None, reload: bool = False) -> None:
    import uvicorn

    if reload and importlib.util.find_spec("watchfiles") is None:
        raise RuntimeError("--reload requires watchfiles; install pymd-editor[server]")
    app = _create_app(base_dir, accounts, trusted_proxies, raw_dir)
    from pymd_editor.server import api as api_module

    url = f"http://127.0.0.1:{port}" if host in ("0.0.0.0", "::") else f"http://{host}:{port}"
    print(f"\n  FileSpan →  {url}")
    print(f"  File root    →  {base_dir}")
    print(f"  Accounts     →  {'required' if api_module.ACCOUNTS_REQUIRED else 'disabled (single-user)'}")
    print(f"  API docs     →  {url}/api/docs")
    print("  Press Ctrl+C to stop.\n")

    if open_browser:
        def _open_browser():
            time.sleep(0.9)
            webbrowser.open(url)
        threading.Thread(target=_open_browser, daemon=True).start()

    if reload:
        os.environ["FILESPAN_RELOAD_CONFIG"] = json.dumps({
            "base_dir": str(base_dir), "accounts": accounts, "trusted_proxies": trusted_proxies,
            "raw_dir": str(raw_dir.absolute()) if raw_dir is not None else None,
        })
        uvicorn.run("pymd_editor.server.serve:create_reload_app", host=host, port=port, log_level="warning",
                    forwarded_allow_ips=trusted_proxies, factory=True, reload=True,
                    reload_dirs=[str(Path(__file__).parent.parent)],
                    reload_includes=["*.py", "*.js", "*.css", "*.html"])
    else:
        uvicorn.run(app, host=host, port=port, log_level="warning",
                    forwarded_allow_ips=trusted_proxies)


if __name__ == "__main__":
    raise SystemExit(main())
