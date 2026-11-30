# Development

FileSpan is the product name. The existing `pymd_editor` package, `pymd`
command, configuration keys, and workspace data paths retain their names to
avoid breaking existing installations.

## Code map

| Path | Responsibility |
|---|---|
| `src/pymd_editor/main.py` | Chooses the Qt desktop app or `serve` command |
| `src/pymd_editor/app.py` | Qt desktop window and editor workflows |
| `src/pymd_editor/renderer.py` | Markdown-to-HTML rendering |
| `src/pymd_editor/exporter.py` | Document export |
| `src/pymd_editor/wysiwyg_editor.py` and `html_to_markdown.py` | Desktop WYSIWYG editing and conversion |
| `src/pymd_editor/server/serve.py` | FastAPI/uvicorn startup and static UI hosting |
| `src/pymd_editor/server/api.py` | File, render, export, PDF, and workspace API |
| `src/pymd_editor/server/accounts.py` | Opt-in account and session storage |
| `src/pymd_editor/server/static/` | Browser UI source assets |
| `docs/` | Built static browser assets; generated from `server/static/` |

The browser UI and Qt desktop app are separate frontends. The browser UI uses the API when one is available and has a limited browser-side mode. Preserve that distinction when changing features.

The product direction is a private file workspace across devices, with local and self-hosted use first. Device pairing, real sync, secure sharing, offline pinning, and QuickRT/QuickRL integration are future work; do not present them as available. Sync must not silently overwrite changes or be presented as a backup.

The proposed protected-original, working-copy, and logical-view architecture is
described in [FILE_MANAGEMENT_DESIGN.md](FILE_MANAGEMENT_DESIGN.md). It is a
design draft, not a description of existing file-operation guarantees.

## Direct-connect direction

The experimental direct-transfer path uses WebRTC without the native QuickRT client. Authenticated FileSpan HTTPS API requests exchange offers and answers; uploads and downloads use a direct data channel. A reachable STUN service can supply server-reflexive candidates. This does not implement a separate cloud rendezvous service, device pairing, automatic sync or TURN fallback. Previews and other API operations may still transfer file content over HTTPS. See [DEPLOYMENT.md](DEPLOYMENT.md) for limits and the trusted-signaling requirement.

With `--raw-dir`, a separate protected direct-upload flow verifies a client
SHA-256 and saves an account-scoped original outside the ordinary workspace,
plus a working copy in that workspace. `/api/protected/files` and
`/api/protected/file/{id}` list and download originals. Legacy HTTP and direct
uploads remain unchanged; working-copy operations still use the real file tree.
This initial flow is not the logical-view or versioning architecture in the
design draft, and two copies on one disk are not an independent backup.

## Backend capabilities

The API is documented at `/api/docs` while the server is running. Its main
routes include:

- `GET /api/health` — version, deployment mode, and capability flags.
- `POST /api/render` — render Markdown to HTML.
- `/api/files`, `/api/file`, `/api/folder` — browse and operate on server files.
- `POST /api/files/upload` and `GET /api/file/download` — transfer selected
  files to or from the server.
- `GET /api/file/preview` — serve supported workspace media inline; actual
  image and video playback depends on browser format and codec support.
- `POST /api/image/enhance` — create a separate PNG from a JPEG, PNG, or WebP
  workspace image using Pillow on CPU; source files are not changed.
- `/api/pictures/*` — optional background picture analysis, original snapshots,
  job status, and account-scoped logical picture groups; see [DEPLOYMENT.md](DEPLOYMENT.md#picture-organization).
- `/api/organized` and `/api/organized/status` — account-scoped automatic file
  groups and pending/failed work, including exact-content virtual duplicates.
- `/api/logical` and `/api/logical/folders` — stable, account-scoped logical
  folders and file references used by the My files UI.
- `/api/logical/folders/*` and `/api/logical/entries/*` — create, rename, move,
  archive, restore, and list recently removed logical items without touching
  source files.
- `POST /api/export/word` — export Markdown to Word.
- `/api/pdf/*` — PDF information, streaming, page operations, and conversion
  to Word, Excel, or PowerPoint.
- `/api/workspaces/sync/*` — save manifests and calculate a metadata diff only;
  this is not complete file synchronization.
- `/api/account/*` — basic registration, sign-in, session, and sign-out when
  account mode is enabled. Account workspaces are request-scoped.
- `/api/direct/*` — opt-in, account-scoped WebRTC transfer signaling; see
  `server/direct.py` for the data-channel implementation.

The server's `--dir` argument scopes server-side file operations. Browser
folder binding is initiated in the browser and is a separate capability.

## Setup and checks

Install the feature set you are working on:

```bash
python -m pip install -e ".[server]"   # Browser app and API
python -m pip install -e ".[desktop]"  # Qt desktop app
```

For the local account-enabled test server, the tracked
`deploy/filespan-206.env` contains the Ollama model and experimental direct
transfer settings. From the repository directory:

```bash
set -a
source deploy/filespan-206.env
set +a
python -m pymd_editor.server.serve --dir data --host 0.0.0.0 --port 8080 \
  --no-browser --accounts --trusted-proxies 127.0.0.1,10.0.0.206 --reload
```

Install `.[direct]` as well as `.[server]` for direct transfers. Replace the
proxy addresses and binding with settings appropriate to the deployment.
Stop any existing server on the port before starting this command.
The sourceable file is tracked: do not put credentials in it. Source it again
and restart the command after changing its environment settings.

`--reload` is for development only. It watches Python, JavaScript, CSS, and
HTML under `src/pymd_editor`, not workspace data or environment files.
Reloading restarts the server and can interrupt transfers and picture jobs.
It does not bypass the browser's service-worker cache; use a private tab or
update the browser cache when checking frontend changes.

Run focused checks after source changes:

```bash
python -m compileall src
node --check src/pymd_editor/server/static/app.js
python -m unittest discover -s tests -p test_server_accounts.py
python -m unittest discover -s tests -p test_web_print.py
python -m unittest discover -s tests -p test_direct_upload.py
```

The direct-upload suite exercises local WebRTC data-channel transfers without
public STUN by default. To additionally require a server-reflexive candidate,
set `FILESPAN_TEST_STUN_URL` to a reachable STUN service before running that
suite; the test verifies the candidate and completes a real data-channel file
upload. The test skips this network-dependent case when the variable is unset.

If browser static assets changed, rebuild the checked-in site output:

```bash
python build_web.py --out docs --base-url /PyMD/
```

For behavior changes, start the local server, check `/api/health`, and exercise the affected workflow in both the intended browser/backend mode and the desktop app when relevant. Conversion quality should be checked with representative documents, not only a successful HTTP response.

## Documentation policy

Keep the user entry point in `README.md` and `README_en.md`, deployment instructions in `DEPLOYMENT.md`, and implementation/validation notes here. Update these canonical documents instead of adding another overlapping overview or quick-start guide. Keep sample documents and tool-specific notes with their respective content.
