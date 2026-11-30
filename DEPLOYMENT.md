# Deployment

FileSpan has a Qt desktop app and a shared browser UI. The browser UI can use a
local API server, a separately deployed API server, or limited browser-side
features. A cloud or self-hosted deployment is infrastructure to operate; this
repository does not provide a hosted service. Existing `pymd` identifiers
remain in commands, configuration, local storage, and URLs for compatibility.

## Local API and browser UI

For private, single-machine use, install the server extra and bind to loopback:

```bash
python -m pip install -e ".[server]"
python -m pymd_editor serve --dir ./data --host 127.0.0.1 --port 8765
```

The server serves both the browser UI and API. Its configured `--dir` is the
root for server-side file operations. Use `--no-browser` to suppress automatic
browser launch.

## Browser-only and local folders

The static browser UI can render and edit Markdown without a Python backend.
When supported, **Open Folder** uses the browser's File System Access API to
read and write a folder selected on the user's own device. It requires a
supported browser and a secure context, typically HTTPS or localhost.

Browser-only mode does not provide backend PDF conversion or server file
operations. Opening a local folder is not workspace sync.

Build static assets with:

```bash
python build_web.py --out docs --base-url /PyMD/
```

## Cloud and customer-managed servers

The frontend includes backend selection for a custom server and an official
cloud URL. The `deploy/dataflowxx/` and `deploy/customer-subdomain/` templates
show Docker and reverse-proxy arrangements; they do not provision DNS, TLS,
tunnels, or a hosted control plane.

The local service template's `deploy/filespan-206.env` identifies the public
`https://dataflowxx.dpdns.org` endpoint as official cloud mode and permits the
exact same-origin and GitHub Pages frontend origins. The server must be
restarted after changing this environment file; `--reload` watches source
files, not imported environment values.

Auto detection now checks the current page origin first, then the configured
official cloud URL, then the standard localhost server URL. The selected
endpoint is reported in the Connection dialog. `/api/health` success alone is
not shown as workspace readiness: the UI requires a valid account session and
a successful file-list response. Reaching an account-enabled backend over
remote HTTP is intentionally not treated as usable because sign-in requires
HTTPS; use the reported public HTTPS URL instead.

For a customer server, keep the API bound to loopback behind a TLS reverse
proxy, VPN, or another access-controlled network. Do not expose the default
single-user API directly to an untrusted network: it has no authentication.
Configure permitted browser origins with
`PYMD_CORS_ALLOW_ORIGINS` when the frontend is hosted on another origin.

The server reports `PYMD_DEPLOYMENT_MODE` and `PYMD_PUBLIC_BASE_URL` in
`GET /api/health`. These settings describe the deployment; they do not enable
additional cloud or sync services by themselves.

## Basic account mode

Account mode is opt-in. For local testing, use a dedicated directory:

```bash
mkdir -p ./account-data
python -m pymd_editor serve --dir ./account-data --accounts --host 127.0.0.1 --port 8765
```

Users can register with an email and a password of at least 12 characters.
The short name displayed in the UI is the part before `@`; the full email is
the login identifier, and separate random IDs identify workspace directories.
Every authenticated API request is scoped to its account. Password hashes,
sessions, and per-account workspaces are stored under `--dir/.filespan/`.

This is a basic self-hosted account feature, not a complete public identity
service: **email addresses are not verified, password recovery is unavailable,
and public registration needs additional operational and security review.**
Keep registration and the API behind a trusted access-controlled network or
reverse proxy. Use HTTPS for non-local access and configure the proxy to forward
the correct HTTPS scheme. The server rejects account sign-in and registration
over non-local HTTP. Account attempts are rate-limited per client IP; configure
trusted proxy forwarding correctly so users do not all share one limit.

Uvicorn trusts forwarded headers from `127.0.0.1` by default. If a local
tunnel connects using another address, explicitly trust only that proxy's
source IP (not the browser's IP), for example:

```bash
python -m pymd_editor serve --dir ./account-data --accounts --host 127.0.0.1 --port 8765 --trusted-proxies 127.0.0.1,10.0.0.206
```

Replace the example addresses with your proxy's actual source addresses, and
ensure the origin is reachable only by trusted proxies and local processes.
The proxy must overwrite forwarded headers with verified values. Do not trust
all proxies (`*`) or allow untrusted clients to connect from a trusted address.
If the proxy connects via a non-loopback address, adjust the bind address and
firewall accordingly; this example alone does not configure the tunnel.

Single-user mode remains the default and has no authentication. Once account
storage exists, the server refuses to start against that directory without
account mode. Enabling accounts **does not move or assign existing files**:
they remain in the original directory and do not appear in new accounts. An
operator must separately migrate files to the intended account after verifying
ownership. Back up the account database and workspace data together.

For a frontend hosted on a different origin, explicitly list permitted origins
in `PYMD_CORS_ALLOW_ORIGINS`; wildcard origins are rejected in account mode.
Cross-site cookies may be blocked by browser privacy settings, so hosting the
frontend and API on the same origin is recommended.

## Image enhancement

When Pillow is installed, server-backed image previews offer an opt-in basic
enhancement and original/enhanced comparison. The server writes a new PNG in
the same account workspace and does not modify the source. It accepts still
JPEG, PNG, and WebP images up to 50 MiB and 20 million pixels. Processing uses
CPU-based auto-contrast and sharpening, not GPU inference or AI upscaling.
Browser-only folders and protected-original storage are not supported by this
workflow. Treat the derived file as a working copy, not a backup.

## Picture organization

Automatic organization is enabled when a local Ollama vision model is
configured. Install Ollama separately, start it on `127.0.0.1:11434`, and install a
vision model such as `ollama pull qwen2.5vl:7b` (approximately 6 GB). Configure
the FileSpan process before starting it:

```bash
export FILESPAN_PICTURE_MODEL=qwen2.5vl:7b
export FILESPAN_PICTURE_GPU_LAYERS=0
```

The default of `0` requests CPU-only inference. To request GPU offload, set
`FILESPAN_PICTURE_GPU_LAYERS=99` and verify actual placement with `ollama ps`;
GPU availability depends on the Ollama installation and model. Image
enhancement itself remains CPU-based. The model receives image data through
the local Ollama service; it may generate incorrect names or categories.

The background scanner discovers existing and new server workspace files. It
groups exact SHA-256 duplicates in the Organized view; it never deletes or moves
source files, and each original path remains available. It analyzes supported
still pictures, the primary frame of MPO photos, a video frame, and text extracted from Markdown, PDF, DOCX,
XLSX, and PPTX files. Other or textless files are grouped as Other files rather
than being falsely described. Hidden files and directories are skipped. The
scanner runs on the server and does not scan browser-bound local folders.
Video frame extraction requires the server's `imageio-ffmpeg` package. Unsupported,
oversized, animated, damaged, or model-failed files are reported as failed and
remain grouped by their original names under Other files;
the model's descriptions may be incorrect. The first video frame may not be
representative of the whole video. Catalog data is account-scoped and stores
paths and content hashes. Processing runs in the background and can take time.

The My files view is a logical workspace. Uploaded bytes keep their server path,
while stable view records store display names and parent folder relationships.
Use the folder or item menu to create a subfolder, rename, move, view
information, or remove an item from the view. Removing a folder moves its
subfolders and entries to the parent; it does not delete uploaded files.
Recently removed items can be restored from the workspace menu. AI rescans may
update suggestions, but they do not overwrite a user-renamed item or a
user-moved folder.

Organizing an image captures its selected bytes before queuing work, then
generates a descriptive display name, a subject folder, and an optional
enhanced copy (enabled automatically for supported still images). Generated names and folders are suggestions and can be edited in
the picture preview. The Pictures view contains logical references, not filesystem
links or moves. Original snapshots and catalog data are stored under
`--dir/.filespan/picture-index/`, scoped by account, outside account workspaces.
The snapshot is hash-checked when retrieved; neither it nor its enhanced copy
is an independent backup. Existing workspace files and uploads retain their
usual edit behavior. HTTP uploads reject replacement of existing media; direct
uploads reject replacement of any existing file. This does not prevent external
programs or explicit user file operations from modifying files. Image analysis
supports Pillow-readable still images up to 50 MiB and 20 million pixels. Jobs are limited to one
worker and 16 queued/running jobs. MPO processing uses only the primary frame
for analysis and enhancement; the original retains all frames. Previously
failed MPO jobs are reconsidered once. Interrupted jobs are marked failed rather
than automatically resumed immediately. The scanner retries transient model
errors and interrupted picture jobs up to three times, with delays of at least
30, 60 and 120 seconds. Unsupported or damaged pictures are not retried.
Older failures without a recorded cause are retried to determine whether they
can be processed. Retry state survives server restarts; exhausted failures
remain visible. Indexed picture downloads currently use HTTPS,
not the experimental direct-transfer path.

The picture job list hides an older failed attempt when the same source and
content have a later successful job. Non-picture analysis failures are also
retried on the same schedule, so a temporary model outage does not leave an
unchanged document failed permanently. Document classification sends at most
3,000 characters to the model to avoid exhausting the configured 4,096-token
context with long files. When the analyzer changes, existing exhausted
non-picture failures receive a fresh retry cycle automatically.

## Experimental direct transfers

Direct uploads and downloads use an authenticated HTTPS request to the FileSpan server for
WebRTC signaling. File contents then travel over a direct WebRTC data channel,
not through that HTTP connection. The signaling proxy must be trusted: it can
modify connection information. This is not yet a replacement for a secure
device-pairing service or a public deployment security review.

Install the optional dependency and enable the feature with accounts:

```bash
python -m pip install -e ".[server,direct]"
FILESPAN_WEBRTC=1 FILESPAN_WEBRTC_STUN_URL=stun:stun.example.com:3478 \
  python -m pymd_editor serve --dir ./account-data --accounts --host 127.0.0.1 --port 8765
```

Replace the example STUN hostname with a reachable STUN service. Omit
`FILESPAN_WEBRTC_STUN_URL` for LAN-only testing without STUN. QuickRL can run
its experimental UDP STUN binding service; configure its UDP listener and
firewall separately. Browsers and the server also need usable UDP paths.

The local test settings in `deploy/filespan-206.env` enable direct transfers
and use Google's public `stun:stun.l.google.com:19302` along with the local
Ollama model. To use them in a shell, source `deploy/filespan-206.env` with
`set -a` enabled before starting FileSpan; see [DEVELOPMENT.md](DEVELOPMENT.md).
The
`deploy/filespan-206.service` template reads the same file with
`EnvironmentFile`. This tracked file must not contain credentials. A public
STUN service sees the contacting endpoint's public IP address; it does not
provide signaling, a relay, or guaranteed connectivity.

For a lightweight QuickRL STUN-only process (with no legacy relay, database,
or HTTP server), run its built binary with:

```bash
QUICKRL_STUN_BIND=0.0.0.0:3478 ./QuickRL --stun-only
```

Allow inbound UDP 3478 from intended clients in both the cloud network and
host firewall. Client source ports vary. Restrict access when testing; public
deployment still requires security and resource review. The legacy QuickRL
relay retains expired sessions in memory and is not suitable for untrusted
public exposure without further hardening.

Sign in and select **Settings > Direct upload (experimental)**. Each file must
be at most 64 MiB and use a supported workspace extension: `.md`, `.pdf`,
`.docx`, `.xlsx`, `.pptx`; photos `.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`,
`.heic`, `.heif`, `.avif`, `.bmp`, `.tif`, `.tiff`, `.dng`; and videos `.mp4`,
`.mov`, `.m4v`, `.webm`, `.3gp`, `.3g2`, `.avi`, `.mkv`, `.mpeg`, `.mpg`.
The regular HTTP upload supports the same formats. Images and videos can be
previewed when the browser supports their format and codec; otherwise download
the file to view it. Uploads replace a same-named file only after the direct transfer
completes. Up to eight direct connections are accepted at
once, with a three-minute connection limit. If direct connectivity fails, the
upload fails visibly; it never silently falls back to HTTP or TURN.

The browser must already be able to reach the authenticated FileSpan API for
signaling, for example through a trusted HTTPS tunnel. STUN alone does not
provide signaling to an otherwise unreachable private server. A separate
QuickRL rendezvous service and secure device pairing are not implemented.
LAN testing does not establish internet NAT-traversal success.

When direct transfers are enabled, the server file download action, PDF and
media download buttons, and protected-original downloads use a direct data
channel. Downloaded bytes are checked against the sender's SHA-256 before the
browser saves the file. The 64 MiB limit also applies to direct downloads;
the browser holds the download in memory. Direct failures are reported without
falling back to HTTP. If direct transfers are disabled, ordinary downloads use
HTTP. File previews, editing, conversions, and other API operations can still
transfer content over HTTPS; this is not a full P2P-only workspace.

STUN discovers network candidates, not a file relay, and does not guarantee
direct connectivity. The test service `stun:stun.l.google.com:19302` may be
used for experiments subject to its availability and policies. In the 2026-11-28
lab check, `155.248.218.120:3478` had no STUN listener; verify the actual
deployment and firewall before configuring it. The QuickRT relay on UDP 9090
is not a WebRTC TURN relay. The LAN lab service `stun:10.0.0.206:3479` passed
the server-reflexive candidate and direct-upload test from `10.0.0.147`; it is
only reachable where that private address can be routed.

### Protected direct upload (test version)

For an account-enabled local server, opt in to a separate protected-original
directory outside `--dir`. For example, on the intended Linux host:

```bash
mkdir -p /datapai/PyMD/data /datapai/PyMD/dataraw
FILESPAN_WEBRTC=1 FILESPAN_WEBRTC_STUN_URL=stun:YOUR_STUN_HOST:3478 \
  python -m pymd_editor serve --dir /datapai/PyMD/data \
  --raw-dir /datapai/PyMD/dataraw --accounts --host 127.0.0.1 --no-browser
```

Replace the STUN host and configure the trusted HTTPS proxy as described above.
If the proxy is not on loopback, also configure `--trusted-proxies`. The
server and iPhone need working UDP connectivity; STUN does not guarantee a
direct path through every NAT, and there is no TURN or HTTP fallback. Sign in
over HTTPS, select **Protected direct upload**, and choose photos. The original
and a separate working copy are saved on the server only after the client hash
and both copies are verified. **Originals** lists and downloads protected
originals; the ordinary file tree shows working copies. Same-name protected
uploads never overwrite existing working files.

The original is outside the ordinary workspace and is not changed by its file
operations. The existing HTTP upload and **Direct upload (experimental)** are
separate, unprotected operations and retain their existing replacement behavior.
Working copies still use the existing file tree, not the future logical view;
renaming or deleting one does not remove its protected original. Both copies
may be on the same disk: they are **not an independent backup**. A transfer
confirmation cannot protect against disk loss, machine loss, or other shared
failures. The iPhone may export or convert a selected photo; the protected
original is the exact file received from the browser, not necessarily every
asset in the Photos library.

This is not automatic synchronization. Each file is limited to 64 MiB, and
partial batches can contain completed files even if a later file fails. A
crash during publication may leave incomplete internal files requiring operator
inspection; it must not be interpreted as a completed transfer. Protected
storage is experimental and needs filesystem support for hard links and
directory synchronization. Do not mount `dataraw` inside `--dir` or expose it
through a web server. Back up the raw directory, account data and working
directory together; independent backups are a separate operational task.

## Workspace sync status

The backend currently stores workspace manifests and calculates a metadata
diff (`GET/POST /api/workspaces/sync/manifest` and
`POST /api/workspaces/sync/diff`). It does not implement automatic workspace
file transfer, conflict resolution, or version history. Do not treat manifest
and diff support as a complete sync feature.

Secure device pairing, sharing permissions, offline pinning, and
QuickRL signaling are not implemented. LAN access is not a
substitute for authentication; run the API only in a trusted, access-controlled
environment.
