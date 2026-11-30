import json
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path


STATIC = Path(__file__).resolve().parents[1] / "src/pymd_editor/server/static"
CHROME = shutil.which("google-chrome") or shutil.which("chromium")


class PreviewParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sandbox = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "iframe" and attributes.get("id") == "preview":
            self.sandbox = attributes.get("sandbox")


class BackendConnectionTest(unittest.TestCase):
    def test_auto_uses_same_origin_then_cloud_and_reports_insecure_accounts(self):
        source = (STATIC / "app.js").read_text(encoding="utf-8")
        candidates = re.search(r"function getPreferredApiCandidates\(\) \{.*?\n\}", source, re.DOTALL)
        transport = re.search(r"function accountTransportIssue\(baseUrl, info\) \{.*?\n\}", source, re.DOTALL)
        self.assertIsNotNone(candidates)
        self.assertIsNotNone(transport)
        assert candidates and transport
        script = f"""const DEFAULT_LOCAL_API = 'http://127.0.0.1:8765';
const RUNTIME_CONFIG = {{officialCloudUrl: 'https://dataflowxx.dpdns.org'}};
const backendPreference = {{mode: 'auto', customUrl: ''}};
const window = {{location: {{origin: 'https://demo.example'}}}};
{candidates.group(0)}
{transport.group(0)}
const result = {{
  candidates: getPreferredApiCandidates(),
  insecure: accountTransportIssue('http://10.0.0.206:8080', {{
    features: {{user_accounts: true}},
    public_base_url: 'https://dataflowxx.dpdns.org',
  }}),
  secure: accountTransportIssue('https://dataflowxx.dpdns.org', {{
    features: {{user_accounts: true}}, public_base_url: '',
  }}),
}};
console.log(JSON.stringify(result));"""
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        values = json.loads(result.stdout)
        self.assertEqual(values["candidates"], [
            "https://demo.example",
            "https://dataflowxx.dpdns.org",
            "http://127.0.0.1:8765",
        ])
        self.assertIn("requires HTTPS", values["insecure"])
        self.assertEqual(values["secure"], "")

    def test_connection_details_are_in_backend_dialog(self):
        markup = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="backend-status-detail"', markup)
        source = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("Workspace ready —", source)
        self.assertIn("workspaceReady && backendMode === 'api'", source)

    def test_my_files_uses_logical_folder_actions(self):
        markup = (STATIC / "index.html").read_text(encoding="utf-8")
        source = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertNotIn('id="btn-new-folder"', markup)
        self.assertNotIn('id="btn-new-file"', markup)
        self.assertIn('id="workspace-actions"', markup)
        self.assertIn('id="ctx-new-subfolder"', markup)
        self.assertIn('id="ctx-move"', markup)
        self.assertIn("`/api/logical${qs ? `?${qs}` : ''}`", source)
        self.assertIn("Remove from view", source)
        self.assertIn("No uploaded file will be deleted", source)
        self.assertIn('id="btn-organized-view"', markup)
        self.assertIn('id="btn-picture-view"', markup)
        self.assertIn('id="btn-video-view"', markup)
        self.assertIn("document.getElementById('btn-organized-view').classList.toggle('hidden', !canOrganize)", source)
        self.assertIn("document.getElementById('btn-picture-view').classList.toggle('hidden', !logicalServer)", source)
        self.assertIn("document.getElementById('btn-video-view').classList.toggle('hidden', !logicalServer)", source)
        self.assertIn("backendInfo?.features?.logical_view === true", source)


@unittest.skipUnless(CHROME, "Chrome or Chromium is needed for the browser print test")
class BrowserPrintTest(unittest.TestCase):
    def test_preview_can_print_without_access_to_parent(self):
        parser = PreviewParser()
        parser.feed((STATIC / "index.html").read_text(encoding="utf-8"))
        self.assertIsNotNone(parser.sandbox)
        assert parser.sandbox is not None
        source = (STATIC / "app.js").read_text(encoding="utf-8")
        match = re.search(r"const PREVIEW_BRIDGE = `(.*?)`;", source, re.DOTALL)
        self.assertIsNotNone(match)
        assert match is not None
        assert CHROME is not None
        bridge = match.group(1).replace(r"<\/script>", "</script>")
        child = bridge + """<script>
        try { parent.__escaped = true; }
        catch (e) { parent.postMessage('isolated', '*'); }
        window.addEventListener('beforeprint', () => parent.postMessage('printed', '*'));
        </script>"""
        child_json = json.dumps(child).replace("<", r"\u003c")
        html = f"""<!doctype html><iframe id="preview" sandbox="{parser.sandbox}"></iframe>
        <script>
        window.addEventListener('message', e => {{
          if (e.data === 'printed') document.body.dataset.printed = 'yes';
          if (e.data === 'isolated') document.body.dataset.isolated = 'yes';
        }});
        const frame = document.querySelector('#preview');
        frame.addEventListener('load', () => frame.contentWindow.postMessage({{type: 'filespan:print'}}, '*'));
        frame.srcdoc = {child_json};
        </script>"""
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "print.html"
            page.write_text(html, encoding="utf-8")
            result = subprocess.run(
                [CHROME, "--headless", "--no-sandbox", "--disable-gpu",
                 "--disable-dev-shm-usage", "--disable-background-networking",
                 "--user-data-dir=" + str(Path(tmp) / "profile"),
                 "--virtual-time-budget=3000", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, timeout=30, check=True,
            )
        self.assertIn('data-printed="yes"', result.stdout)
        self.assertIn('data-isolated="yes"', result.stdout)
        self.assertNotIn("Ignored call to 'print()'", result.stderr)


@unittest.skipUnless(CHROME, "Chrome or Chromium is needed for the browser layout test")
class BrowserLayoutTest(unittest.TestCase):
   def test_sidebar_can_be_resized_with_keyboard_and_is_hidden_on_mobile(self):
       source = (STATIC / "app.js").read_text(encoding="utf-8")
       resize = re.search(r"function setupSidebarResize\(\) \{.*?\n\}", source, re.DOTALL)
       markup = re.search(
           r'<div id="sidebar-resizer".*?</div>',
           (STATIC / "index.html").read_text(encoding="utf-8"), re.DOTALL,
       )
       self.assertIsNotNone(resize)
       self.assertIsNotNone(markup)
       assert resize is not None and markup is not None and CHROME is not None
       css = (STATIC / "style.css").read_text(encoding="utf-8")
       html = f"""<!doctype html><style>{css}</style>
       <div class="main-layout"><aside class="sidebar" id="file-browser"></aside>
       {markup.group()}<div class="editor-pane"></div></div>
       <script>{resize.group()}
       setupSidebarResize();
       const sidebar = document.querySelector('#file-browser');
       const divider = document.querySelector('#sidebar-resizer');
       const width = () => sidebar.getBoundingClientRect().width;
       const key = value => divider.dispatchEvent(new KeyboardEvent('keydown', {{key:value, bubbles:true}}));
       const initial = width();
       key('Home');
       const minimum = width();
       key('End');
       const maximum = width();
       key('ArrowLeft');
       const afterArrow = width();
       document.body.dataset.defaultWide = initial > innerWidth * 0.4 ? 'yes' : 'no';
       document.body.dataset.resized = minimum === 240 && maximum > initial &&
         Math.abs(afterArrow - (maximum - 20)) < 1 &&
         Number(divider.getAttribute('aria-valuenow')) === Math.round(afterArrow) ? 'yes' : 'no';
       document.body.classList.add('mobile-server-mode');
       document.body.dataset.mobileHidden = getComputedStyle(divider).display === 'none' ? 'yes' : 'no';
       </script>"""
       with tempfile.TemporaryDirectory() as tmp:
           page = Path(tmp) / "layout.html"
           page.write_text(html, encoding="utf-8")
           result = subprocess.run(
               [CHROME, "--headless", "--no-sandbox", "--disable-gpu",
                "--disable-dev-shm-usage", "--disable-background-networking",
                "--user-data-dir=" + str(Path(tmp) / "profile"),
                "--window-size=1280,800", "--virtual-time-budget=3000",
                "--dump-dom", page.as_uri()],
               capture_output=True, text=True, timeout=30, check=True,
           )
       self.assertIn('data-default-wide="yes"', result.stdout)
       self.assertIn('data-resized="yes"', result.stdout)
       self.assertIn('data-mobile-hidden="yes"', result.stdout)


if __name__ == "__main__":
    unittest.main()
