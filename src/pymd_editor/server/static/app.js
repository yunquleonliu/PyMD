/**
 * PyMD Editor — Web Frontend
 * Vanilla JS, no build step required.
 *
 * Backend modes (auto-detected at startup):
 *   'api'    — Phase 1/2: calls /api/* on a local or Docker Python server
 *   'local'  — Phase 3:   uses browser File System Access API (no server)
 *   'none'   — no backend available; read-only preview still works
 */

'use strict';

const APP_BASE_URL = new URL('./', window.location.href);
const DEFAULT_LOCAL_API = 'http://127.0.0.1:8765';
const DEFAULT_OFFICIAL_CLOUD = 'https://dataflowxx.dpdns.org';
const BACKEND_PREF_KEY = 'pymd-backend-preference-v1';
const IMAGE_EXTS = new Set(['jpg', 'jpeg', 'png', 'gif', 'webp', 'heic', 'heif', 'avif', 'bmp', 'tif', 'tiff', 'dng']);
const VIDEO_EXTS = new Set(['mp4', 'mov', 'm4v', 'webm', '3gp', '3g2', 'avi', 'mkv', 'mpeg', 'mpg']);
const RUNTIME_CONFIG = Object.freeze({
  officialCloudUrl: (window.PYMD_CONFIG?.officialCloudUrl || DEFAULT_OFFICIAL_CLOUD).replace(/\/+$/, ''),
  demoLabel: window.PYMD_CONFIG?.demoLabel || 'Demo / Lite',
  cloudLabel: window.PYMD_CONFIG?.cloudLabel || 'Official Cloud',
  defaultMode: window.PYMD_CONFIG?.defaultMode || 'auto',
});

const backendPreference = loadBackendPreference();
let apiBaseUrl = '';
let backendInfo = null;
let workspaceReady = false;
let backendAttempts = [];

function assetUrl(path) {
  return new URL(path, APP_BASE_URL).toString();
}

function loadBackendPreference() {
  const fallback = { mode: RUNTIME_CONFIG.defaultMode, customUrl: '' };
  try {
    const raw = localStorage.getItem(BACKEND_PREF_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw);
    return {
      mode: parsed.mode || fallback.mode,
      customUrl: (parsed.customUrl || '').trim(),
    };
  } catch {
    return fallback;
  }
}

function saveBackendPreference() {
  localStorage.setItem(BACKEND_PREF_KEY, JSON.stringify(backendPreference));
}

function getPreferredApiCandidates() {
  const mode = backendPreference.mode || 'auto';
  const customUrl = (backendPreference.customUrl || '').trim().replace(/\/+$/, '');
  const sameOrigin = window.location.origin;
  const localUrl = DEFAULT_LOCAL_API;
  const cloudUrl = RUNTIME_CONFIG.officialCloudUrl;

  if (mode === 'local') return [localUrl];
  if (mode === 'cloud') return [cloudUrl];
  if (mode === 'custom' && customUrl) return [customUrl];
  if (mode === 'demo') return [];

  const urls = [];
  urls.push(sameOrigin);
  if (cloudUrl && !urls.includes(cloudUrl)) urls.push(cloudUrl);
  if (sameOrigin !== localUrl) urls.push(localUrl);
  return urls;
}

function accountTransportIssue(baseUrl, info) {
  if (!info?.features?.user_accounts) return '';
  const url = new URL(baseUrl);
  if (url.protocol === 'https:' || ['localhost', '127.0.0.1', '[::1]', '::1'].includes(url.hostname)) return '';
  if (url.protocol === 'http:' && info.public_base_url?.startsWith('https://')) {
    return `This account server requires HTTPS. Open ${info.public_base_url} instead.`;
  }
  if (url.protocol === 'http:') return 'This account server requires HTTPS or a trusted HTTPS proxy.';
  return '';
}

function buildApiUrl(path, baseOverride = apiBaseUrl) {
  const normalized = path.startsWith('/') ? path : `/${path}`;
  return new URL(normalized, (baseOverride || window.location.origin).replace(/\/+$/, '') + '/').toString();
}

async function fetchApi(path, options = {}, baseOverride = apiBaseUrl) {
  const generation = documentGeneration;
  const headers = new Headers(options.headers || {});
  if (!['GET', 'HEAD', 'OPTIONS'].includes((options.method || 'GET').toUpperCase())) {
    headers.set('X-FileSpan-Request', '1');
  }
  const credentials = backendInfo?.features?.user_accounts ? 'include' : 'same-origin';
  const response = await fetch(buildApiUrl(path, baseOverride), { ...options, headers, credentials });
  if (generation === documentGeneration && response.status === 401 && backendInfo?.features?.user_accounts && !path.startsWith('/api/account/')) {
    accountNeedsLogin = true;
    updateAccountButton();
    showAccountDialog('Your session expired. Sign in to continue.');
  }
  return response;
}

function updateBackendUi() {
  const badge = document.getElementById('backend-choice');
  if (!badge) return;
  document.getElementById('btn-direct-upload').classList.toggle(
    'hidden', !(workspaceReady && backendMode === 'api' && backendInfo?.features?.direct_upload)
  );
  document.getElementById('btn-protected-upload').classList.toggle(
    'hidden', !(workspaceReady && backendMode === 'api' && !usingLocalFiles() && backendInfo?.features?.protected_direct_upload)
  );
  document.getElementById('btn-protected-files').classList.toggle(
    'hidden', !(workspaceReady && backendMode === 'api' && !usingLocalFiles() && backendInfo?.features?.protected_direct_upload)
  );

  const mode = backendPreference.mode || 'auto';
  const labels = {
    auto: 'Auto',
    demo: RUNTIME_CONFIG.demoLabel,
    local: 'Localhost',
    cloud: RUNTIME_CONFIG.cloudLabel,
    custom: 'Custom Server',
  };
  badge.textContent = labels[mode] || 'Auto';
}

function getBackendDescription() {
  if (backendMode === 'api' && backendInfo) {
    return `${backendInfo.deployment_mode || 'API'} @ ${new URL(apiBaseUrl).host}`;
  }
  if (backendMode === 'local') return 'Browser File System';
  return RUNTIME_CONFIG.demoLabel;
}

// ── Inline preview CSS used in standalone (no-server) mode ───────────────────
const PREVIEW_LIGHT_CSS = `
  body{font-family:system-ui,sans-serif;max-width:820px;margin:0 auto;
       padding:24px;line-height:1.7;color:#1a1a1a;background:#fff}
  h1,h2,h3,h4,h5,h6{line-height:1.3;margin-top:1.4em;margin-bottom:.4em}
  code{background:#f5f5f5;padding:2px 5px;border-radius:3px;font-size:.9em}
  pre{background:#f5f5f5;padding:16px;overflow-x:auto;border-radius:6px}
  pre code{background:none;padding:0}
  blockquote{border-left:4px solid #ddd;margin:0;padding-left:16px;color:#666}
  table{border-collapse:collapse;width:100%}
  th,td{border:1px solid #ddd;padding:8px 12px}
  th{background:#f5f5f5}
  img{max-width:100%}
  hr{border:none;border-top:1px solid #ddd;margin:1.5em 0}
`;
const PREVIEW_DARK_CSS = PREVIEW_LIGHT_CSS
  .replace(/background:#fff/g,  'background:#1e1e1e')
  .replace(/color:#1a1a1a/g,    'color:#d4d4d4')
  .replace(/background:#f5f5f5/g,'background:#2d2d30')
  .replace(/color:#666/g,       'color:#9d9d9d')
  .replace(/border:1px solid #ddd/g, 'border:1px solid #444')
  .replace(/background:#f5f5f5\}/g, 'background:#2d2d30}');

function buildStandaloneHtml(bodyHtml, dark) {
  return `<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>${dark ? PREVIEW_DARK_CSS : PREVIEW_LIGHT_CSS}</style>
<script>
window.MathJax={tex:{inlineMath:[['$','$'],['\\\\(','\\\\)']],
  displayMath:[['$$','$$'],['\\\\[','\\\\]']]}};
<\/script>
<script src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-mml-chtml.js" async><\/script>
</head>
<body>${bodyHtml}</body>
</html>`;
}

// ── Backend: API (Phase 1 / Phase 2) ─────────────────────────────────────────

class ApiBackend {
  constructor(baseUrl, info = null) {
    this.baseUrl = baseUrl.replace(/\/+$/, '');
    this.info = info;
  }

  async render(markdown, dark, basePath) {
    const resp = await fetchApi('/api/render', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ markdown, dark, base_path: basePath || undefined }),
    }, this.baseUrl);
    if (!resp.ok) throw new Error(`Render HTTP ${resp.status}`);
    const { html } = await resp.json();
    return html;
  }

  async listFiles(dir = '') {
    const types = 'md,pdf,docx,xlsx,pptx';
    const resp = await fetchApi(
      `/api/files?dir=${encodeURIComponent(dir)}&types=${encodeURIComponent(types)}`,
      {},
      this.baseUrl,
    );
    if (!resp.ok) throw new Error(`List files HTTP ${resp.status}`);
    return resp.json();     // { files, dir }
  }

  async readFile(path) {
    const resp = await fetchApi('/api/file?path=' + encodeURIComponent(path), {}, this.baseUrl);
    if (!resp.ok) throw new Error(`Read file HTTP ${resp.status}`);
    return resp.json();     // { content, path, name }
  }

  async writeFile(path, content) {
    const resp = await fetchApi('/api/file', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, content }),
    }, this.baseUrl);
    if (!resp.ok) throw new Error(`Write file HTTP ${resp.status}`);
    return resp.json();     // { ok, path }
  }

  async exportWord(markdown, filename) {
    const generation = documentGeneration;
    const resp = await fetchApi('/api/export/word', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ markdown, filename }),
    }, this.baseUrl);
    if (!resp.ok) throw new Error(`Export HTTP ${resp.status}`);
    const blob = await resp.blob();
    if (generation !== documentGeneration) return;
    _triggerDownload(blob, filename);
  }
}

// ── Phase 4: Pyodide renderer ─────────────────────────────────────────────────

class PyodideRenderer {
  constructor() {
    this._worker      = null;
    this._pending     = new Map();   // id → { resolve, reject }
    this._seq         = 0;
    this._ready       = false;
    this._initPromise = null;
    this._fatal       = false;
  }

  /** Idempotent — safe to call multiple times. */
  init() {
    if (this._initPromise) return this._initPromise;

    this._initPromise = new Promise((resolve, reject) => {
      try {
        this._worker = new Worker(assetUrl('pyodide_worker.js'));
      } catch (e) {
        this._fatal = true;
        reject(e);
        return;
      }

      this._worker.onmessage = ({ data }) => {
        const { id, type, html, error, message } = data;

        if (type === 'status') { showStatus(message); return; }

        if (type === 'ready') {
          this._ready = true;
          showStatus('Python (WASM) ready ✓');
          resolve();
          return;
        }

        if (type === 'fatal') {
          this._fatal = true;
          reject(new Error(error));
          return;
        }

        const cb = this._pending.get(id);
        if (!cb) return;
        this._pending.delete(id);
        type === 'error' ? cb.reject(new Error(error)) : cb.resolve(html);
      };

      this._worker.onerror = e => {
        this._fatal = true;
        reject(new Error(e.message || 'Worker error'));
      };
    });

    return this._initPromise;
  }

  get isReady() { return this._ready; }
  get hasFailed() { return this._fatal; }

  /** Send markdown → receive rendered HTML body. Rejects if not ready. */
  render(markdown) {
    return new Promise((resolve, reject) => {
      const id = ++this._seq;
      this._pending.set(id, { resolve, reject });
      this._worker.postMessage({ id, type: 'render', markdown });
    });
  }
}

// ── Backend: File System Access API (Phase 3 / PWA) ──────────────────────────

class LocalFsBackend {
  constructor() {
    this.dirHandle = null;          // FileSystemDirectoryHandle
    this._pyodide  = new PyodideRenderer();
    this._objectUrls = new Map();

    // Eagerly start loading Pyodide in the background; failures are silent
    // (render() gracefully falls back to marked.js)
    this._pyodide.init().catch(() => {});
  }

  async openFolder() {
    this.dirHandle = await window.showDirectoryPicker({ mode: 'readwrite' });
  }

  async render(markdown, dark /*, basePath — ignored in standalone */) {
    // Tier 1 — Pyodide + markdown2 (same quality as the Python server)
    if (this._pyodide.isReady) {
      try {
        const bodyHtml = await this._pyodide.render(markdown);
        return buildStandaloneHtml(bodyHtml, dark);
      } catch { /* fall through */ }
    }

    // Tier 2 — marked.js (fast, loaded from CDN in index.html)
    if (typeof marked !== 'undefined') {
      return buildStandaloneHtml(marked.parse(markdown || ''), dark);
    }

    // Tier 3 — placeholder while both are loading
    return buildStandaloneHtml(
      '<p style="color:#888"><em>Renderer loading…</em></p>', dark
    );
  }

  async listFiles(dir = '') {
    if (!this.dirHandle) return { files: [], dir: '' };
    const handle = dir ? await this._resolveDirPath(dir) : this.dirHandle;
    const files = [];
    for await (const [name, entry] of handle.entries()) {
      if (entry.kind === 'directory' && !name.startsWith('.')) {
        files.push({ name, path: dir ? `${dir}/${name}` : name, type: 'dir' });
      } else if (entry.kind === 'file') {
        const lower = name.toLowerCase();
        const ext = lower.includes('.') ? lower.split('.').pop() : '';
        if (ext !== 'md' && ext !== 'pdf' && !IMAGE_EXTS.has(ext) && !VIDEO_EXTS.has(ext)) continue;
        const file = await entry.getFile();
        files.push({
          name,
          path: dir ? `${dir}/${name}` : name,
          type: 'file',
          ext,
          size: file.size,
          modified: file.lastModified / 1000,
        });
      }
    }
    files.sort((a, b) => {
      if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
    return { files, dir };
  }

  async readFile(path) {
    const fh = await this._resolveFileHandle(path);
    const file = await fh.getFile();
    const content = await file.text();
    return { content, path, name: file.name };
  }

  async writeFile(path, content) {
    const parts = path.split('/');
    let handle = this.dirHandle;
    for (const part of parts.slice(0, -1)) {
      handle = await handle.getDirectoryHandle(part, { create: true });
    }
    const fh = await handle.getFileHandle(parts.at(-1), { create: true });
    const writable = await fh.createWritable();
    await writable.write(content);
    await writable.close();
    return { ok: true, path };
  }

  async exportWord(markdown, filename) {
    // No Python server available — download raw Markdown instead
    const mdName = filename.replace(/\.docx$/i, '.md');
    _triggerDownload(new Blob([markdown], { type: 'text/markdown' }), mdName);
    showStatus('Saved as Markdown (Word export needs local server)', false);
  }

  async _resolveDirPath(relPath) {
    let handle = this.dirHandle;
    for (const part of relPath.split('/')) {
      handle = await handle.getDirectoryHandle(part);
    }
    return handle;
  }

  async _resolveFileHandle(path) {
    const parts = path.split('/');
    let handle = this.dirHandle;
    for (const part of parts.slice(0, -1)) {
      handle = await handle.getDirectoryHandle(part);
    }
    return handle.getFileHandle(parts.at(-1));
  }

  async getFile(path) {
    const fh = await this._resolveFileHandle(path);
    return fh.getFile();
  }

  async getObjectUrl(path) {
    const file = await this.getFile(path);
    const oldUrl = this._objectUrls.get(path);
    if (oldUrl) URL.revokeObjectURL(oldUrl);
    const url = URL.createObjectURL(file);
    this._objectUrls.set(path, url);
    return url;
  }
}

// ── Backend detection ─────────────────────────────────────────────────────────

let backend = null;
let backendMode = 'none';
let localFsBridge = null;
let localFolderUnavailableReason = '';
let currentAccount = null;
let accountNeedsLogin = false;

function setupLocalFolderButton() {
  const btn = document.getElementById('btn-open-folder');
  if (!btn) return false;

  const supported = typeof window.showDirectoryPicker === 'function';
  btn.classList.remove('hidden');
  btn.classList.toggle('disabled', !supported);
  btn.setAttribute('aria-disabled', supported ? 'false' : 'true');

  if (supported) {
    localFolderUnavailableReason = '';
    btn.title = 'Open a local folder';
    if (!localFsBridge) localFsBridge = new LocalFsBackend();
    return true;
  }

  localFolderUnavailableReason = window.isSecureContext
    ? 'Open Folder is not supported by this browser'
    : 'Open Folder requires HTTPS or localhost in modern browsers';
  btn.title = localFolderUnavailableReason;
  return false;
}

async function detectBackend() {
  const canOpenLocalFolder = setupLocalFolderButton();
  workspaceReady = false;
  backendAttempts = [];

  if (canOpenLocalFolder && !localFsBridge) {
    localFsBridge = new LocalFsBackend();
  }

  let insecureBackend = null;
  for (const baseUrl of getPreferredApiCandidates()) {
    const attempt = { url: baseUrl, state: 'Connecting' };
    backendAttempts.push(attempt);
    try {
      const ctrl = new AbortController();
      const tid  = setTimeout(() => ctrl.abort(), 1800);
      let resp;
      try {
        resp = await fetchApi('/api/health', { signal: ctrl.signal }, baseUrl);
      } finally {
        clearTimeout(tid);
      }
      if (resp.ok) {
        const info = await resp.json();
        const transportIssue = accountTransportIssue(baseUrl, info);
        if (transportIssue) {
          attempt.state = `Backend reachable; ${transportIssue}`;
          insecureBackend = { baseUrl, info, transportIssue };
          continue;
        }
        backendInfo = info;
        apiBaseUrl = baseUrl.replace(/\/+$/, '');
        backend = new ApiBackend(apiBaseUrl, backendInfo);
        backendMode = 'api';
        attempt.state = 'Backend reachable';
        const badge = backendInfo.deployment_mode === 'cloud'
          ? '☁ Cloud backend'
          : backendInfo.deployment_mode === 'self_hosted'
            ? '🏢 Private backend'
            : '🖥 Local server';
        _updateModeBadge(badge);
        return;
      }
      attempt.state = `HTTP ${resp.status}`;
    } catch (error) {
      attempt.state = error?.name === 'AbortError' ? 'Timed out' : 'Unreachable or blocked';
    }
  }

  if (insecureBackend) {
    backendInfo = insecureBackend.info;
    apiBaseUrl = insecureBackend.baseUrl.replace(/\/+$/, '');
    backend = new ApiBackend(apiBaseUrl, backendInfo);
    backendMode = 'api';
    _updateModeBadge(backendInfo.deployment_mode === 'cloud' ? '☁ Cloud backend' : '🏢 HTTPS required');
    showStatus(insecureBackend.transportIssue, true);
    return;
  }

  // 2. File System Access API (Phase 3 PWA / standalone)
  if (canOpenLocalFolder) {
    backend     = localFsBridge || new LocalFsBackend();
    backendMode = 'local';
    apiBaseUrl = '';
    backendInfo = null;
    _updateModeBadge('📁 File System');
    showStatus('Standalone mode — click 📂 Open Folder to browse files');
    return;
  }

  // 3. No backend — preview-only
  backendMode = 'none';
  apiBaseUrl = '';
  backendInfo = null;
  _updateModeBadge('⚠ Preview only');
  showStatus(window.isSecureContext
    ? 'Run  pymd serve  to enable file operations'
    : 'Open Folder requires HTTPS or localhost; run locally or serve over HTTPS',
    true);
}

function _updateModeBadge(label) {
  const el = document.getElementById('mode-badge');
  if (el) el.textContent = label;
}

function updateAccountButton() {
  const btn = document.getElementById('btn-account');
  const enabled = backendMode === 'api' && !!backendInfo?.features?.user_accounts;
  btn.classList.toggle('hidden', !enabled);
  btn.textContent = currentAccount && !accountNeedsLogin ? currentAccount.display_name : 'Sign in';
  btn.title = currentAccount && !accountNeedsLogin ? currentAccount.email : 'Sign in or create an account';
}

function showAccountDialog(message = '') {
  const signedIn = !!currentAccount && !accountNeedsLogin;
  document.getElementById('account-current').textContent = signedIn ? `Signed in as ${currentAccount.email}` : message;
  document.getElementById('account-error').textContent = '';
  document.getElementById('account-form').classList.toggle('hidden', signedIn);
  document.getElementById('account-logout').classList.toggle('hidden', !signedIn);
  document.getElementById('account-modal').classList.add('open');
  if (!signedIn) document.getElementById('account-email').focus();
}

function closeAccountDialog() {
  document.getElementById('account-password').value = '';
  document.getElementById('account-modal').classList.remove('open');
}

async function refreshAccount() {
  updateAccountButton();
  if (backendMode !== 'api' || !backendInfo?.features?.user_accounts) {
    currentAccount = null;
    accountNeedsLogin = false;
    closeAccountDialog();
    return true;
  }
  const transportIssue = accountTransportIssue(apiBaseUrl, backendInfo);
  if (transportIssue) {
    accountNeedsLogin = true;
    workspaceReady = false;
    updateAccountButton();
    updateFileActions();
    updateSelectedConnectionState(transportIssue);
    showAccountDialog(transportIssue);
    showStatus(transportIssue, true);
    return false;
  }
  try {
    const response = await fetchApi('/api/account/me');
    if (response.status === 401) {
      accountNeedsLogin = true;
      workspaceReady = false;
      updateAccountButton();
      updateFileActions();
      updateSelectedConnectionState('Sign in required');
      showAccountDialog('Sign in to access your server files.');
      showStatus(`Sign in required — ${getBackendDescription()}`, true);
      return false;
    }
    if (!response.ok) throw new Error(`Account check HTTP ${response.status}`);
    currentAccount = await response.json();
    accountNeedsLogin = false;
    updateSelectedConnectionState('Session valid');
    updateAccountButton();
    closeAccountDialog();
    return true;
  } catch (error) {
    console.error('[filespan] account check failed:', error);
    accountNeedsLogin = true;
    workspaceReady = false;
    updateAccountButton();
    updateFileActions();
    updateSelectedConnectionState('Account check blocked or unavailable');
    showAccountDialog('Could not check your account. Verify the connection and try again.');
    showStatus(`Account check failed — ${describeConnectionError(error)}`, true);
    return false;
  }
}

function describeConnectionError(error) {
  if (error?.name === 'AbortError') return 'connection timed out';
  if (error instanceof TypeError) return 'network, HTTPS, or CORS blocked the request';
  return error?.message || 'unknown connection error';
}

function connectionSummary() {
  const attempts = backendAttempts.map(item => `${item.url}: ${item.state}`).join('\n');
  const current = apiBaseUrl ? `Selected: ${apiBaseUrl}\nWorkspace: ${workspaceReady ? 'ready' : 'not ready'}` : 'No backend selected';
  return attempts ? `${current}\n\nChecks:\n${attempts}` : current;
}

function updateSelectedConnectionState(state) {
  const attempt = backendAttempts.find(item => item.url.replace(/\/+$/, '') === apiBaseUrl);
  if (attempt) attempt.state = state;
}

function clearServerDocument() {
  documentGeneration++;
  workspaceReady = false;
  updateFileActions();
  if (usingLocalFiles()) return;
  clearTimeout(state.renderTimer);
  if (state.viewMode === 'pdf' || state.viewMode === 'media') setViewMode(state.mobileServerMode ? 'preview' : _savedViewModeBeforePdf);
  document.body.classList.remove('mobile-preview-open');
  state.currentPath = null;
  state.content = '';
  elEditor.value = '';
  document.getElementById('wysiwyg-editor').innerHTML = '';
  elFilename.textContent = 'untitled.md';
  elPreview.srcdoc = '';
  previewScrollY = 0;
  setDirty(false);
  updateWordCount();
  elFileTree.innerHTML = '';
  ctxTargetPath = null;
  ctxTargetItem = null;
  document.getElementById('ctx-menu').classList.add('hidden');
  pdfActivePath = null;
  mergePaths.length = 0;
  document.getElementById('pdf-merge-list').replaceChildren();
  document.getElementById('pdf-info-bar').textContent = 'No PDF selected';
  const insertSource = document.getElementById('pdf-insert-src');
  insertSource.textContent = '—';
  delete insertSource.dataset.path;
  syncPdfPathDisplays(null);
  showStatus('Ready — FileSpan');
}

async function submitAccount(action) {
  const form = document.getElementById('account-form');
  if (!form.reportValidity()) return;
  const email = document.getElementById('account-email').value.trim().toLowerCase();
  if (currentAccount && currentAccount.email !== email && state.dirty && !usingLocalFiles() && !confirmDiscard()) return;
  const errorEl = document.getElementById('account-error');
  errorEl.textContent = '';
  const transportIssue = accountTransportIssue(apiBaseUrl, backendInfo);
  if (transportIssue) {
    errorEl.textContent = transportIssue;
    showStatus(transportIssue, true);
    return;
  }
  const buttons = form.querySelectorAll('button');
  buttons.forEach(button => { button.disabled = true; });
  try {
    const response = await fetchApi(`/api/account/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password: document.getElementById('account-password').value }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Account request failed');
    if (currentAccount && currentAccount.email !== result.email) clearServerDocument();
    currentAccount = result;
    accountNeedsLogin = false;
    updateAccountButton();
    closeAccountDialog();
    const ready = usingLocalFiles() || await loadFileTree('');
    if (ready) showStatus(`Workspace ready — ${result.display_name} @ ${getBackendDescription()}`);
  } catch (error) {
    errorEl.textContent = error.message || 'Account request failed';
    console.error('[filespan] account request failed:', error);
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}

async function logoutAccount() {
  if (state.dirty && !usingLocalFiles() && !confirmDiscard()) return;
  try {
    const response = await fetchApi('/api/account/logout', { method: 'POST' });
    if (!response.ok) throw new Error(`Sign out HTTP ${response.status}`);
    clearServerDocument();
    currentAccount = null;
    accountNeedsLogin = true;
    workspaceReady = false;
    updateAccountButton();
    showAccountDialog('Signed out.');
  } catch (error) {
    document.getElementById('account-current').textContent = 'Could not sign out. Check your connection.';
    console.error('[filespan] sign out failed:', error);
  }
}

// ── State ─────────────────────────────────────────────────────────────────────

const state = {
  currentPath: null,
  content:     '',
  dirty:       false,
  dark:        false,
  treeDir:     '',
  fileSource:  'backend',  // backend | localfs
  mediaFilter: 'all',      // all | image | video
  renderTimer: null,
  statusTimer: null,
  viewMode:    'split',    // split | source | preview | wysiwyg | pdf | media
  mobileServerMode: false,
};
let documentGeneration = 0;

function usingLocalFiles() {
  return state.fileSource === 'localfs' && !!localFsBridge?.dirHandle;
}

function activeFileBackend() {
  return usingLocalFiles() ? localFsBridge : backend;
}

// ── DOM refs ──────────────────────────────────────────────────────────────────

const elEditor    = document.getElementById('editor');
const elPreview   = document.getElementById('preview');
const elFilename  = document.getElementById('filename');
const elDirty     = document.getElementById('dirty-indicator');
const elStatus    = document.getElementById('status');
const elWordcount = document.getElementById('wordcount');
const elFileTree  = document.getElementById('file-tree');
const elStatusbar = document.querySelector('.statusbar');
const elSaveasModal = document.getElementById('saveas-modal');

// ── Boot ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', async () => {
  _injectModeBadge();
  updateBackendUi();
  wireEvents();
  setupSidebarResize();
  registerServiceWorker();
  setupMobileServerMode();

  await detectBackend();
  updateBackendUi();

  const accountReady = await refreshAccount();
  if (backendMode === 'api' && accountReady) {
    const ready = await loadFileTree('');
    if (ready) showStatus(`Workspace ready — ${getBackendDescription()}`);
  }
  setupMobileServerMode();
  if (!state.mobileServerMode) setViewMode('wysiwyg');
  await renderPreview();
});

function _injectModeBadge() {
  const badge = document.createElement('span');
  badge.id        = 'mode-badge';
  badge.className = 'mode-badge';
  badge.textContent = '…';
  document.querySelector('.statusbar').appendChild(badge);
}

function registerServiceWorker() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('./sw.js?v=28').catch(() => {/* ignore */});
  }
}

function setupSidebarResize() {
  const layout = document.querySelector('.main-layout');
  const sidebar = document.getElementById('file-browser');
  const splitter = document.getElementById('sidebar-resizer');
  const minWidth = 240;
  const maxWidth = () => Math.max(minWidth, layout.clientWidth - 280 - splitter.offsetWidth);
  const updateValue = () => {
    if (!splitter.getClientRects().length) return;
    splitter.setAttribute('aria-valuemin', String(minWidth));
    splitter.setAttribute('aria-valuemax', String(maxWidth()));
    splitter.setAttribute('aria-valuenow', String(Math.round(sidebar.getBoundingClientRect().width)));
  };
  const resize = width => {
    layout.style.setProperty('--sidebar-w', `${Math.max(minWidth, Math.min(maxWidth(), width))}px`);
    updateValue();
  };
  let drag = null;
  splitter.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    drag = { id: event.pointerId, x: event.clientX, width: sidebar.getBoundingClientRect().width };
    splitter.setPointerCapture(event.pointerId);
    layout.classList.add('resizing');
    event.preventDefault();
  });
  splitter.addEventListener('pointermove', event => {
    if (drag && event.pointerId === drag.id) resize(drag.width + event.clientX - drag.x);
  });
  splitter.addEventListener('lostpointercapture', () => {
    drag = null;
    layout.classList.remove('resizing');
  });
  splitter.addEventListener('keydown', event => {
    const width = sidebar.getBoundingClientRect().width;
    if (event.key === 'ArrowLeft') resize(width - 20);
    else if (event.key === 'ArrowRight') resize(width + 20);
    else if (event.key === 'Home') resize(minWidth);
    else if (event.key === 'End') resize(maxWidth());
    else return;
    event.preventDefault();
  });
  window.addEventListener('resize', updateValue);
  updateValue();
}

// ── Event wiring ──────────────────────────────────────────────────────────────

function wireEvents() {
  elEditor.addEventListener('input', onEditorInput);
  document.addEventListener('keydown', onKeydown);
  document.addEventListener('click', e => {
    document.querySelectorAll('.action-menu[open]').forEach(menu => {
      if (!menu.contains(e.target) || e.target.closest('button')) menu.open = false;
    });
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      document.querySelectorAll('.action-menu[open]').forEach(menu => { menu.open = false; });
    }
  });

  document.getElementById('btn-new').addEventListener('click', newFile);
  document.getElementById('btn-save').addEventListener('click', saveFile);
  document.getElementById('btn-upload-file').addEventListener('click', () => openUploadPicker(false));
  document.getElementById('btn-sidebar-upload').addEventListener('click', () => openUploadPicker(false));
  document.getElementById('mobile-back-to-files').addEventListener('click', () => {
    document.body.classList.remove('mobile-preview-open');
    document.getElementById('media-video').pause();
    elFileTree.focus();
  });
  document.getElementById('btn-direct-upload').addEventListener('click', () => openUploadPicker(true));
  document.getElementById('btn-protected-upload').addEventListener('click', () => openUploadPicker('protected'));
  document.getElementById('btn-protected-files').addEventListener('click', openProtectedFiles);
  document.getElementById('protected-close').addEventListener('click', () =>
    document.getElementById('protected-modal').classList.remove('open')
  );
  document.getElementById('upload-file-input').addEventListener('change', uploadSelectedFiles);
  document.getElementById('btn-export-word').addEventListener('click', exportWord);
  document.getElementById('btn-print').addEventListener('click', triggerPrint);
  document.getElementById('btn-open-folder').addEventListener('click', openFolder);
  document.getElementById('btn-backend').addEventListener('click', openBackendModal);
  document.getElementById('btn-account').addEventListener('click', () => showAccountDialog());
  document.getElementById('account-close').addEventListener('click', closeAccountDialog);
  document.getElementById('account-logout').addEventListener('click', logoutAccount);
  document.getElementById('account-register').addEventListener('click', () => submitAccount('register'));
  document.getElementById('account-form').addEventListener('submit', e => {
    e.preventDefault();
    submitAccount('login');
  });
  document.getElementById('backend-cancel').addEventListener('click', closeBackendModal);
  document.getElementById('backend-save').addEventListener('click', confirmBackendChoice);
  document.getElementById('backend-input').addEventListener('keydown', e => {
    if (e.key === 'Enter') confirmBackendChoice();
    if (e.key === 'Escape') closeBackendModal();
  });
  document.getElementById('backend-modal').addEventListener('click', e => {
    if (e.target === document.getElementById('backend-modal')) closeBackendModal();
  });
  document.querySelectorAll('input[name="backend-mode"]').forEach(el => {
    el.addEventListener('change', onBackendModeChange);
  });

  document.getElementById('dark-toggle').addEventListener('change', e => {
    state.dark = e.target.checked;
    document.body.classList.toggle('dark', state.dark);
    renderPreview();
  });

  document.getElementById('saveas-cancel').addEventListener('click', closeSaveAsModal);
  document.getElementById('saveas-confirm').addEventListener('click', confirmSaveAs);
  document.getElementById('saveas-input').addEventListener('keydown', e => {
    if (e.key === 'Enter')  confirmSaveAs();
    if (e.key === 'Escape') closeSaveAsModal();
  });
  elSaveasModal.addEventListener('click', e => {
    if (e.target === elSaveasModal) closeSaveAsModal();
  });
}

// ── Editor input ──────────────────────────────────────────────────────────────

function onEditorInput() {
  state.content = elEditor.value;
  setDirty(true);
  updateWordCount();
  debounceRender();
}

function debounceRender() {
  clearTimeout(state.renderTimer);
  state.renderTimer = setTimeout(renderPreview, 280);
}

function updateWordCount() {
  const words = state.content.trim() ? state.content.trim().split(/\s+/).length : 0;
  elWordcount.textContent = words + ' word' + (words !== 1 ? 's' : '');
}

// ── Preview rendering ─────────────────────────────────────────────────────────

let previewScrollY = 0;
const PREVIEW_BRIDGE = `<script>
window.addEventListener('message', e => {
  if (e.source !== window.parent) return;
  if (e.data?.type === 'filespan:print') { window.focus(); window.print(); }
  if (e.data?.type === 'filespan:scroll' && Number.isFinite(e.data.y)) window.scrollTo(0, e.data.y);
});
window.addEventListener('scroll', () => window.parent.postMessage({ type: 'filespan:scroll', y: window.scrollY }, '*'));
<\/script>`;

window.addEventListener('message', e => {
  if (e.source === elPreview.contentWindow && e.data?.type === 'filespan:scroll' && Number.isFinite(e.data.y)) {
    previewScrollY = e.data.y;
  }
});

async function renderPreview(forcePreview = false) {
  const generation = documentGeneration;
  const fileBackend = activeFileBackend();
  if (!fileBackend) return false;
  if (state.viewMode === 'wysiwyg' && !forcePreview) { _syncWysiwygFromState(); return true; }
  if (state.viewMode === 'pdf' || state.viewMode === 'media') return false;

  // Preserve scroll position across re-renders
  const savedY = previewScrollY;

  try {
    const basePath = state.currentPath
      ? state.currentPath.split('/').slice(0, -1).join('/') || null
      : null;
    const renderer = usingLocalFiles() ? localFsBridge : backend;
    const html = await renderer.render(state.content, state.dark, usingLocalFiles() ? null : basePath);
    if (generation !== documentGeneration) return false;
    const loaded = forcePreview
      ? new Promise(resolve => elPreview.addEventListener('load', resolve, { once: true }))
      : null;
    elPreview.srcdoc = html.replace(/<\/head\s*>/i, `${PREVIEW_BRIDGE}</head>`);
    elPreview.addEventListener('load', () => {
      elPreview.contentWindow?.postMessage({ type: 'filespan:scroll', y: savedY }, '*');
    }, { once: true });
    if (loaded) await loaded;
    return true;
  } catch (err) {
    console.error('[pymd] render error:', err);
    return false;
  }
}

// ── File tree ─────────────────────────────────────────────────────────────────

async function loadFileTree(dir = '') {
  const generation = documentGeneration;
  const fileBackend = activeFileBackend();
  if (!fileBackend || backendMode === 'none') return;
  state.treeDir = dir;
  try {
    const { files, dir: currentDir } = await fileBackend.listFiles(dir);
    if (generation !== documentGeneration) return;
    renderFileTree(files, currentDir);
  } catch (err) {
    console.error('[pymd] file tree error:', err);
  }
}

function renderFileTree(files, currentDir) {
  elFileTree.innerHTML = '';

  if (currentDir) {
    const parts  = currentDir.split('/');
    const parent = parts.length > 1 ? parts.slice(0, -1).join('/') : '';
    const back   = makeTreeItem('↑ ..', '', true);
    back.classList.add('back');
    back.addEventListener('click', () => loadFileTree(parent));
    elFileTree.appendChild(back);
  }

  if (!files.length) {
    const empty = document.createElement('div');
    empty.className = 'file-empty';
    empty.textContent = 'No .md files here';
    elFileTree.appendChild(empty);
    return;
  }

  for (const f of files) {
    const icon = f.type === 'dir' ? '📁' : '📄';
    const item = makeTreeItem(`${icon} ${f.name}`, f.path, f.type === 'dir');
    if (f.path === state.currentPath) item.classList.add('active');

    item.addEventListener('click', () =>
      f.type === 'dir' ? loadFileTree(f.path) : openFile(f.path)
    );
    elFileTree.appendChild(item);
  }
}

function makeTreeItem(label, path, isDir) {
  const el = document.createElement('div');
  el.className   = 'file-item' + (isDir ? ' dir' : '');
  el.dataset.path = path;
  const text = document.createElement('span');
  text.className = 'file-item-label';
  text.textContent = label;
  el.appendChild(text);
  el.setAttribute('role', 'treeitem');
  el.tabIndex = 0;
  el.addEventListener('keydown', event => {
    if (event.target === el && (event.key === 'Enter' || event.key === ' ')) {
      event.preventDefault();
      el.click();
    }
  });
  return el;
}

// ── File open / save / new ────────────────────────────────────────────────────

async function openFile(path) {
  const generation = documentGeneration;
  const fileBackend = activeFileBackend();
  if (!fileBackend) return;
  if (state.dirty && !confirmDiscard()) return;
  try {
    const { content, path: filePath, name } = await fileBackend.readFile(path);
    if (generation !== documentGeneration) return;
    if (state.viewMode === 'pdf' || state.viewMode === 'media') {
      setViewMode(state.mobileServerMode ? 'preview' : _savedViewModeBeforePdf);
    }
    state.currentPath = filePath;
    state.content     = content;
    elEditor.value    = content;
    elFilename.textContent = logicalDisplayNames.get(filePath) || name;
    setDirty(false);
    updateWordCount();
    highlightActiveFile(filePath);
    if (state.viewMode === 'wysiwyg') _syncWysiwygFromState(true);
    await renderPreview();
    if (state.mobileServerMode) {
      setViewMode('preview');
      showMobilePreview();
    }
    showStatus('Opened: ' + name);
  } catch (err) {
    if (generation === documentGeneration) {
      showStatus('Error opening file', true);
      console.error(err);
    }
  }
}

async function newFile() {
  if (state.dirty && !confirmDiscard()) return false;
  if (state.viewMode === 'pdf' || state.viewMode === 'media') {
    setViewMode(state.mobileServerMode ? 'preview' : _savedViewModeBeforePdf);
  }
  state.currentPath = null;
  state.content     = '';
  elEditor.value    = '';
  elFilename.textContent = 'untitled.md';
  setDirty(false);
  updateWordCount();
  highlightActiveFile(null);
  if (state.viewMode === 'wysiwyg') _syncWysiwygFromState(true);
  await renderPreview();
  return true;
}

async function saveFile() {
  const fileBackend = activeFileBackend();
  if (!fileBackend || backendMode === 'none') {
    showStatus('No backend — run  pymd serve  to save files', true);
    return;
  }
  if (!state.currentPath) { openSaveAsModal(); return; }
  await doSave(state.currentPath);
}

async function doSave(path) {
  const generation = documentGeneration;
  const isNew = !state.currentPath;
  try {
    const { path: savedPath } = await activeFileBackend().writeFile(path, state.content);
    if (generation !== documentGeneration) return;
    if (isNew && !usingLocalFiles() && backendMode === 'api') {
      await assignLogicalSource(savedPath, state.treeDir || null);
    }
    state.currentPath = savedPath;
    elFilename.textContent = savedPath.split('/').pop();
    setDirty(false);
    highlightActiveFile(savedPath);
    await loadFileTree(state.treeDir);
    showStatus('Saved ✓');
  } catch (err) {
    if (generation === documentGeneration) {
      showStatus('Save failed', true);
      console.error(err);
    }
  }
}

// ── Folder picker (Phase 3 standalone) ───────────────────────────────────────

async function openFolder() {
  if (!localFsBridge) {
    showStatus(localFolderUnavailableReason || 'Open Folder is not available in this browser', true);
    return;
  }
  try {
    await localFsBridge.openFolder();
    if (state.viewMode === 'media') setViewMode(state.mobileServerMode ? 'preview' : _savedViewModeBeforePdf);
    state.fileSource = 'localfs';
    updateFileActions();
    await loadFileTree('');
    showStatus('Folder opened: ' + localFsBridge.dirHandle.name + (backendMode === 'api' ? ` using ${getBackendDescription()}` : ''));
  } catch (err) {
    if (err.name !== 'AbortError') {
      showStatus('Could not open folder', true);
    }
  }
}

// ── Save-As modal ─────────────────────────────────────────────────────────────

function openSaveAsModal() {
  const input = document.getElementById('saveas-input');
  input.value = state.currentPath || 'untitled.md';
  elSaveasModal.classList.add('open');
  setTimeout(() => { input.focus(); input.select(); }, 40);
}

function closeSaveAsModal() {
  elSaveasModal.classList.remove('open');
}

function confirmSaveAs() {
  let name = document.getElementById('saveas-input').value.trim().split(/[/\\]/).pop();
  if (!name) return;
  if (!name.toLowerCase().endsWith('.md')) name += '.md';
  closeSaveAsModal();
  doSave(name);
}

async function promptNewFile() {
  if (!await newFile()) return;
  openSaveAsModal();
}

async function assignLogicalSource(sourcePath, folderId) {
  if (!backendInfo?.features?.logical_view) return;
  const response = await fetchApi('/api/logical/entries/assign', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_path: sourcePath, folder_id: folderId }),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail || `Could not assign logical view: HTTP ${response.status}`);
  }
}

// ── Export ────────────────────────────────────────────────────────────────────

async function exportWord() {
  const generation = documentGeneration;
  if (!state.content.trim()) { showStatus('Nothing to export', true); return; }
  if (!backend) { showStatus('No backend available', true); return; }

  const base  = state.currentPath
    ? state.currentPath.split('/').pop().replace(/\.md$/i, '')
    : 'document';
  const fname = base + '.docx';

  try {
    showStatus('Exporting…');
    await backend.exportWord(state.content, fname);
    if (generation === documentGeneration) showStatus('Exported: ' + fname);
  } catch (err) {
    if (generation === documentGeneration) {
      showStatus('Export failed', true);
      console.error(err);
    }
  }
}

async function triggerPrint() {
  const generation = documentGeneration;
  if (!await renderPreview(true)) {
    if (generation === documentGeneration) showStatus('Could not render the document for printing', true);
    return;
  }
  elPreview.contentWindow.postMessage({ type: 'filespan:print' }, '*');
}

// ── Keyboard shortcuts ────────────────────────────────────────────────────────

function onKeydown(e) {
  const mod = e.ctrlKey || e.metaKey;
  if (mod && e.key === 's') { e.preventDefault(); saveFile(); }
  if (mod && e.key === 'n') { e.preventDefault(); newFile(); }
}

// ── Helpers ───────────────────────────────────────────────────────────────────

function setDirty(d) {
  state.dirty = d;
  elDirty.textContent = d ? '●' : '';
}

function showStatus(msg, isError = false) {
  elStatus.textContent = msg;
  elStatusbar.classList.toggle('error', isError);
  clearTimeout(state.statusTimer);
  state.statusTimer = setTimeout(() => {
    elStatus.textContent = workspaceReady
      ? `Ready — ${getBackendDescription()}`
      : 'Not connected — FileSpan';
    elStatusbar.classList.remove('error');
  }, 3500);
}

function confirmDiscard() {
  return confirm('You have unsaved changes. Discard them?');
}

function highlightActiveFile(path) {
  document.querySelectorAll('.file-item').forEach(el =>
    el.classList.toggle('active', el.dataset.path === path)
  );
}

function _triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a   = document.createElement('a');
  a.href     = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

async function downloadServerFile(path) {
  const generation = documentGeneration;
  if (backendMode !== 'api') {
    showStatus('Download needs a server backend', true);
    return;
  }
  try {
    showStatus('Preparing download...');
    if (backendInfo?.features?.direct_download) {
      const { blob, name } = await directDownload(path);
      if (generation !== documentGeneration) return;
      _triggerDownload(blob, name);
      showStatus('Directly downloaded: ' + name);
      return;
    }
    const resp = await fetchApi('/api/file/download?path=' + encodeURIComponent(path));
    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error(d.detail || `HTTP ${resp.status}`);
    }
    const disposition = resp.headers.get('Content-Disposition') || '';
    const fallback = path.split('/').pop() || 'download';
    const fname = disposition.match(/filename="?([^";\n]+)"?/)?.[1] || fallback;
    const blob = await resp.blob();
    if (generation !== documentGeneration) return;
    _triggerDownload(blob, fname);
    showStatus('Downloaded: ' + fname);
  } catch (err) {
    if (generation === documentGeneration) {
      showStatus('Download failed: ' + err.message, true);
      console.error(err);
    }
  }
}


// ============================================================================
// FORMATTING TOOLBAR  (Module M)
// ============================================================================

const FMT_ACTIONS = {
  bold:      { wrap: ['**', '**'],        sample: 'bold text' },
  italic:    { wrap: ['_', '_'],          sample: 'italic text' },
  strike:    { wrap: ['~~', '~~'],        sample: 'strikethrough' },
  code:      { wrap: ['`', '`'],          sample: 'code' },
  codeblock: { wrap: ['\n```\n', '\n```\n'], sample: 'code here' },
  link:      { wrap: ['[', '](url)'],     sample: 'link text' },
  image:     { wrap: ['![', '](url)'],    sample: 'alt text' },
};

const FMT_LINE_ACTIONS = {
  h1:    '# ',
  h2:    '## ',
  h3:    '### ',
  ul:    '- ',
  ol:    '1. ',
  quote: '> ',
};

document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.fmt-btn').forEach(btn => {
    btn.addEventListener('click', () => applyFormat(btn.dataset.action));
  });
});

function applyFormat(action) {
  if (action === 'hr') {
    insertAtCursor('\n\n---\n\n');
    return;
  }
  if (action === 'table') {
    insertAtCursor('\n| Column 1 | Column 2 | Column 3 |\n|----------|----------|----------|\n| Cell     | Cell     | Cell     |\n');
    return;
  }
  if (action in FMT_LINE_ACTIONS) {
    toggleLinePrefix(FMT_LINE_ACTIONS[action]);
    return;
  }
  if (action in FMT_ACTIONS) {
    const { wrap, sample } = FMT_ACTIONS[action];
    wrapSelection(wrap[0], wrap[1], sample);
  }
}

function wrapSelection(before, after, sample) {
  const start = elEditor.selectionStart;
  const end   = elEditor.selectionEnd;
  const sel   = elEditor.value.slice(start, end) || sample;
  const newVal = elEditor.value.slice(0, start) + before + sel + after + elEditor.value.slice(end);
  elEditor.value = newVal;
  elEditor.selectionStart = start + before.length;
  elEditor.selectionEnd   = start + before.length + sel.length;
  elEditor.focus();
  onEditorInput();
}

function insertAtCursor(text) {
  const pos = elEditor.selectionStart;
  elEditor.value = elEditor.value.slice(0, pos) + text + elEditor.value.slice(pos);
  elEditor.selectionStart = elEditor.selectionEnd = pos + text.length;
  elEditor.focus();
  onEditorInput();
}

function toggleLinePrefix(prefix) {
  const start = elEditor.selectionStart;
  const lineStart = elEditor.value.lastIndexOf('\n', start - 1) + 1;
  const lineVal   = elEditor.value.slice(lineStart);
  if (lineVal.startsWith(prefix)) {
    elEditor.value = elEditor.value.slice(0, lineStart) + lineVal.slice(prefix.length);
    elEditor.selectionStart = elEditor.selectionEnd = Math.max(lineStart, start - prefix.length);
  } else {
    elEditor.value = elEditor.value.slice(0, lineStart) + prefix + lineVal;
    elEditor.selectionStart = elEditor.selectionEnd = start + prefix.length;
  }
  elEditor.focus();
  onEditorInput();
}


// ============================================================================
// VIEW TOGGLE  (Module M2)
// ============================================================================

document.addEventListener('DOMContentLoaded', () => {
  ['split', 'source', 'preview', 'wysiwyg'].forEach(mode => {
    const btn = document.getElementById('vbtn-' + mode);
    if (btn) btn.addEventListener('click', () => setViewMode(mode));
  });
});

function setViewMode(mode) {
  const edPane  = document.getElementById('editor-pane');
  const prPane  = document.getElementById('preview-pane');
  const fmtBar  = document.getElementById('fmt-toolbar');
  const elWy    = document.getElementById('wysiwyg-editor');
  const elTa    = document.getElementById('editor');
  const notice  = document.getElementById('visual-editor-notice');

  if (mode === 'wysiwyg' && (typeof marked === 'undefined' || typeof TurndownService === 'undefined' || typeof turndownPluginGfm === 'undefined' || typeof DOMPurify === 'undefined')) {
    showStatus('Visual editor unavailable; using Text Editor. Check your connection and reload.', true);
    notice.classList.remove('hidden');
    mode = 'source';
  } else if (mode === 'wysiwyg') {
    notice.classList.add('hidden');
  }
  // Leaving a file viewer restores the existing Markdown document.
  if (state.viewMode === 'pdf' && mode !== 'pdf') {
    _closePdfViewer();
  }
  if (state.viewMode === 'media' && mode !== 'media') {
    _closeMediaViewer();
    highlightActiveFile(state.currentPath);
  }

  state.viewMode = mode;

  document.querySelectorAll('.view-btn').forEach(b => b.classList.remove('active'));
  const activeBtn = document.getElementById('vbtn-' + mode);
  if (activeBtn) activeBtn.classList.add('active');

  // Default: textarea visible, wysiwyg hidden
  elTa?.classList.remove('hidden');
  elWy?.classList.add('hidden');

  if (mode === 'split') {
    edPane.classList.remove('hidden');
    prPane.classList.remove('hidden');
    fmtBar?.classList.remove('hidden');
    renderPreview();
  } else if (mode === 'source') {
    edPane.classList.remove('hidden');
    prPane.classList.add('hidden');
    fmtBar?.classList.remove('hidden');
  } else if (mode === 'preview') {
    edPane.classList.add('hidden');
    prPane.classList.remove('hidden');
    fmtBar?.classList.add('hidden');
    renderPreview();
  } else if (mode === 'wysiwyg') {
    edPane.classList.remove('hidden');
    prPane.classList.add('hidden');
    fmtBar?.classList.remove('hidden');
    elTa?.classList.add('hidden');
    elWy?.classList.remove('hidden');
    _syncWysiwygFromState();
  }
}


// ============================================================================
// FILE MANAGEMENT  (Module F)
// ============================================================================

// ── State ─────────────────────────────────────────────────────────────────────
let ctxTargetPath = null;
let ctxTargetItem = null;
let newFolderParentId = null;
let logicalCurrentFolder = null;
const logicalDisplayNames = new Map();
let pdfActivePath = null;    // currently selected PDF
const mergePaths  = [];      // list for PDF merge

// ── Boot ──────────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  setupFileManagement();
  setupPdfModal();
  setupDragDrop();
  loadRecentFiles();
});

// ── Context menu ──────────────────────────────────────────────────────────────

function setupFileManagement() {
  const ctxMenu = document.getElementById('ctx-menu');

  // Close on outside click
  document.addEventListener('click', e => {
    if (!ctxMenu.contains(e.target)) ctxMenu.classList.add('hidden');
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') ctxMenu.classList.add('hidden');
  });

  document.getElementById('ctx-rename').addEventListener('click', () => {
    ctxMenu.classList.add('hidden');
    if (ctxTargetItem) openRenameModal(ctxTargetItem);
  });

  document.getElementById('ctx-download').addEventListener('click', () => {
    ctxMenu.classList.add('hidden');
    if (ctxTargetPath) downloadServerFile(ctxTargetPath);
  });

  document.getElementById('ctx-delete').addEventListener('click', async () => {
    ctxMenu.classList.add('hidden');
    if (ctxTargetItem) await deleteSelectedItem();
  });

  document.getElementById('ctx-info').addEventListener('click', () => {
    ctxMenu.classList.add('hidden');
    if (ctxTargetItem) showSelectedItemInfo();
  });

  document.getElementById('ctx-new-subfolder').addEventListener('click', () => {
    ctxMenu.classList.add('hidden');
    openNewFolderModal(ctxTargetItem?.type === 'dir' ? ctxTargetItem.id : ctxTargetItem?.parent_id);
  });
  document.getElementById('ctx-move').addEventListener('click', () => {
    ctxMenu.classList.add('hidden');
    openMoveModal();
  });
  document.getElementById('workspace-actions').addEventListener('click', event => {
    const bounds = event.currentTarget.getBoundingClientRect();
    showContextMenuAt('', bounds.left, bounds.bottom, {
      type: 'root', logical: true, id: null, name: 'My Files',
    });
  });
  document.getElementById('ctx-removed').addEventListener('click', () => {
    ctxMenu.classList.add('hidden');
    openRemovedModal();
  });
  document.getElementById('removed-close').addEventListener('click', () =>
    document.getElementById('removed-modal').classList.remove('open')
  );

  document.getElementById('newfolder-cancel').addEventListener('click', () =>
    document.getElementById('newfolder-modal').classList.remove('open')
  );
  document.getElementById('newfolder-confirm').addEventListener('click', confirmCreateFolder);
  document.getElementById('newfolder-input').addEventListener('keydown', e => {
    if (e.key === 'Enter')  confirmCreateFolder();
    if (e.key === 'Escape') document.getElementById('newfolder-modal').classList.remove('open');
  });

  // Rename modal
  document.getElementById('rename-cancel').addEventListener('click', () =>
    document.getElementById('rename-modal').classList.remove('open')
  );
  document.getElementById('rename-confirm').addEventListener('click', confirmRename);
  document.getElementById('rename-input').addEventListener('keydown', e => {
    if (e.key === 'Enter')  confirmRename();
    if (e.key === 'Escape') document.getElementById('rename-modal').classList.remove('open');
  });
  document.getElementById('move-cancel').addEventListener('click', () =>
    document.getElementById('move-modal').classList.remove('open')
  );
  document.getElementById('move-confirm').addEventListener('click', confirmMove);
}

function showContextMenu(e, path, item = null) {
  e.preventDefault();
  showContextMenuAt(path, e.clientX, e.clientY, item);
}

function showContextMenuAt(path, x, y, item = null) {
  ctxTargetPath = path;
  ctxTargetItem = item || { type: 'file', logical: false, id: null, path, name: path.split('/').pop() };
  const menu = document.getElementById('ctx-menu');
  const logical = ctxTargetItem.logical === true && !usingLocalFiles();
  const isFolder = ctxTargetItem.type === 'dir';
  const isRoot = ctxTargetItem.type === 'root';
  document.getElementById('ctx-download').classList.toggle(
    'hidden', isRoot || isFolder || usingLocalFiles() || backendMode !== 'api'
  );
  const browserOnly = usingLocalFiles();
  document.getElementById('ctx-rename').classList.toggle('hidden', isRoot || browserOnly);
  document.getElementById('ctx-delete').textContent = logical ? '🗑 Remove from view' : '🗑 Delete';
  document.getElementById('ctx-delete').classList.toggle('hidden', isRoot || browserOnly);
  document.getElementById('ctx-move').classList.toggle('hidden', !logical || isRoot);
  document.getElementById('ctx-new-subfolder').classList.toggle('hidden', !(logical && (isFolder || isRoot)));
  document.getElementById('ctx-removed').classList.toggle('hidden', !(logical && isRoot));
  document.getElementById('ctx-info').classList.toggle('hidden', usingLocalFiles() && isRoot);
  menu.classList.remove('hidden');
  menu.style.left = Math.max(0, Math.min(x, window.innerWidth - menu.offsetWidth)) + 'px';
  menu.style.top  = Math.max(0, Math.min(y, window.innerHeight - menu.offsetHeight)) + 'px';
}

// ── Rename ────────────────────────────────────────────────────────────────────

function openRenameModal(item) {
  const input = document.getElementById('rename-input');
  input.value = item.logical ? item.name : (item.path || item).split('/').pop();
  document.getElementById('rename-modal').classList.add('open');
  setTimeout(() => { input.focus(); input.select(); }, 40);
}

async function confirmRename() {
  const generation = documentGeneration;
  const target = ctxTargetItem;
  const newName = document.getElementById('rename-input').value.trim();
  document.getElementById('rename-modal').classList.remove('open');
  if (!newName || !target) return;

  try {
    if (target.logical) {
      const endpoint = target.type === 'dir'
        ? `/api/logical/folders/${target.id}/rename`
        : `/api/logical/entries/${target.id}/rename`;
      const resp = await fetchApi(endpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: newName }),
      });
      if (!resp.ok) { const d = await resp.json(); throw new Error(d.detail); }
      if (generation !== documentGeneration) return;
      showStatus('View renamed: ' + newName);
      await loadFileTree(state.treeDir);
      return;
    }
    const targetPath = target.path || ctxTargetPath;
    const resp = await fetchApi('/api/file/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: targetPath, new_name: newName }),
    });
    if (!resp.ok) { const d = await resp.json(); throw new Error(d.detail); }
    const { path: newPath } = await resp.json();
    if (generation !== documentGeneration) return;
    if (state.currentPath === targetPath) {
      state.currentPath = newPath;
      elFilename.textContent = newName;
    }
    if (state.viewMode === 'media' && mediaPath === targetPath) {
      await openMediaViewer(newPath, VIDEO_EXTS.has(newPath.split('.').pop().toLowerCase()));
    } else if (state.viewMode === 'pdf' && pdfActivePath === targetPath) {
      selectPdf(newPath);
    }
    showStatus('Renamed ✓');
    loadFileTree(state.treeDir);
  } catch (err) {
    if (generation === documentGeneration) showStatus('Rename failed: ' + err.message, true);
  }
}

// ── Delete ────────────────────────────────────────────────────────────────────

async function deleteFileWithConfirm(path) {
  const generation = documentGeneration;
  const name = path.split('/').pop();
  if (!confirm(`Delete "${name}"? This cannot be undone.`)) return;
  if (state.currentPath === path && state.dirty && !confirmDiscard()) return;

  try {
    const resp = await fetchApi('/api/file?path=' + encodeURIComponent(path), { method: 'DELETE' });
    if (!resp.ok) { const d = await resp.json(); throw new Error(d.detail); }
    if (generation !== documentGeneration) return;
    if (state.currentPath === path) {
      setDirty(false);
      await newFile();
      if (state.mobileServerMode) document.body.classList.remove('mobile-preview-open');
    } else if ((state.viewMode === 'media' && mediaPath === path) ||
               (state.viewMode === 'pdf' && pdfActivePath === path)) {
      setViewMode(state.mobileServerMode ? 'preview' : _savedViewModeBeforePdf);
      if (state.mobileServerMode) document.body.classList.remove('mobile-preview-open');
    }
    if (generation !== documentGeneration) return;
    showStatus('Deleted: ' + name);
    loadFileTree(state.treeDir);
  } catch (err) {
    if (generation === documentGeneration) showStatus('Delete failed: ' + err.message, true);
  }
}

// ── Create folder ─────────────────────────────────────────────────────────────

function openNewFolderModal(parentId = state.treeDir || null) {
  const input = document.getElementById('newfolder-input');
  newFolderParentId = parentId;
  input.value = '';
  document.getElementById('newfolder-modal').classList.add('open');
  setTimeout(() => input.focus(), 40);
}

async function confirmCreateFolder() {
  const generation = documentGeneration;
  const name = document.getElementById('newfolder-input').value.trim();
  document.getElementById('newfolder-modal').classList.remove('open');
  if (!name) return;

  try {
    const resp = await fetchApi('/api/logical/folders', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, parent_id: newFolderParentId }),
    });
    if (!resp.ok) { const d = await resp.json(); throw new Error(d.detail); }
    if (generation !== documentGeneration) return;
    showStatus('Folder created: ' + name);
    loadFileTree(state.treeDir);
  } catch (err) {
    if (generation === documentGeneration) showStatus('Failed: ' + err.message, true);
  }
}

async function deleteSelectedItem() {
  const target = ctxTargetItem;
  if (!target) return;
  if (!target.logical) {
    await deleteFileWithConfirm(target.path || ctxTargetPath);
    return;
  }
  const isFolder = target.type === 'dir';
  const message = isFolder
    ? `Remove folder "${target.name}" from this view? Its files and subfolders will move to the parent. No uploaded file will be deleted.`
    : `Remove "${target.name}" from this view? The uploaded file will remain stored.`;
  if (!confirm(message)) return;
  const endpoint = isFolder
    ? `/api/logical/folders/${target.id}/archive`
    : `/api/logical/entries/${target.id}/archive`;
  try {
    const response = await fetchApi(endpoint, { method: 'POST' });
    if (!response.ok) { const value = await response.json(); throw new Error(value.detail); }
    showStatus(isFolder ? 'Folder removed from view' : 'File removed from view');
    await loadFileTree(state.treeDir);
  } catch (error) {
    showStatus(`Remove failed: ${error.message}`, true);
  }
}

async function showSelectedItemInfo() {
  const target = ctxTargetItem;
  if (!target) return;
  if (!target.logical) {
    await showFileInfo(target.path || ctxTargetPath);
    return;
  }
  if (target.type === 'root') {
    const response = await fetchApi('/api/logical/folders');
    const folders = response.ok ? await response.json() : [];
    alert(`My Files\nLogical workspace view\n${folders.length} folder(s)\nUploaded files and folder actions do not change backend paths.`);
    return;
  }
  alert(target.type === 'dir'
    ? `📁 ${target.name}\nLogical folder\n${target.item_count || 0} item(s)\nFiles remain stored when this folder is removed.`
    : `📄 ${target.name}\nStatus: ${target.status || 'available'}\nRenaming or moving this view does not rename the uploaded file.`);
}

async function openRemovedModal() {
  const list = document.getElementById('removed-list');
  list.replaceChildren();
  const modal = document.getElementById('removed-modal');
  modal.classList.add('open');
  try {
    const response = await fetchApi('/api/logical/removed');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const removed = await response.json();
    const items = [
      ...removed.folders.map(item => ({ ...item, kind: 'folder' })),
      ...removed.entries.map(item => ({ ...item, kind: 'entry' })),
    ];
    if (!items.length) {
      const empty = document.createElement('p');
      empty.textContent = 'Nothing has been removed from this view.';
      list.append(empty);
      return;
    }
    for (const item of items) {
      const row = document.createElement('div');
      row.className = 'removed-row';
      const name = document.createElement('span');
      name.textContent = `${item.kind === 'folder' ? '📁' : '📄'} ${item.name}`;
      const restore = document.createElement('button');
      restore.className = 'btn';
      restore.textContent = 'Restore';
      restore.addEventListener('click', async () => {
        restore.disabled = true;
        const response = await fetchApi(
          `/api/logical/${item.kind === 'folder' ? 'folders' : 'entries'}/${item.id}/restore`,
          { method: 'POST' },
        );
        if (!response.ok) {
          const detail = await response.json().catch(() => ({}));
          restore.disabled = false;
          showStatus(detail.detail || 'Could not restore item', true);
          return;
        }
        await openRemovedModal();
        await loadFileTree(state.treeDir);
      });
      row.append(name, restore);
      list.append(row);
    }
  } catch (error) {
    list.textContent = `Could not load removed items: ${error.message}`;
  }
}

async function openMoveModal() {
  const target = ctxTargetItem;
  if (!target?.logical || target.type === 'root') return;
  const select = document.getElementById('move-folder-select');
  select.replaceChildren();
  const root = document.createElement('option');
  root.value = '';
  root.textContent = 'Workspace root';
  select.append(root);
  try {
    const response = await fetchApi('/api/logical/folders');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const folders = await response.json();
    const byId = new Map(folders.map(item => [item.id, item]));
    const path = item => {
      const parts = [item.name];
      let parent = item.parent_id;
      while (parent && byId.has(parent)) {
        const current = byId.get(parent);
        parts.unshift(current.name);
        parent = current.parent_id;
      }
      return parts.join(' / ');
    };
    for (const folder of folders) {
      if (target.type === 'dir' && folder.id === target.id) continue;
      const option = document.createElement('option');
      option.value = folder.id;
      option.textContent = path(folder);
      select.append(option);
    }
    document.getElementById('move-error').textContent = '';
    document.getElementById('move-modal').classList.add('open');
  } catch (error) {
    showStatus(`Could not load folders: ${error.message}`, true);
  }
}

async function confirmMove() {
  const target = ctxTargetItem;
  if (!target) return;
  const folderId = document.getElementById('move-folder-select').value || null;
  const endpoint = target.type === 'dir'
    ? `/api/logical/folders/${target.id}/move`
    : `/api/logical/entries/${target.id}/move`;
  const body = target.type === 'dir' ? { parent_id: folderId } : { folder_id: folderId };
  try {
    const response = await fetchApi(endpoint, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || `HTTP ${response.status}`);
    document.getElementById('move-modal').classList.remove('open');
    showStatus('Moved in My Files');
    await loadFileTree(state.treeDir);
  } catch (error) {
    document.getElementById('move-error').textContent = error.message;
  }
}

// ── File info ─────────────────────────────────────────────────────────────────

async function showFileInfo(path) {
  const generation = documentGeneration;
  try {
    const ext = path.split('.').pop().toLowerCase();
    if (ext === 'pdf') {
      const d = await getPdfInfo(path);
      if (generation !== documentGeneration) return;
      alert(`📄 ${d.name}\nPages: ${d.pages}\nTitle: ${d.title || '—'}\nAuthor: ${d.author || '—'}\nSize: ${(d.size_bytes/1024).toFixed(1)} KB`);
    } else {
      alert(`📝 ${path.split('/').pop()}`);
    }
  } catch { /* ignore */ }
}

// ── Drag-and-drop: open by dropping files onto editor ────────────────────────

function setupDragDrop() {
  const drop = document.getElementById('editor-pane') || document.body;
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('drag-over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('drag-over'));
  drop.addEventListener('drop', async e => {
    const generation = documentGeneration;
    e.preventDefault();
    drop.classList.remove('drag-over');
    const file = e.dataTransfer.files[0];
    if (!file) return;
    if (file.name.endsWith('.md')) {
      if (state.dirty && !confirmDiscard()) return;
      const content = await file.text();
      if (generation !== documentGeneration) return;
      state.content = content;
      state.currentPath = null;
      elEditor.value = content;
      elFilename.textContent = file.name + ' (unsaved)';
      setDirty(true);
      updateWordCount();
      if (state.viewMode === 'wysiwyg') _syncWysiwygFromState(true);
      await renderPreview();
    } else if (file.name.endsWith('.pdf') && backendMode === 'api') {
      showStatus('Drop PDF onto sidebar to use PDF Tools', false);
    }
  });
}

// ── Recent files (localStorage) ───────────────────────────────────────────────

const RECENT_KEY = 'pymd-recent-v1';

function recentStorageKey() {
  if (!usingLocalFiles() && backendInfo?.features?.user_accounts) return null;
  return RECENT_KEY;
}

function addToRecent(path, name) {
  const key = recentStorageKey();
  if (!key) return;
  let recent = JSON.parse(localStorage.getItem(key) || '[]');
  recent = recent.filter(r => r.path !== path);
  recent.unshift({ path, name, ts: Date.now() });
  recent = recent.slice(0, 10);
  localStorage.setItem(key, JSON.stringify(recent));
}

function loadRecentFiles() {
  // Only show recent files if the tree is empty and we have API backend
  // (they get shown before the first folder is loaded)
}

// ── Extend renderFileTree to add context menus + PDF class ───────────────────

const _origRenderFileTree = renderFileTree;
// Override to add context-menu and PDF support
window.renderFileTree = function(files, currentDir) {
  elFileTree.innerHTML = '';
  logicalDisplayNames.clear();
  for (const file of files) {
    if (file.logical && file.type === 'file') logicalDisplayNames.set(file.path, file.name);
  }
  const currentFolder = currentDir && typeof currentDir === 'object' ? currentDir : null;
  const rootLabel = state.mediaFilter === 'image'
    ? 'Pictures'
    : state.mediaFilter === 'video'
      ? 'Videos'
      : 'My Files';
  const currentName = currentFolder?.name || currentDir || rootLabel;
  document.getElementById('workspace-location').textContent = currentName;
  document.getElementById('workspace-location').title = currentName;

  if (currentFolder) {
    const back = makeTreeItem('← Back to parent folder', '', true);
    back.classList.add('back');
    back.addEventListener('click', () => loadFileTree(currentFolder.parent_id || ''));
    elFileTree.appendChild(back);
  } else if (currentDir) {
    const parts  = currentDir.split('/');
    const parent = parts.length > 1 ? parts.slice(0, -1).join('/') : '';
    const back   = makeTreeItem('← Back to parent folder', '', true);
    back.classList.add('back');
    back.addEventListener('click', () => loadFileTree(parent));
    elFileTree.appendChild(back);
  }

  const key = recentStorageKey();
  const recent = key ? JSON.parse(localStorage.getItem(key) || '[]') : [];
  if (!files.length && !currentDir && recent.length && usingLocalFiles()) {
    const hdr = document.createElement('div');
    hdr.className   = 'recent-header';
    hdr.textContent = 'Recent';
    elFileTree.appendChild(hdr);
    for (const r of recent.slice(0, 5)) {
      const item = makeTreeItem('🕐 ' + r.name, r.path, false);
      item.addEventListener('click', () => openFile(r.path));
      item.addEventListener('contextmenu', e => showContextMenu(e, r.path));
      elFileTree.appendChild(item);
    }
    return;
  }

  if (!files.length) {
    const empty = document.createElement('div');
    empty.className = 'file-empty';
    empty.textContent = 'No files here';
    elFileTree.appendChild(empty);
    return;
  }

  for (const f of files) {
    const isPdf = f.ext === 'pdf';
    const isImage = IMAGE_EXTS.has(f.ext);
    const isVideo = VIDEO_EXTS.has(f.ext);
    const isDownload = f.type === 'file' && !isPdf && !isImage && !isVideo && f.ext !== 'md';
    const icons = { pdf: '📑', docx: 'W', xlsx: 'X', pptx: 'P' };
    const icon  = f.type === 'dir' ? '📁' : (isImage ? '🖼' : isVideo ? '🎞' : (icons[f.ext] || '📄'));
    const item  = makeTreeItem(`${icon} ${f.name}`, f.path, f.type === 'dir');
    if (!usingLocalFiles() && backendMode === 'api') {
      const actions = document.createElement('button');
      actions.className = 'file-actions';
      actions.type = 'button';
      actions.textContent = '⋯';
      actions.setAttribute('aria-label', `Actions for ${f.name}`);
      actions.setAttribute('aria-haspopup', 'menu');
      actions.addEventListener('click', e => {
        e.stopPropagation();
        const bounds = actions.getBoundingClientRect();
        showContextMenuAt(f.path, bounds.left, bounds.bottom, f);
      });
      item.appendChild(actions);
    }
    if (isPdf) item.classList.add('pdf');
    if (isDownload) item.classList.add('office');
    const activePath = state.viewMode === 'media' ? mediaPath : state.viewMode === 'pdf' ? pdfActivePath : state.currentPath;
    if (f.path === activePath) item.classList.add('active');

    if (f.type === 'dir') {
      item.addEventListener('click', () => loadFileTree(f.path));
      item.addEventListener('contextmenu', e => showContextMenu(e, f.path, f));
    } else if (isPdf) {
      item.addEventListener('click', () => selectPdf(f.path));
      item.addEventListener('contextmenu', e => showContextMenu(e, f.path, f));
    } else if (isImage || isVideo) {
      item.addEventListener('click', () => openMediaViewer(f.path, isVideo));
      item.addEventListener('contextmenu', e => showContextMenu(e, f.path, f));
    } else if (isDownload) {
      item.addEventListener('click', () => downloadServerFile(f.path));
      item.addEventListener('contextmenu', e => showContextMenu(e, f.path, f));
    } else {
      item.addEventListener('click', () => {
        openFile(f.path);
        addToRecent(f.path, f.name);
      });
      item.addEventListener('contextmenu', e => showContextMenu(e, f.path, f));
    }
    elFileTree.appendChild(item);
  }
};

// Patch loadFileTree to include server workspace document and media types.
const _origLoadFileTree = loadFileTree;
window.loadFileTree = async function(dir = '') {
  pictureViewOpen = false;
  organizedViewOpen = false;
  clearTimeout(organizedRefreshTimer);
  updateFileActions();
  const generation = documentGeneration;
  const fileBackend = activeFileBackend();
  if (!fileBackend || backendMode === 'none') return;
  state.treeDir = dir;
  try {
    if (usingLocalFiles()) {
      const { files, dir: currentDir } = await localFsBridge.listFiles(dir);
      if (generation !== documentGeneration) return;
      workspaceReady = true;
      updateFileActions();
      window.renderFileTree(files, currentDir);
      return true;
    }

    const types = [
      'md', 'pdf', 'docx', 'xlsx', 'pptx',
      'jpg', 'jpeg', 'png', 'gif', 'webp', 'heic', 'heif', 'avif', 'bmp', 'tif', 'tiff', 'dng',
      'mp4', 'mov', 'm4v', 'webm', '3gp', '3g2', 'avi', 'mkv', 'mpeg', 'mpg',
    ];
    const useLogicalView = backendInfo?.features?.logical_view === true;
    let url;
    if (useLogicalView) {
      const params = new URLSearchParams();
      if (dir) params.set('folder_id', dir);
      if (state.mediaFilter && state.mediaFilter !== 'all') params.set('media', state.mediaFilter);
      const qs = params.toString();
      url = `/api/logical${qs ? `?${qs}` : ''}`;
    } else {
      url = `/api/files?dir=${encodeURIComponent(dir)}&types=${types.join(',')}`;
    }
    const resp = await fetchApi(url);
    if (!resp.ok) {
      const detail = resp.status === 401
        ? 'sign in required'
        : resp.status === 403
          ? 'origin or request rejected'
          : `HTTP ${resp.status}`;
      throw new Error(`File list failed: ${detail}`);
    }
    const result = await resp.json();
    if (generation !== documentGeneration) return;
    let files;
    let folder;
    if (useLogicalView) {
      folder = result.folder;
      logicalCurrentFolder = folder;
      files = [
        ...result.folders.map(item => ({ ...item, logical: true, path: item.id })),
        ...result.entries.map(item => ({ ...item, logical: true })),
      ];
    } else {
      folder = result.dir;
      files = result.files;
      logicalCurrentFolder = null;
    }
    workspaceReady = true;
    updateSelectedConnectionState('Workspace ready');
    updateFileActions();
    window.renderFileTree(files, folder);
    return true;
  } catch (err) {
    if (generation === documentGeneration) {
      workspaceReady = false;
      updateSelectedConnectionState('Workspace unavailable');
      updateFileActions();
      showStatus(`Workspace unavailable — ${describeConnectionError(err)}`, true);
      console.error('[pymd] file tree error:', err);
    }
    return false;
  }
};


// ============================================================================
// PDF TOOLS  (Module P)
// ============================================================================

function selectPdf(path) {
  pdfActivePath = path;
  updatePdfInfoBar(path);
  syncPdfPathDisplays(path);
  highlightActiveFile(path);
  _openPdfViewer(path);
  showMobilePreview();
}

async function updatePdfInfoBar(path) {
  const generation = documentGeneration;
  const bar = document.getElementById('pdf-info-bar');
  if (!path) { bar.textContent = 'No PDF selected'; return; }
  bar.textContent = 'Loading…';
  try {
    const d = await getPdfInfo(path);
    if (generation !== documentGeneration) return;
    bar.textContent = `${d.name}  ·  ${d.pages} pages  ·  ${(d.size_bytes/1024).toFixed(0)} KB  ·  ${d.title || ''}`;
  } catch {
    if (generation === documentGeneration) bar.textContent = path.split('/').pop();
  }
}

let directUploadRequested = false;

async function openProtectedFiles() {
  const generation = documentGeneration;
  const modal = document.getElementById('protected-modal');
  const status = document.getElementById('protected-status');
  const list = document.getElementById('protected-list');
  modal.classList.add('open');
  list.replaceChildren();
  status.textContent = 'Loading originals…';
  try {
    const response = await fetchApi('/api/protected/files');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const { files } = await response.json();
    if (generation !== documentGeneration) return;
    status.textContent = files.length ? `${files.length} original(s)` : 'No protected originals yet.';
    for (const file of files) {
      const row = document.createElement('p');
      const name = document.createElement('span');
      name.textContent = `${file.name} (${file.size} bytes) `;
      const button = document.createElement('button');
      button.className = 'btn';
      button.textContent = 'Download original';
      button.addEventListener('click', async () => {
        button.disabled = true;
        try {
          if (backendInfo?.features?.direct_download) {
            const { blob, name: filename } = await directDownload(file.id, true);
            if (generation === documentGeneration) _triggerDownload(blob, filename);
            return;
          }
          const download = await fetchApi(`/api/protected/file/${encodeURIComponent(file.id)}`);
          if (!download.ok) throw new Error(`HTTP ${download.status}`);
          const blob = await download.blob();
          if (generation === documentGeneration) _triggerDownload(blob, file.name);
        } catch (error) {
          if (generation === documentGeneration) status.textContent = `Download failed: ${error.message}`;
        } finally {
          button.disabled = false;
        }
      });
      row.append(name, button);
      list.append(row);
    }
  } catch (error) {
    if (generation === documentGeneration) status.textContent = `Unable to load originals: ${error.message}`;
  }
}

function openUploadPicker(direct) {
  if (backendMode !== 'api') {
    showStatus('Upload needs a server backend', true);
    return;
  }
  directUploadRequested = direct;
  document.getElementById('upload-file-input').click();
}

function waitForChannel(channel, eventName, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => finish(new Error('Direct connection timed out')), timeoutMs);
    function finish(error, event) {
      clearTimeout(timer);
      channel.removeEventListener(eventName, onEvent);
      channel.removeEventListener('close', onClose);
      channel.removeEventListener('error', onError);
      error ? reject(error) : resolve(event);
    }
    function onEvent(event) { finish(null, event); }
    function onClose() { finish(new Error('Direct connection closed')); }
    function onError() { finish(new Error('Direct connection failed')); }
    channel.addEventListener(eventName, onEvent, { once: true });
    channel.addEventListener('close', onClose, { once: true });
    channel.addEventListener('error', onError, { once: true });
    if (channel.readyState === 'closed') onClose();
  });
}

async function directUpload(file, directory, protectedUpload = false) {
  const configResponse = await fetchApi('/api/direct/config');
  if (!configResponse.ok) throw new Error(`Direct configuration: HTTP ${configResponse.status}`);
  const config = await configResponse.json();
  if (file.size > config.max_file_size) throw new Error('File exceeds the direct-upload size limit');
  let sha256;
  if (protectedUpload) {
    if (!window.crypto?.subtle) throw new Error('SHA-256 verification requires a secure browser context');
    const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
    sha256 = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
  }
  const peer = new RTCPeerConnection({ iceServers: config.ice_servers });
  const channel = peer.createDataChannel('filespan-upload', { ordered: true });
  try {
    await peer.setLocalDescription(await peer.createOffer());
    if (peer.iceGatheringState !== 'complete') {
      await new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          peer.removeEventListener('icegatheringstatechange', changed);
          reject(new Error('ICE gathering timed out'));
        }, 15000);
        function changed() {
          if (peer.iceGatheringState === 'complete') {
            clearTimeout(timer);
            peer.removeEventListener('icegatheringstatechange', changed);
            resolve();
          }
        }
        peer.addEventListener('icegatheringstatechange', changed);
        changed();
      });
    }
    const response = await fetchApi('/api/direct/offer', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sdp: peer.localDescription.sdp, dir: directory, protected: protectedUpload }),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `Signaling: HTTP ${response.status}`);
    }
    await peer.setRemoteDescription(await response.json());
    if (channel.readyState !== 'open') await waitForChannel(channel, 'open');
    let reply = waitForChannel(channel, 'message');
    channel.send(JSON.stringify({ type: 'start', name: file.name, size: file.size, sha256 }));
    let result = JSON.parse((await reply).data);
    if (result.type !== 'ready') throw new Error(result.detail || 'Direct upload rejected');
    channel.bufferedAmountLowThreshold = 256 * 1024;
    for (let offset = 0; offset < file.size; offset += 16 * 1024) {
      if (channel.bufferedAmount > 512 * 1024) await waitForChannel(channel, 'bufferedamountlow');
      channel.send(await file.slice(offset, offset + 16 * 1024).arrayBuffer());
    }
    reply = waitForChannel(channel, 'message');
    channel.send(JSON.stringify({ type: 'finish' }));
    result = JSON.parse((await reply).data);
    if (result.type !== 'complete') throw new Error(result.detail || 'Direct upload failed');
    if (protectedUpload && result.sha256 !== sha256) throw new Error('Server checksum does not match');
    return result;
  } finally {
    peer.close();
  }
}

async function directDownload(path, protectedDownload = false) {
  if (!window.crypto?.subtle) throw new Error('SHA-256 verification requires a secure browser context');
  const configResponse = await fetchApi('/api/direct/config');
  if (!configResponse.ok) throw new Error(`Direct configuration: HTTP ${configResponse.status}`);
  const config = await configResponse.json();
  const peer = new RTCPeerConnection({ iceServers: config.ice_servers });
  const channel = peer.createDataChannel('filespan-download', { ordered: true });
  channel.binaryType = 'arraybuffer';
  try {
    await peer.setLocalDescription(await peer.createOffer());
    if (peer.iceGatheringState !== 'complete') {
      await new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          peer.removeEventListener('icegatheringstatechange', changed);
          reject(new Error('ICE gathering timed out'));
        }, 15000);
        function changed() {
          if (peer.iceGatheringState === 'complete') {
            clearTimeout(timer);
            peer.removeEventListener('icegatheringstatechange', changed);
            resolve();
          }
        }
        peer.addEventListener('icegatheringstatechange', changed);
        changed();
      });
    }
    const response = await fetchApi('/api/direct/offer', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sdp: peer.localDescription.sdp, download_path: path, protected: protectedDownload }),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `Signaling: HTTP ${response.status}`);
    }
    await peer.setRemoteDescription(await response.json());
    if (channel.readyState !== 'open') await waitForChannel(channel, 'open');
    return await new Promise((resolve, reject) => {
      let metadata = null;
      let received = 0;
      const chunks = [];
      const timer = setTimeout(() => finish(new Error('Direct download timed out')), 180000);
      function finish(error, result) {
        clearTimeout(timer);
        channel.removeEventListener('message', onMessage);
        channel.removeEventListener('close', onClose);
        channel.removeEventListener('error', onError);
        error ? reject(error) : resolve(result);
      }
      function onClose() { finish(new Error('Direct connection closed')); }
      function onError() { finish(new Error('Direct connection failed')); }
      async function onMessage(event) {
        try {
          if (event.data instanceof ArrayBuffer) {
            if (!metadata || received + event.data.byteLength > metadata.size) throw new Error('Invalid download chunk');
            chunks.push(event.data);
            received += event.data.byteLength;
            return;
          }
          const message = JSON.parse(event.data);
          if (message.type === 'error') throw new Error(message.detail || 'Direct download rejected');
          if (message.type === 'start' && !metadata && Number.isSafeInteger(message.size)
              && message.size >= 0 && message.size <= config.max_file_size && typeof message.name === 'string') {
            metadata = message;
            return;
          }
          if (message.type !== 'complete' || !metadata || received !== metadata.size) throw new Error('Incomplete direct download');
          const blob = new Blob(chunks);
          const digest = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
          const sha256 = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
          if (sha256 !== message.sha256) throw new Error('Direct download checksum mismatch');
          finish(null, { blob, name: metadata.name });
        } catch (error) { finish(error); }
      }
      channel.addEventListener('message', onMessage);
      channel.addEventListener('close', onClose);
      channel.addEventListener('error', onError);
      channel.send('{"type":"start"}');
    });
  } finally {
    peer.close();
  }
}

async function uploadSelectedFiles(e) {
  const generation = documentGeneration;
  const input = e.target;
  const files = Array.from(input.files || []);
  if (!files.length) return;
  const direct = directUploadRequested;
  directUploadRequested = false;
  const uploadButton = document.getElementById('btn-upload-file');
  const sidebarButton = document.getElementById('btn-sidebar-upload');
  const protectedButton = document.getElementById('btn-protected-upload');
  const directButton = document.getElementById('btn-direct-upload');
  let completed = 0;

  try {
    uploadButton.disabled = true;
    sidebarButton.disabled = true;
    protectedButton.disabled = true;
    directButton.disabled = true;
    showStatus(`Uploading ${files.length} file${files.length === 1 ? '' : 's'}...`);

    let result;
    if (direct) {
      if (!backendInfo?.features?.direct_upload) throw new Error('Direct upload is not available');
      const uploaded = [];
      for (const file of files) {
        const uploadedFile = await directUpload(file, '', direct === 'protected');
        if (uploadedFile.path || uploadedFile.name) {
          await assignLogicalSource(uploadedFile.path || uploadedFile.name, state.treeDir || null);
        }
        uploaded.push({ ...uploadedFile, name: uploadedFile.name || file.name });
        completed++;
        showStatus(`Directly uploaded ${completed} of ${files.length} files`);
      }
      result = { dir: '', files: uploaded };
    } else {
      const form = new FormData();
      form.append('dir', '');
      form.append('replace', 'true');
      files.forEach(file => form.append('files', file, file.name));
      const resp = await fetchApi('/api/files/upload', { method: 'POST', body: form });
      if (!resp.ok) {
        const d = await resp.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${resp.status}`);
      }
      result = await resp.json();
      for (const file of result.files) {
        await assignLogicalSource(file.path, state.treeDir || null);
      }
    }
    if (generation !== documentGeneration) return;
    await loadFileTree(state.treeDir);
    if (generation === documentGeneration) {
      showStatus(direct === 'protected'
        ? `Verified ${completed} file${completed === 1 ? '' : 's'}: original and working copy saved on server`
        : `${direct ? 'Directly uploaded' : 'Uploaded'} ${result.files.length} file${result.files.length === 1 ? '' : 's'}`);
    }
  } catch (err) {
    if (generation === documentGeneration) {
      if (completed) await loadFileTree(state.treeDir);
      if (generation !== documentGeneration) return;
      showStatus(`Upload failed${completed ? ` (${completed} of ${files.length} completed)` : ''}: ${err.message}`, true);
      console.error(err);
    }
  } finally {
    input.value = '';
    uploadButton.disabled = false;
    sidebarButton.disabled = false;
    protectedButton.disabled = false;
    directButton.disabled = false;
  }
}

function isLimitedMobileClient() {
  const ua = navigator.userAgent || '';
  return /iPhone|iPad|iPod/i.test(ua)
    || (window.matchMedia('(max-width: 720px)').matches && typeof window.showDirectoryPicker !== 'function');
}

function setupMobileServerMode() {
  state.mobileServerMode = isLimitedMobileClient();
  document.body.classList.toggle('mobile-server-mode', state.mobileServerMode);
  document.getElementById('btn-upload-file').classList.add('hidden');
  elEditor.readOnly = state.mobileServerMode;

  if (state.mobileServerMode) {
    state.fileSource = 'backend';
    document.body.classList.remove('mobile-preview-open');
    setViewMode('preview');
    if (backendMode === 'none') showStatus('Mobile view needs a server backend', true);
  }
  updateFileActions();
}

function updateFileActions() {
  const serverFiles = workspaceReady && backendMode === 'api' && !usingLocalFiles();
  const logicalServer = serverFiles && Boolean(backendInfo?.features?.logical_view);
  const canOrganize = serverFiles && Boolean(backendInfo?.features?.picture_organization || logicalServer);
  document.getElementById('btn-sidebar-upload').classList.toggle('hidden', !serverFiles);
  document.getElementById('btn-organized-view').classList.toggle('hidden', !canOrganize);
  document.getElementById('btn-picture-view').classList.toggle('hidden', !logicalServer);
  document.getElementById('btn-video-view').classList.toggle('hidden', !logicalServer);
  document.getElementById('btn-organized-view').classList.toggle('active', state.mediaFilter === 'all');
  document.getElementById('btn-picture-view').classList.toggle('active', state.mediaFilter === 'image');
  document.getElementById('btn-video-view').classList.toggle('active', state.mediaFilter === 'video');
  document.getElementById('workspace-actions').classList.toggle('hidden', !logicalServer);
  updateBackendUi();
}

function showMobilePreview() {
  if (state.mobileServerMode) document.body.classList.add('mobile-preview-open');
}

function openBackendModal() {
  const mode = backendPreference.mode || 'auto';
  const radio = document.querySelector(`input[name="backend-mode"][value="${mode}"]`)
    || document.querySelector('input[name="backend-mode"][value="auto"]');
  if (radio) radio.checked = true;

  const input = document.getElementById('backend-input');
  input.value = backendPreference.customUrl || '';
  document.getElementById('backend-custom-label').textContent = `${RUNTIME_CONFIG.cloudLabel}: ${RUNTIME_CONFIG.officialCloudUrl}`;
  document.getElementById('backend-status-detail').textContent = connectionSummary();
  document.getElementById('backend-modal').classList.add('open');
  onBackendModeChange();
  setTimeout(() => {
    if ((radio?.value || '') === 'custom') input.focus();
  }, 50);
}

function closeBackendModal() {
  document.getElementById('backend-modal').classList.remove('open');
}

function onBackendModeChange() {
  const selected = document.querySelector('input[name="backend-mode"]:checked')?.value || 'auto';
  const wrapper = document.getElementById('backend-input-wrap');
  wrapper.classList.toggle('hidden', selected !== 'custom');
}

async function confirmBackendChoice() {
  const selected = document.querySelector('input[name="backend-mode"]:checked')?.value || 'auto';
  const customUrl = document.getElementById('backend-input').value.trim();
  if (selected === 'custom' && !customUrl) {
    showStatus('Enter a custom backend URL', true);
    return;
  }

  if (currentAccount && state.dirty && !usingLocalFiles() && !confirmDiscard()) return;
  if (currentAccount) {
    clearServerDocument();
    currentAccount = null;
    accountNeedsLogin = false;
  }
  backendPreference.mode = selected;
  backendPreference.customUrl = customUrl.replace(/\/+$/, '');
  saveBackendPreference();
  updateBackendUi();
  closeBackendModal();
  showStatus('Reconnecting…');
  await reinitializeBackend();
}

async function reinitializeBackend() {
  if (state.viewMode === 'media') setViewMode(state.mobileServerMode ? 'preview' : _savedViewModeBeforePdf);
  backend = null;
  backendMode = 'none';
  workspaceReady = false;
  apiBaseUrl = '';
  backendInfo = null;
  state.fileSource = 'backend';
  updateFileActions();
  document.getElementById('file-tree').innerHTML = '';
  await detectBackend();
  updateBackendUi();
  setupMobileServerMode();
  const accountReady = await refreshAccount();
  if (backendMode === 'api' && accountReady) {
    const ready = await loadFileTree('');
    if (ready) showStatus(`Workspace ready — ${getBackendDescription()}`);
  } else if (backendMode === 'local') {
    showStatus('Standalone mode ready — choose a folder');
  }
  await renderPreview();
}

function syncPdfPathDisplays(path) {
  const name = path ? path.split('/').pop() : '—';
  const ids  = ['pdf-toword-path','pdf-toexcel-path','pdf-toppt-path','pdf-insert-base'];
  ids.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = name || '—';
  });
}

function setupPdfModal() {
  // Tab switching
  document.querySelectorAll('.pdf-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      document.querySelectorAll('.pdf-tab').forEach(t => t.classList.remove('active'));
      document.querySelectorAll('.pdf-tab-content').forEach(c => c.classList.remove('active'));
      tab.classList.add('active');
      document.getElementById('pdf-tab-' + tab.dataset.tab)?.classList.add('active');
    });
  });

  // Open/close
  document.getElementById('btn-pdf-tools').addEventListener('click', () => {
    document.getElementById('pdf-modal').classList.add('open');
    if (pdfActivePath) updatePdfInfoBar(pdfActivePath);
  });
  document.getElementById('pdf-modal-close').addEventListener('click', () =>
    document.getElementById('pdf-modal').classList.remove('open')
  );
  document.getElementById('pdf-modal').addEventListener('click', e => {
    if (e.target === document.getElementById('pdf-modal'))
      document.getElementById('pdf-modal').classList.remove('open');
  });

  // Extract
  document.getElementById('btn-pdf-extract').addEventListener('click', pdfExtract);

  // Merge
  document.getElementById('btn-pdf-merge-add').addEventListener('click', () => {
    if (pdfActivePath) addToMergeList(pdfActivePath);
    else showStatus('Select a PDF in the tree first', true);
  });
  document.getElementById('btn-pdf-merge-clear').addEventListener('click', () => {
    mergePaths.length = 0;
    document.getElementById('pdf-merge-list').innerHTML = '';
  });
  document.getElementById('btn-pdf-merge').addEventListener('click', pdfMerge);

  // Insert
  document.getElementById('btn-pdf-insert-pick').addEventListener('click', () => {
    if (pdfActivePath) {
      document.getElementById('pdf-insert-src').textContent = pdfActivePath.split('/').pop();
      document.getElementById('pdf-insert-src').dataset.path = pdfActivePath;
      showStatus('Insert source set: ' + pdfActivePath.split('/').pop());
    } else {
      showStatus('Select a PDF in the tree first', true);
    }
  });
  document.getElementById('btn-pdf-insert').addEventListener('click', pdfInsert);

  // To Word / Excel
  document.getElementById('btn-pdf-toword').addEventListener('click',  pdfToWord);
  document.getElementById('btn-pdf-toexcel').addEventListener('click', pdfToExcel);
  document.getElementById('btn-pdf-toppt').addEventListener('click', pdfToPpt);
}

// ── Merge list helpers ────────────────────────────────────────────────────────

function addToMergeList(path) {
  if (mergePaths.includes(path)) return;
  mergePaths.push(path);
  const list = document.getElementById('pdf-merge-list');
  const item = document.createElement('div');
  item.className = 'pdf-merge-item';
  item.dataset.path = path;
  const name = document.createElement('span');
  name.textContent = path.split('/').pop();
  const remove = document.createElement('button');
  remove.title = 'Remove';
  remove.textContent = '×';
  remove.addEventListener('click', () => {
    mergePaths.splice(mergePaths.indexOf(path), 1);
    item.remove();
  });
  item.append(name, remove);
  list.appendChild(item);
}

// ── PDF operations ────────────────────────────────────────────────────────────

async function pdfExtract() {
  if (!pdfActivePath) { showStatus('Select a PDF first', true); return; }
  const pages = document.getElementById('pdf-extract-pages').value.trim();
  if (!pages) { showStatus('Enter page range (e.g. 1-3, 5)', true); return; }
  if (backendMode === 'local') {
    await localPdfExtract(pdfActivePath, pages);
    return;
  }
  await _pdfApiDownload('/api/pdf/extract', { path: pdfActivePath, pages });
}

async function pdfMerge() {
  if (mergePaths.length < 2) { showStatus('Add at least 2 PDFs to merge', true); return; }
  const filename = document.getElementById('pdf-merge-filename').value.trim() || 'merged.pdf';
  if (backendMode === 'local') {
    await localPdfMerge([...mergePaths], filename);
    return;
  }
  await _pdfApiDownload('/api/pdf/merge', { paths: [...mergePaths], filename });
}

async function pdfInsert() {
  if (!pdfActivePath) { showStatus('Select base PDF in tree first', true); return; }
  const srcEl = document.getElementById('pdf-insert-src');
  const src   = srcEl.dataset.path;
  if (!src || src === pdfActivePath) {
    showStatus('Pick a different PDF as insert source', true); return;
  }
  const after = parseInt(document.getElementById('pdf-insert-after').value) || 0;
  if (backendMode === 'local') {
    await localPdfInsert(pdfActivePath, src, after);
    return;
  }
  await _pdfApiDownload('/api/pdf/insert', {
    base: pdfActivePath, insert: src, after_page: after,
  });
}

async function pdfToWord() {
  if (!pdfActivePath) { showStatus('Select a PDF first', true); return; }
  await withPdfConvertBusy('btn-pdf-toword', 'pdf-toword-status', async setStage => {
    if (usingLocalFiles() && backendMode === 'api') {
      await uploadLocalPdfToApi('/api/pdf/upload/to-word', pdfActivePath, '.docx', setStage);
      return;
    }
    if (backendMode === 'local') {
      setStage('Converting in browser...');
      await localPdfToWord(pdfActivePath);
      return;
    }
    await _pdfApiDownload('/api/pdf/to-word', { path: pdfActivePath }, setStage);
  });
}

async function pdfToExcel() {
  if (!pdfActivePath) { showStatus('Select a PDF first', true); return; }
  await withPdfConvertBusy('btn-pdf-toexcel', 'pdf-toexcel-status', async setStage => {
    if (usingLocalFiles() && backendMode === 'api') {
      await uploadLocalPdfToApi('/api/pdf/upload/to-excel', pdfActivePath, '.xlsx', setStage);
      return;
    }
    if (backendMode === 'local') {
      setStage('Converting in browser...');
      await localPdfToExcel(pdfActivePath);
      return;
    }
    await _pdfApiDownload('/api/pdf/to-excel', { path: pdfActivePath }, setStage);
  });
}

async function pdfToPpt() {
  if (!pdfActivePath) { showStatus('Select a PDF first', true); return; }
  await withPdfConvertBusy('btn-pdf-toppt', 'pdf-toppt-status', async setStage => {
    if (usingLocalFiles() && backendMode === 'api') {
      await uploadLocalPdfToApi('/api/pdf/upload/to-ppt', pdfActivePath, '.pptx', setStage);
      return;
    }
    if (backendMode === 'local') {
      showStatus('PowerPoint export needs a backend connection', true);
      return;
    }
    await _pdfApiDownload('/api/pdf/to-ppt', { path: pdfActivePath }, setStage);
  });
}

async function withPdfConvertBusy(buttonId, statusId, task) {
  const generation = documentGeneration;
  const button = document.getElementById(buttonId);
  const status = document.getElementById(statusId);
  const panel = status?.closest('.pdf-tab-content');
  if (!button || button.disabled) return;

  const originalText = button.textContent;
  const setStage = text => {
    if (generation !== documentGeneration) return;
    if (status) {
      status.textContent = text;
      status.classList.remove('hidden');
    }
    showStatus(text);
  };

  button.disabled = true;
  button.textContent = 'Working...';
  panel?.classList.add('converting');
  setStage('Preparing...');

  try {
    await task(setStage);
  } finally {
    button.disabled = false;
    button.textContent = originalText;
    panel?.classList.remove('converting');
    if (status) status.classList.add('hidden');
  }
}

function scheduleBackendConvertStage(setStage) {
  let done = false;
  const timer = setTimeout(() => {
    if (!done) setStage('Converting on backend...');
  }, 650);
  return () => {
    done = true;
    clearTimeout(timer);
  };
}

async function _pdfApiDownload(endpoint, body, setStage = showStatus) {
  const generation = documentGeneration;
  setStage('Converting on backend...');
  try {
    const resp = await fetchApi(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error(d.detail || `HTTP ${resp.status}`);
    }
    const disposition = resp.headers.get('Content-Disposition') || '';
    let fname = disposition.match(/filename="?([^";\n]+)"?/)?.[1] || 'download';
    const blob = await resp.blob();
    if (generation !== documentGeneration) return;
    _triggerDownload(blob, fname);
    showStatus('Downloaded: ' + fname);
  } catch (err) {
    if (generation === documentGeneration) {
      showStatus('Error: ' + err.message, true);
      console.error(err);
    }
  }
}

async function getPdfInfo(path) {
  if (backendMode === 'api' && !usingLocalFiles()) {
    const resp = await fetchApi('/api/pdf/info?path=' + encodeURIComponent(path));
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return resp.json();
  }

  const pdf = await _loadLocalPdf(path);
  try {
    let title = '';
    let author = '';
    try {
      const meta = await pdf.getMetadata();
      title = meta?.info?.Title || '';
      author = meta?.info?.Author || '';
    } catch { /* ignore */ }

    const file = await localFsBridge.getFile(path);
    return {
      name: file.name,
      pages: pdf.numPages,
      title,
      author,
      size_bytes: file.size,
    };
  } finally {
    await pdf.destroy();
  }
}

async function uploadLocalPdfToApi(endpoint, path, extension, setStage = showStatus) {
  const generation = documentGeneration;
  setStage('Uploading...');
  const finishStageTimer = scheduleBackendConvertStage(setStage);
  try {
    const file = await localFsBridge.getFile(path);
    const formData = new FormData();
    formData.append('file', file, file.name);
    formData.append('filename', file.name.replace(/\.pdf$/i, extension));
    const resp = await fetchApi(endpoint, {
      method: 'POST',
      body: formData,
    });
    finishStageTimer();
    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error(d.detail || `HTTP ${resp.status}`);
    }
    const disposition = resp.headers.get('Content-Disposition') || '';
    const fname = disposition.match(/filename="?([^";\n]+)"?/)?.[1] || file.name.replace(/\.pdf$/i, extension);
    const blob = await resp.blob();
    if (generation !== documentGeneration) return;
    _triggerDownload(blob, fname);
    showStatus('Downloaded: ' + fname);
  } catch (err) {
    finishStageTimer();
    if (generation === documentGeneration) {
      showStatus('Error: ' + err.message, true);
      console.error(err);
    }
  }
}

async function _loadLocalPdf(path) {
  if (typeof pdfjsLib === 'undefined') {
    throw new Error('PDF runtime not loaded');
  }
  const file = await localFsBridge.getFile(path);
  const data = await file.arrayBuffer();
  return pdfjsLib.getDocument({ data }).promise;
}

function _parsePageSpec(spec, totalPages) {
  const pages = new Set();
  for (const chunk of spec.split(',')) {
    const part = chunk.trim();
    if (!part) continue;
    const range = part.split('-').map(x => parseInt(x.trim(), 10));
    if (range.some(Number.isNaN)) throw new Error('Invalid page range');
    const start = Math.max(1, range[0]);
    const end = Math.min(totalPages, range[1] ?? range[0]);
    for (let page = Math.min(start, end); page <= Math.max(start, end); page++) {
      pages.add(page);
    }
  }
  return [...pages].sort((a, b) => a - b);
}

async function localPdfExtract(path, spec) {
  if (typeof PDFLib === 'undefined') {
    showStatus('PDF runtime not loaded', true);
    return;
  }

  showStatus('Extracting pages…');
  try {
    const srcFile = await localFsBridge.getFile(path);
    const srcBytes = await srcFile.arrayBuffer();
    const srcPdf = await PDFLib.PDFDocument.load(srcBytes);
    const pageNumbers = _parsePageSpec(spec, srcPdf.getPageCount());
    if (!pageNumbers.length) throw new Error('No pages selected');

    const outPdf = await PDFLib.PDFDocument.create();
    const copied = await outPdf.copyPages(srcPdf, pageNumbers.map(p => p - 1));
    copied.forEach(page => outPdf.addPage(page));

    const outBytes = await outPdf.save();
    _triggerDownload(new Blob([outBytes], { type: 'application/pdf' }), srcFile.name.replace(/\.pdf$/i, '_extract.pdf'));
    showStatus('Downloaded extracted PDF');
  } catch (err) {
    showStatus('Error: ' + err.message, true);
  }
}

async function localPdfMerge(paths, filename) {
  if (typeof PDFLib === 'undefined') {
    showStatus('PDF runtime not loaded', true);
    return;
  }

  showStatus('Merging PDFs…');
  try {
    const merged = await PDFLib.PDFDocument.create();
    for (const path of paths) {
      const file = await localFsBridge.getFile(path);
      const pdf = await PDFLib.PDFDocument.load(await file.arrayBuffer());
      const copied = await merged.copyPages(pdf, pdf.getPageIndices());
      copied.forEach(page => merged.addPage(page));
    }
    const outBytes = await merged.save();
    _triggerDownload(new Blob([outBytes], { type: 'application/pdf' }), filename);
    showStatus('Downloaded: ' + filename);
  } catch (err) {
    showStatus('Error: ' + err.message, true);
  }
}

async function localPdfInsert(basePath, insertPath, afterPage) {
  if (typeof PDFLib === 'undefined') {
    showStatus('PDF runtime not loaded', true);
    return;
  }

  showStatus('Inserting PDF…');
  try {
    const baseFile = await localFsBridge.getFile(basePath);
    const insertFile = await localFsBridge.getFile(insertPath);
    const basePdf = await PDFLib.PDFDocument.load(await baseFile.arrayBuffer());
    const insertPdf = await PDFLib.PDFDocument.load(await insertFile.arrayBuffer());
    const outPdf = await PDFLib.PDFDocument.create();

    const basePages = await outPdf.copyPages(basePdf, basePdf.getPageIndices());
    const insertPages = await outPdf.copyPages(insertPdf, insertPdf.getPageIndices());
    const splitIndex = Math.min(Math.max(afterPage, 0), basePages.length);

    basePages.slice(0, splitIndex).forEach(page => outPdf.addPage(page));
    insertPages.forEach(page => outPdf.addPage(page));
    basePages.slice(splitIndex).forEach(page => outPdf.addPage(page));

    const outBytes = await outPdf.save();
    const filename = baseFile.name.replace(/\.pdf$/i, '_inserted.pdf');
    _triggerDownload(new Blob([outBytes], { type: 'application/pdf' }), filename);
    showStatus('Downloaded: ' + filename);
  } catch (err) {
    showStatus('Error: ' + err.message, true);
  }
}

async function localPdfToWord(path) {
  if (typeof docx === 'undefined') {
    showStatus('Word runtime not loaded', true);
    return;
  }

  showStatus('Converting PDF to Word…');
  try {
    const pages = await _extractPdfTextPages(path);
    const file = await localFsBridge.getFile(path);
    const children = [];

    pages.forEach((pageText, index) => {
      children.push(new docx.Paragraph({
        text: `Page ${index + 1}`,
        heading: docx.HeadingLevel.HEADING_1,
      }));
      const lines = pageText.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
      if (!lines.length) {
        children.push(new docx.Paragraph(''));
      } else {
        lines.forEach(line => children.push(new docx.Paragraph(line)));
      }
    });

    const document = new docx.Document({
      sections: [{ children }],
    });
    const blob = await docx.Packer.toBlob(document);
    _triggerDownload(blob, file.name.replace(/\.pdf$/i, '.docx'));
    showStatus('Downloaded Word file');
  } catch (err) {
    showStatus('Error: ' + err.message, true);
  }
}

async function localPdfToExcel(path) {
  if (typeof XLSX === 'undefined') {
    showStatus('Excel runtime not loaded', true);
    return;
  }

  showStatus('Converting PDF to Excel…');
  try {
    const pages = await _extractPdfTextPages(path);
    const file = await localFsBridge.getFile(path);
    const wb = XLSX.utils.book_new();

    pages.forEach((pageText, index) => {
      const rows = pageText
        .split(/\r?\n/)
        .map(line => line.trim())
        .filter(Boolean)
        .map(line => [line]);
      const ws = XLSX.utils.aoa_to_sheet(rows.length ? rows : [['']]);
      XLSX.utils.book_append_sheet(wb, ws, `Page ${index + 1}`.slice(0, 31));
    });

    const out = XLSX.write(wb, { bookType: 'xlsx', type: 'array' });
    _triggerDownload(
      new Blob([out], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }),
      file.name.replace(/\.pdf$/i, '.xlsx')
    );
    showStatus('Downloaded Excel file');
  } catch (err) {
    showStatus('Error: ' + err.message, true);
  }
}

async function _extractPdfTextPages(path) {
  const pdf = await _loadLocalPdf(path);
  try {
    const pages = [];
    for (let pageNum = 1; pageNum <= pdf.numPages; pageNum++) {
      const page = await pdf.getPage(pageNum);
      const text = await page.getTextContent();
      pages.push(_joinPdfTextItems(text.items || []));
    }
    return pages;
  } finally {
    await pdf.destroy();
  }
}

function _joinPdfTextItems(items) {
  const rows = [];
  for (const item of items) {
    const value = (item.str || '').trim();
    if (!value) continue;
    const y = Math.round((item.transform?.[5] || 0) / 4) * 4;
    const last = rows[rows.length - 1];
    if (!last || Math.abs(last.y - y) > 3) {
      rows.push({ y, text: value });
    } else {
      last.text += (last.text.endsWith(' ') ? '' : ' ') + value;
    }
  }
  return rows.map(row => row.text).join('\n');
}


// ============================================================================
// PDF VIEWER  (in-pane browser-native rendering)
// ============================================================================

let _savedViewModeBeforePdf = 'split';  // restore when user leaves PDF
let pdfViewerSelection = 0;

function _openPdfViewer(path) {
  const selection = ++pdfViewerSelection;
  const generation = documentGeneration;
  const pdfBar    = document.getElementById('pdf-viewer-bar');
  const pdfIframe = document.getElementById('pdf-viewer');
  const mdIframe  = document.getElementById('preview');
  const paneTitle = document.getElementById('preview-pane-title');
  const prPane    = document.getElementById('preview-pane');
  const edPane    = document.getElementById('editor-pane');
  const fmtBar    = document.getElementById('fmt-toolbar');

  // Save current view mode so we can restore it when switching to an MD file
  if (state.viewMode === 'media') _closeMediaViewer();
  else if (state.viewMode !== 'pdf') _savedViewModeBeforePdf = state.viewMode;
  state.viewMode = 'pdf';

  // Highlight PDF view button or at least clear existing active state
  document.querySelectorAll('.view-btn').forEach(b => b.classList.remove('active'));

  // Show preview pane (where the PDF will display), hide editor
  edPane.classList.add('hidden');
  prPane.classList.remove('hidden');
  fmtBar?.classList.add('hidden');

  // Swap: hide markdown preview, show PDF viewer
  mdIframe.classList.add('hidden');
  pdfBar.classList.remove('hidden');
  pdfIframe.classList.remove('hidden');

  // Set filename in bar
  const name = logicalDisplayNames.get(path) || path.split(/[/\\]/).pop();
  document.getElementById('pdf-viewer-name').textContent = name;
  paneTitle.textContent = '📑 ' + name;

  // Point iframe at the stream endpoint
  if (usingLocalFiles()) {
    localFsBridge.getObjectUrl(path)
      .then(url => {
        if (selection !== pdfViewerSelection || generation !== documentGeneration) return;
        pdfIframe.src = url;
        showStatus('PDF: ' + name);
      })
      .catch(err => {
        if (selection === pdfViewerSelection && generation === documentGeneration) showStatus('Error: ' + err.message, true);
      });
    return;
  }

  pdfIframe.src = buildApiUrl('/api/pdf/stream?path=' + encodeURIComponent(path));
  showStatus('PDF: ' + name);
}

function _closePdfViewer() {
  pdfViewerSelection++;
  const pdfBar    = document.getElementById('pdf-viewer-bar');
  const pdfIframe = document.getElementById('pdf-viewer');
  const mdIframe  = document.getElementById('preview');
  const paneTitle = document.getElementById('preview-pane-title');

  pdfBar.classList.add('hidden');
  pdfIframe.classList.add('hidden');
  pdfIframe.src = '';
  mdIframe.classList.remove('hidden');
  paneTitle.textContent = 'Preview';
}

document.addEventListener('DOMContentLoaded', () => {
  // PDF viewer toolbar buttons
  document.getElementById('pdf-viewer-download')?.addEventListener('click', () => {
    if (pdfActivePath) {
      if (usingLocalFiles()) {
        localFsBridge.getObjectUrl(pdfActivePath).then(url => {
          const a = document.createElement('a');
          a.href = url;
          a.download = pdfActivePath.split(/[/\\]/).pop();
          a.click();
        });
        return;
      }
      downloadServerFile(pdfActivePath);
    }
  });
  document.getElementById('pdf-viewer-tools')?.addEventListener('click', () => {
    document.getElementById('pdf-modal')?.classList.add('open');
    if (pdfActivePath) updatePdfInfoBar(pdfActivePath);
  });
});

let mediaPath = null;
let mediaObjectUrl = null;
let mediaSelection = 0;
let mediaOriginalPath = null;
let mediaEnhancedPath = null;
let mediaIndexed = null;
let mediaIndexedVariant = 'original';
let pictureViewOpen = false;
let organizedViewOpen = false;
let organizedRefreshTimer = null;
let organizedViewRevision = 0;

async function showOrganizedView(folder = null, selected = null) {
  pictureViewOpen = false;
  organizedViewOpen = true;
  const revision = ++organizedViewRevision;
  clearTimeout(organizedRefreshTimer);
  try {
    const [response, statusResponse] = await Promise.all([
      fetchApi('/api/organized'), fetchApi('/api/organized/status'),
    ]);
    if (!response.ok || !statusResponse.ok) throw new Error('Organized files are unavailable');
    const entries = await response.json();
    const problems = await statusResponse.json();
    if (!organizedViewOpen || revision !== organizedViewRevision) return;
    elFileTree.innerHTML = '';
    document.getElementById('workspace-location').textContent = folder ? `Organized / ${folder}` : 'Organized';
    const back = makeTreeItem(selected ? '← Category' : folder ? '← Organized' : '← Workspace', '', true);
    back.addEventListener('click', () => selected ? showOrganizedView(folder) : folder ? showOrganizedView() : loadFileTree(state.treeDir));
    elFileTree.appendChild(back);
    if (selected) {
      for (const path of selected.paths) {
        const item = makeTreeItem(path, path, false);
        item.addEventListener('click', () => openOrganizedFile(path, selected));
        elFileTree.appendChild(item);
      }
    } else if (folder) {
      for (const entry of entries.filter(item => item.folder === folder)) {
        const item = makeTreeItem(entry.name + (entry.paths.length > 1 ? ` (${entry.paths.length} copies)` : ''), entry.paths[0], entry.paths.length > 1);
        item.addEventListener('click', () => entry.paths.length > 1 ? showOrganizedView(folder, entry) : openOrganizedFile(entry.paths[0], entry));
        elFileTree.appendChild(item);
      }
    } else {
      for (const group of [...new Set(entries.map(item => item.folder))]) {
        const item = makeTreeItem('📁 ' + group, '', true);
        item.addEventListener('click', () => showOrganizedView(group));
        elFileTree.appendChild(item);
      }
      for (const problem of problems) {
        const item = makeTreeItem(`${problem.path}: ${problem.status}${problem.error ? ' — ' + problem.error : ''}`, problem.path, false);
        item.addEventListener('click', () => openOrganizedFile(problem.path));
        elFileTree.appendChild(item);
      }
      if (!entries.length && !problems.length) {
        const empty = document.createElement('div');
        empty.className = 'file-empty';
        empty.textContent = 'No organized files yet';
        elFileTree.appendChild(empty);
      }
    }
    const refreshDelay = problems.some(problem => problem.status === 'pending') ? 4000 : 15000;
    organizedRefreshTimer = setTimeout(() => {
      if (organizedViewOpen && revision === organizedViewRevision) showOrganizedView(folder, selected);
    }, refreshDelay);
  } catch (err) {
    showStatus('Could not load organized files: ' + err.message, true);
  }
}

function openOrganizedFile(path, entry = null) {
  const extension = path.split('.').pop().toLowerCase();
  if (entry?.picture_id && IMAGE_EXTS.has(extension)) {
    openIndexedPicture({ id: entry.picture_id, name: entry.name, folder: entry.folder, source: path, enhanced: true });
  } else if (IMAGE_EXTS.has(extension) || VIDEO_EXTS.has(extension)) {
    openMediaViewer(path, VIDEO_EXTS.has(extension));
  } else if (extension === 'pdf') {
    selectPdf(path);
  } else if (extension === 'md') {
    openFile(path);
  } else {
    downloadServerFile(path);
  }
}

async function openMediaViewer(path, isVideo, indexed = null) {
  if (state.viewMode === 'pdf') _closePdfViewer();
  else if (state.viewMode !== 'media') _savedViewModeBeforePdf = state.viewMode;
  _closeMediaViewer();
  const selection = ++mediaSelection;
  const generation = documentGeneration;
  const local = usingLocalFiles();
  const name = path.split(/[/\\]/).pop();
  mediaPath = path;
  mediaOriginalPath = path;
  const imageExt = name.split('.').pop().toLowerCase();
  const canEnhance = !local && !isVideo && ['jpg', 'jpeg', 'png', 'webp'].includes(imageExt)
    && Boolean(backendInfo?.features?.image_enhancement);
  document.getElementById('media-viewer-enhance').classList.toggle('hidden', !canEnhance);
  document.getElementById('media-viewer-organize').classList.toggle('hidden',
    !canEnhance || !backendInfo?.features?.picture_organization);
  state.viewMode = 'media';
  document.querySelectorAll('.view-btn').forEach(button => button.classList.remove('active'));
  document.getElementById('editor-pane').classList.add('hidden');
  document.getElementById('preview-pane').classList.remove('hidden');
  document.getElementById('preview').classList.add('hidden');
  document.getElementById('preview-pane-title').textContent = 'File preview';
  document.getElementById('media-viewer-name').textContent = name;
  document.getElementById('media-viewer').classList.remove('hidden');
  showMobilePreview();
  highlightActiveFile(path);

  const media = document.getElementById(isVideo ? 'media-video' : 'media-image');
  media.classList.remove('hidden');
  if (!isVideo) media.alt = name;
  const error = document.getElementById('media-error');
  media.onerror = () => {
    if (selection !== mediaSelection) return;
    error.textContent = 'Preview unavailable. This file may be unsupported by your browser, or could not be loaded. You can download it instead.';
    error.classList.remove('hidden');
    showStatus('Could not preview: ' + name, true);
  };
  try {
    if (local) {
      const file = await localFsBridge.getFile(path);
      if (selection !== mediaSelection || generation !== documentGeneration) return;
      mediaObjectUrl = URL.createObjectURL(file);
      media.src = mediaObjectUrl;
    } else if (indexed) {
      media.src = buildApiUrl(`/api/pictures/${indexed.id}/original`);
    } else {
      media.src = buildApiUrl('/api/file/preview?path=' + encodeURIComponent(path));
    }
    showStatus('Preview: ' + name);
  } catch (err) {
    if (selection === mediaSelection && generation === documentGeneration) {
      error.textContent = 'Could not open this file: ' + err.message;
      error.classList.remove('hidden');
      showStatus('Could not preview: ' + name, true);
    }
  }
}

function _closeMediaViewer() {
  mediaSelection++;
  mediaPath = null;
  mediaOriginalPath = null;
  mediaEnhancedPath = null;
  mediaIndexed = null;
  document.getElementById('media-viewer-enhance').classList.add('hidden');
  document.getElementById('media-viewer-organize').classList.add('hidden');
  document.getElementById('media-viewer-compare').classList.add('hidden');
  document.getElementById('media-viewer-label').classList.add('hidden');
  const image = document.getElementById('media-image');
  const video = document.getElementById('media-video');
  image.onerror = video.onerror = null;
  video.pause();
  for (const media of [image, video]) {
    media.removeAttribute('src');
    media.classList.add('hidden');
  }
  video.load();
  if (mediaObjectUrl) URL.revokeObjectURL(mediaObjectUrl);
  mediaObjectUrl = null;
  document.getElementById('media-viewer').classList.add('hidden');
  document.getElementById('media-error').classList.add('hidden');
  document.getElementById('preview').classList.remove('hidden');
  document.getElementById('preview-pane-title').textContent = 'Preview';
}

async function showPictureView(folder = null) {
  organizedViewOpen = false;
  clearTimeout(organizedRefreshTimer);
  pictureViewOpen = true;
  try {
    const [viewResponse, jobsResponse] = await Promise.all([
      fetchApi('/api/pictures/view'), fetchApi('/api/pictures/jobs'),
    ]);
    if (!viewResponse.ok || !jobsResponse.ok) throw new Error('Pictures are unavailable');
    const entries = await viewResponse.json();
    const jobs = await jobsResponse.json();
    if (!pictureViewOpen) return;
    elFileTree.innerHTML = '';
    document.getElementById('workspace-location').textContent = folder ? `Pictures / ${folder}` : 'Pictures';
    const back = makeTreeItem(folder ? '← Pictures' : '← Workspace', '', true);
    back.addEventListener('click', () => folder ? showPictureView() : loadFileTree(state.treeDir));
    elFileTree.appendChild(back);
    if (folder) {
      for (const entry of entries.filter(item => item.folder === folder)) {
        const item = makeTreeItem('🖼 ' + entry.name, entry.id, false);
        item.addEventListener('click', () => openIndexedPicture(entry));
        elFileTree.appendChild(item);
      }
    } else {
      for (const group of [...new Set(entries.map(item => item.folder))]) {
        const item = makeTreeItem('📁 ' + group, '', true);
        item.addEventListener('click', () => showPictureView(group));
        elFileTree.appendChild(item);
      }
      for (const job of jobs.filter(item => item.status !== 'complete')) {
        const item = makeTreeItem(`${job.source}: ${job.status}${job.error ? ' — ' + job.error : ''}`, job.id, false);
        item.addEventListener('click', () => openIndexedPicture({
          id: job.id, name: job.source.split(/[/\\]/).pop(), source: job.source, enhanced: Boolean(job.enhanced),
        }));
        elFileTree.appendChild(item);
      }
      if (!entries.length && !jobs.length) {
        const empty = document.createElement('div');
        empty.className = 'file-empty';
        empty.textContent = 'No organized pictures';
        elFileTree.appendChild(empty);
      }
    }
  } catch (err) {
    if (pictureViewOpen) showStatus('Could not load pictures: ' + err.message, true);
  }
}

async function openIndexedPicture(entry) {
  await openMediaViewer(entry.source, false, entry);
  mediaIndexed = entry;
  mediaIndexedVariant = 'original';
  document.getElementById('media-viewer-organize').classList.add('hidden');
  document.getElementById('media-viewer-enhance').classList.add('hidden');
  document.getElementById('media-viewer-name').textContent = entry.name;
  document.getElementById('media-viewer-label').classList.toggle('hidden', !entry.folder);
  document.getElementById('media-image').src = buildApiUrl(`/api/pictures/${entry.id}/original`);
  document.getElementById('media-error').classList.add('hidden');
  const compare = document.getElementById('media-viewer-compare');
  compare.textContent = 'Show enhanced';
  compare.classList.toggle('hidden', !entry.enhanced);
}

async function pollPictureJob(id) {
  try {
    const response = await fetchApi(`/api/pictures/jobs/${id}`);
    if (!response.ok) throw new Error('Job unavailable');
    const job = await response.json();
    if (job.status === 'queued' || job.status === 'running') {
      setTimeout(() => pollPictureJob(id), 2000);
    } else {
      showStatus(job.status === 'complete' ? 'Picture organized' : job.error, job.status !== 'complete');
    }
    if (pictureViewOpen) await showPictureView();
  } catch (err) {
    showStatus('Picture job: ' + err.message, true);
  }
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('btn-organized-view').addEventListener('click', () => {
    state.mediaFilter = 'all';
    loadFileTree('');
  });
  document.getElementById('btn-picture-view').addEventListener('click', () => {
    state.mediaFilter = 'image';
    loadFileTree('');
  });
  document.getElementById('btn-video-view').addEventListener('click', () => {
    state.mediaFilter = 'video';
    loadFileTree('');
  });
  document.getElementById('media-viewer-label').addEventListener('click', () => {
    if (!mediaIndexed) return;
    document.getElementById('picture-label-name').value = mediaIndexed.name;
    document.getElementById('picture-label-folder').value = mediaIndexed.folder;
    document.getElementById('picture-label-error').textContent = '';
    document.getElementById('picture-label-modal').classList.add('open');
    document.getElementById('picture-label-name').focus();
  });
  document.getElementById('picture-label-cancel').addEventListener('click', () => {
    document.getElementById('picture-label-modal').classList.remove('open');
  });
  document.getElementById('picture-label-form').addEventListener('submit', async event => {
    event.preventDefault();
    const entry = mediaIndexed;
    if (!entry) return;
    const name = document.getElementById('picture-label-name').value.trim();
    const folder = document.getElementById('picture-label-folder').value.trim();
    try {
      const response = await fetchApi(`/api/pictures/${entry.id}/label`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, folder }),
      });
      if (!response.ok) throw new Error((await response.json()).detail || 'Could not save labels');
      const saved = await response.json();
      entry.name = saved.name;
      entry.folder = saved.folder;
      document.getElementById('media-viewer-name').textContent = saved.name;
      document.getElementById('picture-label-modal').classList.remove('open');
      if (pictureViewOpen) await showPictureView();
      if (organizedViewOpen) await showOrganizedView();
      showStatus('Picture labels saved');
    } catch (err) {
      document.getElementById('picture-label-error').textContent = err.message;
    }
  });
  document.getElementById('media-viewer-organize').addEventListener('click', async event => {
    const button = event.currentTarget;
    if (!mediaOriginalPath) return;
    button.disabled = true;
    try {
      const response = await fetchApi('/api/pictures/jobs', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: mediaOriginalPath, enhance: true }),
      });
      if (!response.ok) throw new Error((await response.json()).detail || 'Could not start job');
      const job = await response.json();
      showStatus('Picture queued for organization');
      pollPictureJob(job.id);
    } catch (err) {
      showStatus('Could not organize picture: ' + err.message, true);
    } finally {
      button.disabled = false;
    }
  });
  document.getElementById('media-viewer-enhance').addEventListener('click', async event => {
    const button = event.currentTarget;
    const path = mediaOriginalPath;
    const selection = mediaSelection;
    if (!path) return;
    button.disabled = true;
    try {
      const response = await fetchApi('/api/image/enhance', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      if (!response.ok) throw new Error((await response.json()).detail || 'Enhancement failed');
      const result = await response.json();
      await assignLogicalSource(result.path, state.treeDir || null);
      await loadFileTree(state.treeDir);
      if (selection !== mediaSelection || path !== mediaOriginalPath) return;
      mediaEnhancedPath = result.path;
      mediaPath = result.path;
      document.getElementById('media-image').src = buildApiUrl('/api/file/preview?path=' + encodeURIComponent(mediaPath));
      document.getElementById('media-viewer-name').textContent = mediaPath.split(/[/\\]/).pop();
      const compare = document.getElementById('media-viewer-compare');
      compare.textContent = 'Show original';
      compare.classList.remove('hidden');
      showStatus('Enhanced image saved');
    } catch (err) {
      if (selection === mediaSelection) showStatus('Enhancement failed: ' + err.message, true);
    } finally {
      button.disabled = false;
    }
  });
  document.getElementById('media-viewer-compare').addEventListener('click', event => {
    if (mediaIndexed) {
      mediaIndexedVariant = mediaIndexedVariant === 'original' ? 'enhanced' : 'original';
      document.getElementById('media-image').src = buildApiUrl(`/api/pictures/${mediaIndexed.id}/${mediaIndexedVariant}`);
      event.currentTarget.textContent = mediaIndexedVariant === 'original' ? 'Show enhanced' : 'Show original';
      return;
    }
    if (!mediaOriginalPath || !mediaEnhancedPath) return;
    mediaPath = mediaPath === mediaOriginalPath ? mediaEnhancedPath : mediaOriginalPath;
    document.getElementById('media-image').src = buildApiUrl('/api/file/preview?path=' + encodeURIComponent(mediaPath));
    document.getElementById('media-viewer-name').textContent = mediaPath.split(/[/\\]/).pop();
    event.currentTarget.textContent = mediaPath === mediaOriginalPath ? 'Show enhanced' : 'Show original';
  });
  document.getElementById('media-viewer-close').addEventListener('click', () => {
    setViewMode(state.mobileServerMode ? 'preview' : _savedViewModeBeforePdf);
  });
  document.getElementById('media-viewer-download').addEventListener('click', async () => {
    if (mediaIndexed) {
      try {
        const response = await fetchApi(`/api/pictures/${mediaIndexed.id}/${mediaIndexedVariant}`);
        if (!response.ok) throw new Error('Download unavailable');
        const ext = mediaIndexedVariant === 'enhanced' ? 'png' : mediaIndexed.source.split('.').pop();
        _triggerDownload(await response.blob(), `${mediaIndexed.name}.${ext}`);
      } catch (err) {
        showStatus('Download failed: ' + err.message, true);
      }
      return;
    }
    const path = mediaPath;
    if (!path) return;
    if (!usingLocalFiles()) {
      await downloadServerFile(path);
      return;
    }
    const generation = documentGeneration;
    try {
      const file = await localFsBridge.getFile(path);
      if (generation === documentGeneration && path === mediaPath) _triggerDownload(file, file.name);
    } catch (err) {
      showStatus('Download failed: ' + err.message, true);
    }
  });
});


// ============================================================================
// WYSIWYG MODE
// ============================================================================

let _turndown = null;

function _getTurndown() {
  if (_turndown) return _turndown;
  if (typeof TurndownService === 'undefined') return null;
  _turndown = new TurndownService({
    headingStyle:   'atx',
    bulletListMarker: '-',
    codeBlockStyle: 'fenced',
    emDelimiter:    '_',
    strongDelimiter: '**',
  });
  _turndown.use(turndownPluginGfm.gfm);
  // Preserve <br> as two spaces + newline
  _turndown.addRule('lineBreak', {
    filter: 'br',
    replacement: () => '  \n',
  });
  return _turndown;
}

/** Render current state.content into the WYSIWYG div. */
function _syncWysiwygFromState(force = false) {
  const el = document.getElementById('wysiwyg-editor');
  if (!el) return;
  // Only refresh if not actively focused (avoids cursor-jump while typing)
  if (!force && document.activeElement === el) return;
  el.innerHTML = DOMPurify.sanitize(marked.parse(state.content || ''), { USE_PROFILES: { html: true } });
}

/** Convert WYSIWYG div innerHTML back to Markdown and update state. */
function _syncStateFromWysiwyg() {
  const el = document.getElementById('wysiwyg-editor');
  if (!el) return;
  const td = _getTurndown();
  if (!td) return;
  const md = td.turndown(el.innerHTML || '');
  state.content    = md;
  elEditor.value   = md;
  updateWordCount();
}

function _onWysiwygInput() {
  _syncStateFromWysiwyg();
  setDirty(true);
}

document.addEventListener('DOMContentLoaded', () => {
  const el = document.getElementById('wysiwyg-editor');
  if (!el) return;

  el.addEventListener('input', _onWysiwygInput);

  // Ctrl+B / Ctrl+I in WYSIWYG: use execCommand for native rich-text
  el.addEventListener('keydown', e => {
    if (e.ctrlKey || e.metaKey) {
      if (e.key === 'b') { e.preventDefault(); document.execCommand('bold'); }
      if (e.key === 'i') { e.preventDefault(); document.execCommand('italic'); }
    }
  });
});

// Extend applyFormat to work in WYSIWYG mode via execCommand
const _origApplyFormat = applyFormat;
window.applyFormat = function(action) {
  if (state.viewMode !== 'wysiwyg') { _origApplyFormat(action); return; }
  const el = document.getElementById('wysiwyg-editor');
  el?.focus();
  let command;
  let value = null;
  switch (action) {
    case 'bold': command = 'bold'; break;
    case 'italic': command = 'italic'; break;
    case 'strike': command = 'strikeThrough'; break;
    case 'ul': command = 'insertUnorderedList'; break;
    case 'ol': command = 'insertOrderedList'; break;
    case 'h1': case 'h2': case 'h3':
      command = 'formatBlock'; value = action; break;
    case 'quote': command = 'formatBlock'; value = 'blockquote'; break;
    case 'hr': command = 'insertHorizontalRule'; break;
    case 'link':
      if (window.getSelection()?.toString()) {
        command = 'createLink'; value = 'url';
      } else {
        command = 'insertHTML'; value = '<a href="url">link text</a>';
      }
      break;
    case 'image': command = 'insertHTML'; value = '<img src="url" alt="alt text">'; break;
    case 'table':
      command = 'insertHTML';
      value = '<table><thead><tr><th>Column 1</th><th>Column 2</th><th>Column 3</th></tr></thead><tbody><tr><td>Cell</td><td>Cell</td><td>Cell</td></tr></tbody></table>';
      break;
    case 'code': case 'codeblock': {
      const code = document.createElement('code');
      code.textContent = window.getSelection()?.toString() || (action === 'code' ? 'code' : 'code here');
      command = 'insertHTML';
      value = action === 'code' ? code.outerHTML : `<pre>${code.outerHTML}</pre>`;
      break;
    }
    default: return;
  }
  if (document.execCommand(command, false, value)) {
    _onWysiwygInput();
  } else {
    showStatus('Formatting is not supported here', true);
  }
};
