# FileSpan

**FileSpan — files across all devices, on your terms.**

FileSpan is a private file workspace across devices, with files stored on your own devices or server rather than necessarily in a public cloud.

**Today:** browse server files, edit Markdown, preview PDFs, images and videos, and use PDF page
tools. Automatic sync, secure pairing, cross-device sharing, and
on-demand offline files are future goals, not implemented features. The
default single-user API has no authentication and must not be exposed to
untrusted networks.

## Run the browser app locally

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows:     .venv\Scripts\activate
python -m pip install -e ".[server]"
python -m pymd_editor serve --dir ./data --host 127.0.0.1 --port 8765 --no-browser
```

Open <http://127.0.0.1:8765>. The server can read and write within the
directory passed to `--dir`.
The `pymd_editor` module and `pymd` command retain their old names for
compatibility with existing installations and data.

## Features

- Markdown editing with live preview, WYSIWYG mode, themes, and image insertion.
- Stable logical folders for server-backed files: rename, move, and remove
  views without changing uploaded file paths. Browser folder access remains a
  separate capability when supported.
- Upload, list, preview, and download photos and videos. Preview depends on
  the browser's format and codec support; unsupported files can be downloaded.
- Optional protected WebRTC direct upload stores an original and a working
  copy. Two copies on one disk are not an independent backup; see
  [DEPLOYMENT.md](DEPLOYMENT.md#protected-direct-upload-test-version).
- Word export (plus PDF export in the Qt desktop app) and backend PDF viewing,
  page operations, and conversions.
- Optional Qt desktop app:

  ```bash
  python -m pip install -e ".[desktop]"
  python -m pymd_editor
  ```

The browser app opens in Visual editor by default. Choose **View → Text
Editor** to edit Markdown directly; visual edits may normalize Markdown
formatting. The visual editor needs its browser libraries to load; otherwise
the app falls back to Text Editor. Limited mobile clients show the file list
first; tap a file to preview it and **My files** to return. They remain
preview-only for Markdown editing. Use the actions beside a server file to
rename or delete it.

On desktop, drag the divider beside **My files** to resize the file list, or
focus it and use the arrow keys. The width resets when the page is reloaded.

Use `--accounts` to enable basic accounts and separate server workspaces.
Email verification and password recovery are not implemented; see
[DEPLOYMENT.md](DEPLOYMENT.md) before enabling registration. For PDF output,
choose **Save as PDF** in the browser's print dialog.

Browser-only mode does not provide backend PDF conversion or server file
operations. Browsing, uploading, and downloading are not automatic sync; sync
is not a backup. See [DEPLOYMENT.md](DEPLOYMENT.md) for deployment boundaries and
security requirements, and [DEVELOPMENT.md](DEVELOPMENT.md) for the code map and
validation commands.

## License

MIT. See [LICENSE](LICENSE).
