import http.client
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from pymd_editor.server import api
from pymd_editor.server.accounts import AccountStore


class AccountIsolationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.previous = api.BASE_DIR, api.ACCOUNTS_REQUIRED, api.ACCOUNT_STORE
        api.BASE_DIR = Path(self.tmp.name)
        api.ACCOUNTS_REQUIRED = True
        api.ACCOUNT_STORE = AccountStore(api.BASE_DIR)
        self.alice = TestClient(api.app, base_url="http://localhost", headers={"X-FileSpan-Request": "1"})
        self.bob = TestClient(api.app, base_url="http://localhost", headers={"X-FileSpan-Request": "1"})

    def tearDown(self):
        self.alice.close()
        self.bob.close()
        api.BASE_DIR, api.ACCOUNTS_REQUIRED, api.ACCOUNT_STORE = self.previous
        self.tmp.cleanup()

    def register(self, client, email):
        response = client.post("/api/account/register", json={"email": email, "password": "long enough password"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def make_mpo(self):
        Image.init()
        if "MPO" not in Image.SAVE_ALL:
            self.skipTest("Pillow cannot generate an MPO test image")
        data = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(
            data, format="MPO", save_all=True, append_images=[Image.new("RGB", (8, 8), "blue")]
        )
        return data.getvalue()

    def test_accounts_isolate_files_and_sync_even_for_matching_short_names(self):
        self.assertEqual(self.alice.get("/api/files").status_code, 401)
        alice = self.register(self.alice, "same@example.com")
        bob = self.register(self.bob, "same@other.example")
        self.assertEqual(alice["display_name"], bob["display_name"])
        self.assertFalse(alice["email_verified"])

        for client, text in ((self.alice, "Alice content"), (self.bob, "Bob content")):
            response = client.post("/api/file", json={"path": "notes.md", "content": text})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(client.get("/api/file", params={"path": "notes.md"}).json()["content"], text)
            manifest = client.post("/api/workspaces/sync/manifest", json={
                "workspace_id": "shared-name", "client_id": text, "files": []
            })
            self.assertEqual(manifest.status_code, 200, manifest.text)

        self.assertEqual(self.alice.get("/api/workspaces/sync/manifest", params={"workspace_id": "shared-name"}).json()["client_id"], "Alice content")
        self.assertEqual(self.bob.get("/api/workspaces/sync/manifest", params={"workspace_id": "shared-name"}).json()["client_id"], "Bob content")
        self.assertEqual(self.alice.get("/api/workspaces/sync/manifest", params={"workspace_id": ".."}).status_code, 400)
        self.assertEqual(self.alice.get("/api/file", params={"path": "../notes.md"}).status_code, 403)
        store = api.ACCOUNT_STORE
        assert store is not None
        bob_user = store.session_user(self.bob.cookies.get("filespan_session") or "")
        assert bob_user is not None
        bob_file = store.workspace(bob_user[0]) / "notes.md"
        self.assertEqual(self.alice.get("/api/file", params={"path": str(bob_file)}).status_code, 403)
        alice_user = store.session_user(self.alice.cookies.get("filespan_session") or "")
        assert alice_user is not None
        (store.workspace(alice_user[0]) / "escape.md").symlink_to(bob_file)
        self.assertEqual(self.alice.get("/api/file", params={"path": "escape.md"}).status_code, 403)
        upload = self.alice.post("/api/files/upload", files={"files": ("private.pdf", b"%PDF-1.4\n", "application/pdf")})
        self.assertEqual(upload.status_code, 200, upload.text)
        self.assertEqual(self.bob.get("/api/file/download", params={"path": "private.pdf"}).status_code, 404)
        self.assertEqual(self.alice.get("/api/file/download", params={"path": "private.pdf"}).content, b"%PDF-1.4\n")

        def read(pair):
            client, expected = pair
            for _ in range(10):
                self.assertEqual(client.get("/api/file", params={"path": "notes.md"}).json()["content"], expected)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(read, [(self.alice, "Alice content"), (self.bob, "Bob content")]))

    def test_login_logout_and_csrf_header(self):
        self.register(self.alice, "alice@example.com")
        self.assertEqual(self.alice.post("/api/account/logout").status_code, 200)
        self.assertEqual(self.alice.get("/api/files").status_code, 401)
        self.assertEqual(self.alice.post("/api/account/login", json={"email": "alice@example.com", "password": "incorrect password"}).status_code, 401)
        self.assertEqual(self.alice.post("/api/account/login", json={"email": "ALICE@example.com", "password": "long enough password"}).status_code, 200)
        self.assertEqual(self.alice.get("/api/account/me").json()["display_name"], "alice")
        api.ACCOUNT_STORE = AccountStore(api.BASE_DIR)
        self.assertEqual(self.alice.get("/api/account/me").status_code, 200)
        response = self.alice.post("/api/file", headers={"X-FileSpan-Request": ""}, json={"path": "x.md", "content": "x"})
        self.assertEqual(response.status_code, 403)
        with TestClient(api.app, base_url="http://example.test", headers={"X-FileSpan-Request": "1"}) as remote:
            response = remote.post("/api/account/login", json={"email": "alice@example.com", "password": "long enough password"})
            self.assertEqual(response.status_code, 400)

    def test_media_upload_list_download_and_account_isolation(self):
        self.register(self.alice, "alice@example.com")
        self.register(self.bob, "bob@example.com")
        files = [
            ("IMG_001.HEIC", b"photo bytes"), ("picture.jpg", b"jpeg bytes"),
            ("clip.MOV", b"video bytes"), ("clip.mp4", b"mp4 bytes"),
        ]
        for name, content in files:
            response = self.alice.post("/api/files/upload", files={"files": (name, content)})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self.alice.get("/api/file/download", params={"path": name}).content, content)
            self.assertEqual(self.bob.get("/api/file/download", params={"path": name}).status_code, 404)
            preview = self.alice.get("/api/file/preview", params={"path": name})
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview.content, content)
            self.assertTrue(preview.headers["content-disposition"].startswith("inline"))
            self.assertEqual(preview.headers["x-content-type-options"], "nosniff")
            self.assertEqual(self.bob.get("/api/file/preview", params={"path": name}).status_code, 404)
        partial = self.alice.get("/api/file/preview", params={"path": "clip.mp4"}, headers={"Range": "bytes=0-2"})
        self.assertEqual(partial.status_code, 206)
        self.assertEqual(partial.content, b"mp4")
        self.assertEqual(self.alice.get("/api/file/preview", params={"path": "../picture.jpg"}).status_code, 403)
        self.alice.post("/api/file", json={"path": "notes.md", "content": "private"})
        self.assertEqual(self.alice.get("/api/file/preview", params={"path": "notes.md"}).status_code, 400)
        listing = self.alice.get("/api/files", params={"types": "heic,jpg,mov,mp4"}).json()
        self.assertEqual({item["name"] for item in listing["files"]}, {name for name, _ in files})
        rejected = self.alice.post("/api/files/upload", files={"files": ("unsafe.exe", b"not media")})
        self.assertEqual(rejected.status_code, 400)

    def test_image_enhancement_preserves_source_and_account_isolation(self):
        self.register(self.alice, "alice@example.com")
        self.register(self.bob, "bob@example.com")
        source = io.BytesIO()
        test_image = Image.new("RGB", (12, 12), (64, 80, 96))
        for column in range(6, 12):
            for row in range(12):
                test_image.putpixel((column, row), (128, 160, 192))
        test_image.save(source, format="PNG")
        original = source.getvalue()
        self.assertEqual(self.alice.post("/api/files/upload", files={"files": ("photo.png", original)}).status_code, 200)
        response = self.alice.post("/api/image/enhance", json={"path": "photo.png"})
        self.assertEqual(response.status_code, 200, response.text)
        result_path = response.json()["path"]
        self.assertNotEqual(result_path, "photo.png")
        self.assertEqual(self.alice.get("/api/file/download", params={"path": "photo.png"}).content, original)
        enhanced = self.alice.get("/api/file/preview", params={"path": result_path})
        self.assertEqual(enhanced.status_code, 200)
        with Image.open(io.BytesIO(enhanced.content)) as image:
            self.assertEqual(image.size, (12, 12))
            self.assertNotEqual(image.convert("RGB").getpixel((0, 0)), test_image.getpixel((0, 0)))
        self.assertEqual(self.bob.get("/api/file/preview", params={"path": result_path}).status_code, 404)
        self.assertEqual(self.bob.post("/api/image/enhance", json={"path": "photo.png"}).status_code, 404)
        self.assertEqual(self.alice.post("/api/image/enhance", json={"path": "../photo.png"}).status_code, 403)
        self.assertEqual(self.alice.post("/api/image/enhance", json={"path": result_path}).status_code, 200)
        self.alice.post("/api/files/upload", files={"files": ("bad.png", b"not an image")})
        self.assertEqual(self.alice.post("/api/image/enhance", json={"path": "bad.png"}).status_code, 400)

    def test_picture_job_keeps_original_and_creates_account_scoped_view(self):
        from pymd_editor.server import organizer
        self.register(self.alice, "alice@example.com")
        self.register(self.bob, "bob@example.com")
        source = io.BytesIO()
        Image.new("RGB", (12, 12), (64, 80, 96)).save(source, format="PNG")
        original = source.getvalue()
        self.alice.post("/api/files/upload", files={"files": ("photo.png", original)})
        self.addCleanup(setattr, api, "PICTURE_MODEL", api.PICTURE_MODEL)
        api.PICTURE_MODEL = "test-model"
        with patch("pymd_editor.server.pictures.describe_image", return_value={"name": "A blue house", "folder": "Buildings"}), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)):
            response = self.alice.post("/api/pictures/jobs", json={"path": "photo.png", "enhance": True})
        self.assertEqual(response.status_code, 202, response.text)
        picture_id = response.json()["id"]
        job = self.alice.get(f"/api/pictures/jobs/{picture_id}")
        self.assertEqual(job.status_code, 200)
        self.assertEqual(job.json()["status"], "complete")
        self.assertEqual(self.alice.get("/api/file/download", params={"path": "photo.png"}).content, original)
        self.assertEqual(self.alice.get(f"/api/pictures/{picture_id}/original").content, original)
        self.assertEqual(self.alice.get(f"/api/pictures/{picture_id}/enhanced").status_code, 200)
        view = self.alice.get("/api/pictures/view").json()
        self.assertEqual([(item["id"], item["folder"], item["name"]) for item in view],
                         [(picture_id, "Buildings", "A blue house")])
        self.assertEqual(self.bob.get("/api/pictures/view").json(), [])
        self.assertEqual(self.bob.get(f"/api/pictures/{picture_id}/original").status_code, 404)
        self.assertEqual(self.bob.post(f"/api/pictures/{picture_id}/label", json={"name": "Private", "folder": "Other"}).status_code, 404)
        self.assertEqual(self.alice.post(f"/api/pictures/{picture_id}/label", json={"name": "Red house", "folder": "Houses"}).status_code, 200)
        view = self.alice.get("/api/pictures/view").json()
        self.assertEqual((view[0]["name"], view[0]["folder"]), ("Red house", "Houses"))
        account = api.ACCOUNT_STORE.session_user(self.alice.cookies.get("filespan_session") or "")
        organization = api.BASE_DIR / ".filespan" / "organization" / account[0]
        with organizer._connect(organization) as database:
            database.execute(
                "INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)",
                ("photo.png", len(original), 0, hashlib.sha256(original).hexdigest(),
                 "A blue house", "Buildings", "complete", None, picture_id, organizer.ANALYSIS_VERSION),
            )
        self.assertEqual(self.alice.post(
            f"/api/pictures/{picture_id}/label", json={"name": "Red house", "folder": "Houses"}
        ).status_code, 200)
        organized = self.alice.get("/api/organized").json()
        self.assertEqual((organized[0]["name"], organized[0]["folder"]), ("Red house", "Houses"))
        self.assertEqual(self.alice.post("/api/files/upload", files={"files": ("photo.png", b"replaced workspace file")}).status_code, 409)
        self.assertEqual(self.alice.get(f"/api/pictures/{picture_id}/original").content, original)
        self.assertEqual(self.alice.get("/api/file/preview", params={"path": f".filespan/picture-index/{picture_id}.png"}).status_code, 404)
        snapshot = api.BASE_DIR / ".filespan" / "picture-index" / account[0] / (picture_id + ".original")
        snapshot.write_bytes(b"corrupt")
        self.assertEqual(self.alice.get(f"/api/pictures/{picture_id}/original").status_code, 409)

    def test_picture_description_requests_structured_short_labels(self):
        from pymd_editor.server import pictures
        with patch("pymd_editor.server.pictures.httpx.post") as post:
            post.return_value.json.return_value = {"response": json.dumps({"name": "Red house", "folder": "Buildings"})}
            result = pictures.describe_image(Image.new("RGB", (8, 8), "red"), "vision-model", 99)
        self.assertEqual(result, {"name": "Red house", "folder": "Buildings"})
        self.assertEqual(post.call_count, 1)
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["options"]["num_gpu"], 99)
        self.assertEqual(payload["format"]["type"], "object")
        self.assertEqual(set(payload["format"]["required"]), {"name", "folder"})

    def test_existing_media_is_not_overwritten_by_upload(self):
        self.register(self.alice, "alice@example.com")
        for name in ("photo.png", "video.mp4"):
            self.assertEqual(self.alice.post("/api/files/upload", files={"files": (name, b"original")}).status_code, 200)
            response = self.alice.post("/api/files/upload", files={"files": (name, b"replacement")})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.alice.get("/api/file/download", params={"path": name}).content, b"original")

    def test_scanner_cannot_see_partial_media_upload(self):
        from pymd_editor.server import organizer
        self.register(self.alice, "alice@example.com")
        account = api.ACCOUNT_STORE.session_user(self.alice.cookies.get("filespan_session") or "")
        workspace = api.ACCOUNT_STORE.workspace(account[0])
        index = Path(self.tmp.name) / "index"
        original_link = os.link

        def publish(source, destination):
            self.assertFalse(Path(destination).exists())
            organizer.scan_workspace(workspace, index, "model", 0)
            self.assertEqual(organizer.list_groups(index), [])
            self.assertEqual(organizer.list_problems(index), [])
            original_link(source, destination)

        with patch("pymd_editor.server.api.os.link", side_effect=publish):
            response = self.alice.post("/api/files/upload", files={"files": ("photo.png", b"complete")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((workspace / "photo.png").read_bytes(), b"complete")
        self.assertFalse(any(path.name.startswith(".filespan-upload-") for path in workspace.iterdir()))

    def test_automatic_catalog_groups_duplicates_without_modifying_sources(self):
        from pymd_editor.server import organizer
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        (workspace / "first.md").write_text("# Meeting notes", encoding="utf-8")
        (workspace / "second.md").write_text("# Meeting notes", encoding="utf-8")
        index = Path(self.tmp.name) / "index"
        with patch("pymd_editor.server.organizer.describe_text", return_value={"name": "Meeting notes", "folder": "Documents"}) as describe:
            organizer.scan_workspace(workspace, index, "vision-model", 99)
            organizer.scan_workspace(workspace, index, "vision-model", 99)
        groups = organizer.list_groups(index)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["name"], "Meeting notes")
        self.assertEqual(set(groups[0]["paths"]), {"first.md", "second.md"})
        self.assertEqual(describe.call_count, 1)
        self.assertEqual((workspace / "first.md").read_text(encoding="utf-8"), "# Meeting notes")
        self.assertEqual((workspace / "second.md").read_text(encoding="utf-8"), "# Meeting notes")

    def test_failed_analysis_keeps_duplicate_paths_in_catalog(self):
        from pymd_editor.server import organizer
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        for name in ("first.pdf", "second.pdf"):
            (workspace / name).write_bytes(b"not a valid PDF")
        index = Path(self.tmp.name) / "index"
        organizer.scan_workspace(workspace, index, "model", 0)
        groups = organizer.list_groups(index)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["folder"], "Other files")
        self.assertEqual(set(groups[0]["paths"]), {"first.pdf", "second.pdf"})
        self.assertEqual(len(organizer.list_problems(index)), 2)
        self.assertEqual((workspace / "first.pdf").read_bytes(), b"not a valid PDF")

    def test_failed_document_analysis_is_retried_after_backoff(self):
        from pymd_editor.server import organizer
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        (workspace / "note.md").write_text("hello", encoding="utf-8")
        index = Path(self.tmp.name) / "index"
        with patch("pymd_editor.server.organizer.time.time", return_value=1000) as clock, \
             patch("pymd_editor.server.organizer.describe_text",
                   side_effect=[httpx.ConnectError("unavailable"),
                                {"name": "Recovered note", "folder": "Documents"}]) as describe:
            organizer.scan_workspace(workspace, index, "model", 0)
            self.assertEqual(organizer.list_problems(index)[0]["status"], "failed")
            clock.return_value = 1029
            organizer.scan_workspace(workspace, index, "model", 0)
            self.assertEqual(describe.call_count, 1)
            clock.return_value = 1030
            organizer.scan_workspace(workspace, index, "model", 0)
        self.assertEqual(describe.call_count, 2)
        self.assertEqual(organizer.list_problems(index), [])
        self.assertEqual(organizer.list_groups(index)[0]["name"], "Recovered note")

    def test_picture_job_list_hides_failed_attempt_superseded_by_same_content_success(self):
        from pymd_editor.server import pictures
        picture_index = Path(self.tmp.name) / "pictures"
        with pictures._connect(picture_index) as database:
            for picture_id, status in (("d" * 32, "failed"), ("e" * 32, "complete")):
                database.execute(
                    "INSERT INTO pictures (id, status, source, sha256) VALUES (?, ?, 'photo.jpg', 'same-hash')",
                    (picture_id, status),
                )
            database.execute(
                "INSERT INTO pictures (id, status, source, sha256) VALUES (?, 'failed', 'other.jpg', 'different-hash')",
                ("f" * 32,),
            )
        self.assertEqual({job["id"] for job in pictures.list_jobs(picture_index)},
                         {"e" * 32, "f" * 32})

    def test_automatic_catalog_is_account_scoped(self):
        from pymd_editor.server import organizer
        alice = self.register(self.alice, "alice@example.com")
        self.register(self.bob, "bob@example.com")
        account = api.ACCOUNT_STORE.session_user(self.alice.cookies.get("filespan_session") or "")
        workspace = api.ACCOUNT_STORE.workspace(account[0])
        (workspace / "note.md").write_text("private notes", encoding="utf-8")
        with patch("pymd_editor.server.organizer.describe_text", return_value={"name": "Private notes", "folder": "Documents"}):
            organizer.scan_workspace(workspace, api.BASE_DIR / ".filespan" / "organization" / account[0], "model", 0)
        self.assertEqual(self.alice.get("/api/organized").json()[0]["paths"], ["note.md"])
        self.assertEqual(self.bob.get("/api/organized").json(), [])

    def test_automatic_catalog_shows_in_progress_document(self):
        from pymd_editor.server import organizer
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        (workspace / "note.md").write_text("hello", encoding="utf-8")
        index = Path(self.tmp.name) / "index"
        def describe(*args):
            self.assertEqual(organizer.list_problems(index)[0]["status"], "pending")
            return {"name": "A note", "folder": "Documents"}
        with patch("pymd_editor.server.organizer.describe_text", side_effect=describe):
            organizer.scan_workspace(workspace, index, "model", 0)
        self.assertEqual(organizer.list_problems(index), [])

    def test_document_description_uses_bounded_prompt_for_local_model(self):
        from pymd_editor.server import organizer
        text = "内容" * 5000
        with patch("pymd_editor.server.organizer.httpx.post") as post:
            post.return_value.json.return_value = {
                "response": json.dumps({"name": "Investment framework", "folder": "Research"})
            }
            organizer.describe_text(text, "model", 99)
        prompt = post.call_args.kwargs["json"]["prompt"].split("Document content follows:\n", 1)[1]
        self.assertEqual(len(prompt), organizer.DOCUMENT_PROMPT_CHARS)

    def test_new_analysis_version_restarts_exhausted_document_failure(self):
        from pymd_editor.server import organizer, pictures
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        path = workspace / "note.md"
        path.write_text("hello", encoding="utf-8")
        index = Path(self.tmp.name) / "index"
        stat = path.stat()
        with organizer._connect(index) as database:
            database.execute(
                "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("note.md", stat.st_size, stat.st_mtime_ns, "hash", None, None, "failed",
                 "Old analyzer exhausted retries", None, pictures.MAX_RETRIES, 999999, 0),
            )
        with patch("pymd_editor.server.organizer.describe_text",
                   return_value={"name": "Recovered note", "folder": "Documents"}) as describe:
            organizer.scan_workspace(workspace, index, "model", 0)
        self.assertEqual(describe.call_count, 1)
        self.assertEqual(organizer.list_groups(index)[0]["name"], "Recovered note")

    def test_automatic_scanner_starts_for_existing_accounts(self):
        from pymd_editor.server import organizer
        self.register(self.alice, "alice@example.com")
        account = api.ACCOUNT_STORE.session_user(self.alice.cookies.get("filespan_session") or "")
        scanned = threading.Event()
        with patch("pymd_editor.server.organizer.scan_workspace", side_effect=lambda *args: scanned.set()) as scan:
            stop = organizer.start(api.BASE_DIR, True, "model", 99)
            try:
                self.assertTrue(scanned.wait(5))
                self.assertEqual(scan.call_args.args[0], api.ACCOUNT_STORE.workspace(account[0]))
            finally:
                stop.set()

    def test_automatic_picture_uses_enhanced_copy_and_preserves_original(self):
        from pymd_editor.server import organizer, pictures
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        path = workspace / "photo.png"
        Image.new("RGB", (12, 12), "red").save(path)
        original = path.read_bytes()
        index = Path(self.tmp.name) / "index"
        picture_index = Path(self.tmp.name) / "pictures"
        with patch("pymd_editor.server.pictures.describe_image", return_value={"name": "Red square", "folder": "Images"}), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)):
            organizer.scan_workspace(workspace, index, "vision-model", 99, picture_index)
        entry = organizer.list_groups(index)[0]
        picture = pictures.get_picture(picture_index, entry["picture_id"])
        self.assertTrue(picture["enhanced"])
        self.assertEqual((picture_index / (picture["id"] + ".original")).read_bytes(), original)
        self.assertEqual(path.read_bytes(), original)

    def test_mpo_primary_frame_is_organized_and_original_is_preserved(self):
        self.register(self.alice, "alice@example.com")
        original = self.make_mpo()
        self.assertEqual(self.alice.post("/api/files/upload", files={"files": ("photo.jpg", original)}).status_code, 200)
        self.addCleanup(setattr, api, "PICTURE_MODEL", api.PICTURE_MODEL)
        api.PICTURE_MODEL = "test-model"

        def describe(image, model, gpu_layers):
            red, green, blue, alpha = image.getpixel((0, 0))
            self.assertGreater(red, 200)
            self.assertLess(blue, 50)
            return {"name": "Red square", "folder": "Images"}

        with patch("pymd_editor.server.pictures.describe_image", side_effect=describe), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)):
            response = self.alice.post("/api/pictures/jobs", json={"path": "photo.jpg", "enhance": True})
        self.assertEqual(response.status_code, 202)
        picture_id = response.json()["id"]
        self.assertEqual(self.alice.get(f"/api/pictures/jobs/{picture_id}").json()["status"], "complete")
        result = self.alice.get(f"/api/pictures/{picture_id}/original")
        self.assertEqual(result.content, original)
        self.assertEqual(result.headers["content-type"], "image/jpeg")
        self.assertEqual(self.alice.get(f"/api/pictures/{picture_id}/enhanced").status_code, 200)
        self.assertEqual(self.alice.get("/api/file/download", params={"path": "photo.jpg"}).content, original)

    def test_previously_failed_mpo_is_requeued_once_by_scanner(self):
        from pymd_editor.server import organizer, pictures
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        original = self.make_mpo()
        path = workspace / "photo.jpg"
        path.write_bytes(original)
        index, picture_index = Path(self.tmp.name) / "index", Path(self.tmp.name) / "pictures"
        picture_index.mkdir()
        picture_id = "c" * 32
        (picture_index / (picture_id + ".original")).write_bytes(original)
        sha256 = hashlib.sha256(original).hexdigest()
        with sqlite3.connect(picture_index / "catalog.sqlite3") as database:
            database.execute("""CREATE TABLE pictures (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, source TEXT NOT NULL,
                name TEXT, folder TEXT, sha256 TEXT, format TEXT, enhanced INTEGER NOT NULL DEFAULT 0,
                error TEXT, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                retry_count INTEGER NOT NULL DEFAULT 0, retry_at REAL, retryable INTEGER
            )""")
            database.execute(
                "INSERT INTO pictures (id, status, source, sha256, retry_count, retryable) VALUES (?, 'failed', ?, ?, 3, 0)",
                (picture_id, path.name, sha256),
            )
        stat = path.stat()
        with organizer._connect(index) as database:
            database.execute("INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)",
                             (path.name, stat.st_size, stat.st_mtime_ns, sha256, None, None,
                              "failed", "Old failure", picture_id, organizer.ANALYSIS_VERSION))
        with patch("pymd_editor.server.pictures.describe_image", return_value={"name": "Red square", "folder": "Images"}), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)) as submit:
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
        self.assertEqual(submit.call_count, 1)
        job = pictures.get_picture(picture_index, picture_id)
        self.assertEqual((job["status"], job["format"], job["retry_count"]), ("complete", "MPO", 1))
        self.assertEqual(organizer.list_groups(index)[0]["name"], "Red square")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual((picture_index / (picture_id + ".original")).read_bytes(), original)

    def test_mpo_limits_and_animated_gif_remain_permanent_failures(self):
        from pymd_editor.server import organizer, pictures
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        (workspace / "photo.jpg").write_bytes(self.make_mpo())
        Image.new("RGB", (2, 2), "red").save(
            workspace / "animated.gif", save_all=True, append_images=[Image.new("RGB", (2, 2), "blue")]
        )
        index, picture_index = Path(self.tmp.name) / "index", Path(self.tmp.name) / "pictures"
        with patch("pymd_editor.server.pictures.MAX_PIXELS", 10), \
             patch("pymd_editor.server.pictures.describe_image") as describe, \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)) as submit:
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
        self.assertEqual(submit.call_count, 2)
        describe.assert_not_called()
        for job in pictures.list_jobs(picture_index):
            self.assertEqual((job["status"], job["retry_count"], job["retryable"]), ("failed", 0, 0))

    def test_automatic_picture_retries_transient_failure_after_backoff(self):
        from pymd_editor.server import organizer, pictures
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        path = workspace / "photo.png"
        Image.new("RGB", (8, 8), "red").save(path)
        original = path.read_bytes()
        index, picture_index = Path(self.tmp.name) / "index", Path(self.tmp.name) / "pictures"
        with patch("pymd_editor.server.pictures.time.time", return_value=1000) as clock, \
             patch("pymd_editor.server.pictures.describe_image", side_effect=[
                 httpx.ConnectError("unavailable"), {"name": "Red square", "folder": "Images"},
             ]) as describe, \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)):
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
            picture_id = organizer.list_groups(index)[0]["picture_id"]
            self.assertEqual(pictures.get_picture(picture_index, picture_id)["status"], "failed")
            clock.return_value = 1029
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
            self.assertEqual(describe.call_count, 1)
            clock.return_value = 1030
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
        picture = pictures.get_picture(picture_index, picture_id)
        self.assertEqual((picture["status"], picture["retry_count"]), ("complete", 1))
        self.assertIsNone(picture["error"])
        self.assertEqual(organizer.list_groups(index)[0]["name"], "Red square")
        self.assertEqual((picture_index / (picture_id + ".original")).read_bytes(), original)
        self.assertTrue((picture_index / (picture_id + ".png")).is_file())
        self.assertEqual(path.read_bytes(), original)

    def test_automatic_picture_retries_are_limited_and_permanent_failures_are_not_retried(self):
        from pymd_editor.server import organizer, pictures
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        Image.new("RGB", (8, 8), "red").save(workspace / "photo.png")
        (workspace / "damaged.png").write_bytes(b"not an image")
        index, picture_index = Path(self.tmp.name) / "index", Path(self.tmp.name) / "pictures"
        with patch("pymd_editor.server.pictures.time.time", return_value=1000) as clock, \
             patch("pymd_editor.server.pictures.describe_image", side_effect=httpx.ConnectError("unavailable")) as describe, \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)):
            for now in (1000, 1029, 1030, 1089, 1090, 1209, 1210, 2000):
                clock.return_value = now
                organizer.scan_workspace(workspace, index, "model", 0, picture_index)
        self.assertEqual(describe.call_count, 4)
        jobs = {job["source"]: job for job in pictures.list_jobs(picture_index)}
        self.assertEqual((jobs["photo.png"]["status"], jobs["photo.png"]["retry_count"]), ("failed", 3))
        self.assertEqual((jobs["damaged.png"]["status"], jobs["damaged.png"]["retry_count"]), ("failed", 0))

    def test_legacy_failed_picture_is_migrated_and_retried(self):
        from pymd_editor.server import pictures
        picture_index = Path(self.tmp.name) / "pictures"
        picture_index.mkdir()
        picture_id = "a" * 32
        Image.new("RGB", (8, 8), "red").save(picture_index / (picture_id + ".original"), format="PNG")
        with sqlite3.connect(picture_index / "catalog.sqlite3") as database:
            database.execute("""CREATE TABLE pictures (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, source TEXT NOT NULL,
                name TEXT, folder TEXT, sha256 TEXT, format TEXT, enhanced INTEGER NOT NULL DEFAULT 0,
                error TEXT, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            database.execute("INSERT INTO pictures (id, status, source) VALUES (?, 'failed', 'photo.png')", (picture_id,))
        with patch("pymd_editor.server.pictures.describe_image", return_value={"name": "Red square", "folder": "Images"}), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)):
            self.assertTrue(pictures.retry_failed(picture_index, picture_id, "model", 0))
        job = pictures.get_picture(picture_index, picture_id)
        self.assertEqual((job["status"], job["retry_count"]), ("complete", 1))

    def test_interrupted_picture_retries_with_partial_enhanced_copy(self):
        from pymd_editor.server import pictures
        picture_index = Path(self.tmp.name) / "pictures"
        picture_id = "b" * 32
        with pictures._connect(picture_index) as database:
            database.execute("INSERT INTO pictures (id, status, source) VALUES (?, 'running', 'photo.png')", (picture_id,))
        Image.new("RGB", (8, 8), "red").save(picture_index / (picture_id + ".original"), format="PNG")
        (picture_index / (picture_id + ".png")).write_bytes(b"partial")
        with patch("pymd_editor.server.pictures.time.time", return_value=1000) as clock, \
             patch("pymd_editor.server.pictures.describe_image", return_value={"name": "Red square", "folder": "Images"}), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)):
            self.assertEqual(pictures.get_picture(picture_index, picture_id)["status"], "failed")
            self.assertFalse(pictures.retry_failed(picture_index, picture_id, "model", 0))
            clock.return_value = 1030
            self.assertTrue(pictures.retry_failed(picture_index, picture_id, "model", 0))
        self.assertEqual(pictures.get_picture(picture_index, picture_id)["status"], "complete")
        with Image.open(picture_index / (picture_id + ".png")) as image:
            self.assertEqual(image.size, (8, 8))

    def test_duplicate_pictures_share_one_background_job(self):
        from pymd_editor.server import organizer
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        first = workspace / "first.png"
        Image.new("RGB", (8, 8), "blue").save(first)
        (workspace / "second.png").write_bytes(first.read_bytes())
        pending = []
        index, pictures = Path(self.tmp.name) / "index", Path(self.tmp.name) / "pictures"
        with patch("pymd_editor.server.pictures.describe_image", return_value={"name": "Blue square", "folder": "Images"}), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: pending.append((function, args))):
            organizer.scan_workspace(workspace, index, "model", 99, pictures)
            self.assertEqual(len(pending), 1)
            function, args = pending.pop()
            function(*args)
            organizer.scan_workspace(workspace, index, "model", 99, pictures)
        self.assertEqual(set(organizer.list_groups(index)[0]["paths"]), {"first.png", "second.png"})

    def test_automatic_video_uses_frame_without_changing_original(self):
        from pymd_editor.server import organizer
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        path = workspace / "clip.mp4"
        path.write_bytes(b"video bytes")
        with patch("pymd_editor.server.organizer.video_frame", return_value=Image.new("RGB", (8, 8), "blue")) as frame, \
             patch("pymd_editor.server.pictures.describe_image", return_value={"name": "Blue ocean", "folder": "Nature"}):
            organizer.scan_workspace(workspace, Path(self.tmp.name) / "index", "vision-model", 99)
        frame.assert_called_once_with(path.resolve())
        self.assertEqual(path.read_bytes(), b"video bytes")
        self.assertEqual(organizer.list_groups(Path(self.tmp.name) / "index")[0]["name"], "Blue ocean")

    def test_video_frame_extraction_preserves_original(self):
        import imageio_ffmpeg
        from pymd_editor.server import organizer
        video = Path(self.tmp.name) / "clip.mp4"
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1",
                        "-frames:v", "1", "-c:v", "mpeg4", str(video)], check=True, capture_output=True)
        original = video.read_bytes()
        image = organizer.video_frame(video)
        self.assertEqual(image.size, (1024, 1024))
        self.assertEqual(video.read_bytes(), original)

    def test_picture_job_failure_keeps_original_snapshot(self):
        self.register(self.alice, "alice@example.com")
        self.addCleanup(setattr, api, "PICTURE_MODEL", api.PICTURE_MODEL)
        api.PICTURE_MODEL = "test-model"
        source = io.BytesIO()
        Image.new("RGB", (8, 8), "blue").save(source, format="PNG")
        original = source.getvalue()
        self.alice.post("/api/files/upload", files={"files": ("photo.png", original)})
        with patch("pymd_editor.server.pictures.describe_image", side_effect=RuntimeError("model unavailable")), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: function(*args)):
            picture_id = self.alice.post("/api/pictures/jobs", json={"path": "photo.png"}).json()["id"]
        self.assertEqual(self.alice.get(f"/api/pictures/jobs/{picture_id}").json()["status"], "failed")
        self.assertEqual(self.alice.get(f"/api/pictures/{picture_id}/original").content, original)
        self.assertEqual(self.alice.get(f"/api/pictures/{picture_id}/enhanced").status_code, 200)
        self.assertEqual(self.alice.get("/api/pictures/view").json(), [])

    def test_picture_job_snapshots_before_background_work(self):
        self.register(self.alice, "alice@example.com")
        self.addCleanup(setattr, api, "PICTURE_MODEL", api.PICTURE_MODEL)
        api.PICTURE_MODEL = "test-model"
        source = io.BytesIO()
        Image.new("RGB", (8, 8), "blue").save(source, format="PNG")
        original = source.getvalue()
        self.alice.post("/api/files/upload", files={"files": ("photo.png", original)})
        pending = []
        with patch("pymd_editor.server.pictures.describe_image", return_value={"name": "Blue", "folder": "Colors"}), \
             patch("pymd_editor.server.pictures.executor.submit", side_effect=lambda function, *args: pending.append((function, args))):
            picture_id = self.alice.post("/api/pictures/jobs", json={"path": "photo.png"}).json()["id"]
            account = api.ACCOUNT_STORE.session_user(self.alice.cookies.get("filespan_session") or "")
            (api.ACCOUNT_STORE.workspace(account[0]) / "photo.png").write_bytes(b"replaced externally")
            function, args = pending.pop()
            function(*args)
        self.assertEqual(self.alice.get(f"/api/pictures/{picture_id}/original").content, original)

    def test_account_mode_fails_closed_and_single_user_mode_still_works(self):
        env = os.environ.copy()
        env.pop("PYMD_ACCOUNTS", None)
        process = subprocess.run(
            [sys.executable, "-m", "pymd_editor.server.serve", "--dir", str(api.BASE_DIR), "--no-browser"],
            env=env, capture_output=True, text=True, timeout=15,
        )
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("contains accounts", process.stderr)
        api.ACCOUNT_STORE = None
        self.assertEqual(self.alice.get("/api/files").status_code, 503)
        api.ACCOUNTS_REQUIRED = False
        self.assertEqual(self.alice.post("/api/file", json={"path": "local.md", "content": "local"}).status_code, 200)
        self.assertEqual((api.BASE_DIR / "local.md").read_text(), "local")

    def test_logical_view_hierarchy_moves_archive_and_preserves_source(self):
        self.register(self.alice, "alice@example.com")
        source = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(source, format="PNG")
        original = source.getvalue()
        self.assertEqual(
            self.alice.post("/api/files/upload", files={"files": ("photo.png", original)}).status_code,
            200,
        )
        view = self.alice.get("/api/logical").json()
        entry = next(item for item in view["entries"] if item["source_path"] == "photo.png")
        travel = self.alice.post(
            "/api/logical/folders", json={"name": "Travel", "parent_id": None}
        ).json()
        family = self.alice.post(
            "/api/logical/folders", json={"name": "Family", "parent_id": travel["id"]}
        ).json()
        moved = self.alice.post(
            f"/api/logical/entries/{entry['id']}/move", json={"folder_id": family["id"]}
        )
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(
            self.alice.get("/api/logical", params={"folder_id": family["id"]}).json()["entries"][0]["id"],
            entry["id"],
        )
        self.assertEqual(self.alice.post(
            f"/api/logical/folders/{travel['id']}/archive"
        ).status_code, 200)
        root = self.alice.get("/api/logical").json()
        self.assertEqual([item["id"] for item in root["folders"]], [family["id"]])
        self.assertEqual(
            self.alice.get("/api/logical", params={"folder_id": family["id"]}).json()["entries"][0]["id"],
            entry["id"],
        )
        account = api.ACCOUNT_STORE.session_user(self.alice.cookies.get("filespan_session") or "")
        self.assertEqual((api.ACCOUNT_STORE.workspace(account[0]) / "photo.png").read_bytes(), original)

    def test_assign_and_remove_logical_entry_preserve_uploaded_bytes(self):
        self.register(self.alice, "alice@example.com")
        content = b"stored bytes"
        self.assertEqual(
            self.alice.post("/api/files/upload", files={"files": ("note.md", content)}).status_code,
            200,
        )
        folder = self.alice.post("/api/logical/folders", json={"name": "Inbox"}).json()
        assigned = self.alice.post("/api/logical/entries/assign", json={
            "source_path": "note.md", "folder_id": folder["id"], "name": "My note",
        })
        self.assertEqual(assigned.status_code, 200, assigned.text)
        entry_id = assigned.json()["id"]
        listed = self.alice.get("/api/logical", params={"folder_id": folder["id"]}).json()
        self.assertEqual(listed["entries"][0]["name"], "My note")
        self.assertEqual(
            self.alice.post(f"/api/logical/entries/{entry_id}/archive").status_code, 200
        )
        self.assertEqual(
            self.alice.get("/api/logical", params={"folder_id": folder["id"]}).json()["entries"], []
        )
        account = api.ACCOUNT_STORE.session_user(self.alice.cookies.get("filespan_session") or "")
        self.assertEqual((api.ACCOUNT_STORE.workspace(account[0]) / "note.md").read_bytes(), content)
        removed = self.alice.get("/api/logical/removed").json()
        self.assertEqual(removed["entries"][0]["name"], "My note")
        self.assertEqual(
            self.alice.post(f"/api/logical/entries/{entry_id}/restore").status_code, 200
        )
        self.assertEqual(
            self.alice.get("/api/logical", params={"folder_id": folder["id"]}).json()["entries"][0]["id"],
            entry_id,
        )

    def test_logical_folders_reject_cycles_duplicates_and_cross_account_ids(self):
        self.register(self.alice, "alice@example.com")
        self.register(self.bob, "bob@example.com")
        first = self.alice.post("/api/logical/folders", json={"name": "First"}).json()
        child = self.alice.post(
            "/api/logical/folders", json={"name": "Child", "parent_id": first["id"]}
        ).json()
        self.assertEqual(
            self.alice.post(f"/api/logical/folders/{child['id']}/move",
                            json={"parent_id": first["id"]}).status_code,
            200,
        )
        self.assertEqual(
            self.alice.post(f"/api/logical/folders/{first['id']}/move",
                            json={"parent_id": child["id"]}).status_code,
            400,
        )
        self.assertEqual(
            self.alice.post("/api/logical/folders", json={"name": "Child", "parent_id": first["id"]}).status_code,
            400,
        )
        self.assertEqual(
            self.alice.post("/api/logical/folders", json={"name": "Child"}).status_code,
            200,
        )
        self.assertEqual(
            self.alice.post(f"/api/logical/folders/{first['id']}/archive").status_code,
            400,
        )
        self.assertEqual(
            self.bob.post(f"/api/logical/folders/{first['id']}/rename", json={"name": "Leaked"}).status_code,
            400,
        )

    def test_ai_rescan_preserves_user_logical_name_and_folder(self):
        from pymd_editor.server import logical, organizer
        workspace = Path(self.tmp.name) / "workspace"
        workspace.mkdir()
        path = workspace / "photo.png"
        Image.new("RGB", (8, 8), "red").save(path)
        index = Path(self.tmp.name) / "index"
        picture_index = Path(self.tmp.name) / "pictures"
        with patch("pymd_editor.server.pictures.describe_image",
                   return_value={"name": "AI original", "folder": "AI folder"}), \
             patch("pymd_editor.server.pictures.executor.submit",
                   side_effect=lambda function, *args: function(*args)):
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
        entry = logical.view(index)["folders"]
        entry_id = logical.view(index, entry[0]["id"])["entries"][0]["id"]
        manual = logical.create_folder(index, "My folder")
        logical.rename_entry(index, entry_id, "My name")
        logical.move_entry(index, entry_id, manual["id"])
        with patch("pymd_editor.server.pictures.describe_image",
                   return_value={"name": "AI replacement", "folder": "Different AI folder"}), \
             patch("pymd_editor.server.pictures.executor.submit",
                   side_effect=lambda function, *args: function(*args)):
            with logical.connect(index) as database:
                database.execute("UPDATE files SET modified=-1")
            organizer.scan_workspace(workspace, index, "model", 0, picture_index)
        saved = logical.view(index, manual["id"])["entries"][0]
        self.assertEqual(saved["name"], "My name")
        self.assertEqual(path.exists(), True)

    def test_logical_view_media_filters_hide_non_matching_folders_and_entries(self):
        self.register(self.alice, "alice@example.com")
        self.assertEqual(self.alice.post("/api/files/upload", files={"files": ("pic.png", b"png")}).status_code, 200)
        self.assertEqual(self.alice.post("/api/files/upload", files={"files": ("clip.mp4", b"mp4")}).status_code, 200)
        self.assertEqual(self.alice.post("/api/files/upload", files={"files": ("note.md", b"# hi")}).status_code, 200)
        photos = self.alice.post("/api/logical/folders", json={"name": "Photos"}).json()
        videos = self.alice.post("/api/logical/folders", json={"name": "Videos"}).json()
        notes = self.alice.post("/api/logical/folders", json={"name": "Notes"}).json()
        self.alice.post("/api/logical/entries/assign", json={"source_path": "pic.png", "folder_id": photos["id"]})
        self.alice.post("/api/logical/entries/assign", json={"source_path": "clip.mp4", "folder_id": videos["id"]})
        self.alice.post("/api/logical/entries/assign", json={"source_path": "note.md", "folder_id": notes["id"]})

        img_root = self.alice.get("/api/logical", params={"media": "image"}).json()
        self.assertEqual([f["id"] for f in img_root["folders"]], [photos["id"]])
        self.assertEqual(img_root["entries"], [])
        self.assertEqual(
            [e["source_path"] for e in self.alice.get("/api/logical", params={"folder_id": photos["id"], "media": "image"}).json()["entries"]],
            ["pic.png"],
        )

        vid_root = self.alice.get("/api/logical", params={"media": "video"}).json()
        self.assertEqual([f["id"] for f in vid_root["folders"]], [videos["id"]])
        self.assertEqual(
            [e["source_path"] for e in self.alice.get("/api/logical", params={"folder_id": videos["id"], "media": "video"}).json()["entries"]],
            ["clip.mp4"],
        )

        self.assertEqual(self.alice.get("/api/logical", params={"media": "audio"}).status_code, 400)

    def test_account_attempts_are_rate_limited(self):
        store = api.ACCOUNT_STORE
        assert store is not None
        self.assertTrue(store.limit("test", "client", 2, 60))
        self.assertTrue(store.limit("test", "client", 2, 60))
        self.assertFalse(store.limit("test", "client", 2, 60))

    def test_https_session_cookie_is_host_scoped_and_deleted_on_logout(self):
        with TestClient(api.app, base_url="https://files.example", headers={"X-FileSpan-Request": "1"}) as client:
            response = client.post("/api/account/register", json={"email": "secure@example.com", "password": "long enough password"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn("__Host-filespan_session=", response.headers["set-cookie"])
            self.assertIn("Secure", response.headers["set-cookie"])
            self.assertEqual(client.get("/api/account/me").status_code, 200)
            self.assertEqual(client.post("/api/account/logout").status_code, 200)
            self.assertEqual(client.get("/api/account/me").status_code, 401)


class TrustedProxyTest(unittest.TestCase):
    def test_account_mode_rejects_wildcard_trust(self):
        with tempfile.TemporaryDirectory() as tmp:
            for arguments, forwarded in ((["--trusted-proxies", "*"], None), ([], "*")):
                env = os.environ.copy()
                if forwarded is None:
                    env.pop("FORWARDED_ALLOW_IPS", None)
                else:
                    env["FORWARDED_ALLOW_IPS"] = forwarded
                result = subprocess.run(
                    [sys.executable, "-m", "pymd_editor.server.serve", "--dir", tmp,
                     "--accounts", "--no-browser", *arguments],
                    env=env, capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Wildcard trusted proxies are not allowed", result.stderr)

    def test_only_configured_proxy_can_forward_https(self):
        with tempfile.TemporaryDirectory() as tmp:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = os.environ.copy()
            env.pop("FORWARDED_ALLOW_IPS", None)
            process = subprocess.Popen(
                [sys.executable, "-m", "pymd_editor.server.serve", "--dir", tmp,
                 "--host", "127.0.0.1", "--port", str(port), "--accounts", "--no-browser",
                 "--trusted-proxies", "127.0.0.2"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env,
            )
            try:
                for _ in range(100):
                    if process.poll() is not None:
                        self.fail(f"Server exited: {process.stderr.read().decode()}")
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                            break
                    except OSError:
                        time.sleep(0.05)
                else:
                    self.fail("Server did not start")

                def request(source, method, path, proto, body=None, cookie=None):
                    conn = http.client.HTTPConnection(
                        "127.0.0.1", port, timeout=5, source_address=(source, 0)
                    )
                    headers = {"Host": "files.example", "X-Forwarded-Proto": proto,
                               "X-FileSpan-Request": "1"}
                    if cookie:
                        headers["Cookie"] = cookie
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                        body = json.dumps(body)
                    try:
                        conn.request(method, path, body=body, headers=headers)
                        response = conn.getresponse()
                        data = response.read()
                        return response.status, response.getheader("Set-Cookie"), data
                    finally:
                        conn.close()

                credentials = {"email": "proxy@example.com", "password": "long enough password"}
                self.assertEqual(request("127.0.0.1", "POST", "/api/account/register",
                                         "https", credentials)[0], 400)
                self.assertEqual(request("127.0.0.2", "POST", "/api/account/register",
                                         "http", credentials)[0], 400)
                status, cookie, _ = request("127.0.0.2", "POST", "/api/account/register",
                                             "https", credentials)
                self.assertEqual(status, 200)
                assert cookie is not None
                self.assertIn("__Host-filespan_session=", cookie)
                self.assertIn("Secure", cookie)
                cookie = cookie.split(";", 1)[0]
                self.assertEqual(request("127.0.0.2", "GET", "/api/account/me",
                                         "https", cookie=cookie)[0], 200)
                self.assertEqual(request("127.0.0.2", "POST", "/api/account/logout",
                                         "https", cookie=cookie)[0], 200)
            finally:
                process.terminate()
                process.wait(timeout=10)
                if process.stderr is not None:
                    process.stderr.close()


class ReloadServerTest(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("watchfiles") and importlib.util.find_spec("aiortc"),
                         "requires server and direct extras")
    def test_reload_preserves_configuration_and_watches_frontend(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src"
            shutil.copytree(Path(__file__).resolve().parents[1] / "src" / "pymd_editor",
                            source / "pymd_editor", ignore=shutil.ignore_patterns("__pycache__"))
            workspace = root / "data"
            workspace.mkdir()
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = os.environ.copy()
            env.pop("PYMD_ACCOUNTS", None)
            env.pop("FORWARDED_ALLOW_IPS", None)
            env.update({
                "PYTHONPATH": str(source),
                "FILESPAN_PICTURE_MODEL": "test-model",
                "FILESPAN_PICTURE_GPU_LAYERS": "0",
                "FILESPAN_WEBRTC": "1",
                "FILESPAN_WEBRTC_STUN_URL": "stun:stun.l.google.com:19302",
            })
            log_path = root / "server.log"
            with log_path.open("wb") as log:
                process = subprocess.Popen(
                    [sys.executable, "-m", "pymd_editor.server.serve", "--dir", str(workspace),
                     "--host", "127.0.0.1", "--port", str(port), "--accounts", "--no-browser",
                     "--raw-dir", str(root / "raw"), "--trusted-proxies", "127.0.0.2", "--reload"],
                    cwd=root, env=env, stdout=log, stderr=log,
                )
                try:
                    def request(method, path, body=None, cookie=None):
                        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                        headers = {"Host": "localhost", "X-FileSpan-Request": "1"}
                        if cookie:
                            headers["Cookie"] = cookie
                        if body is not None:
                            headers["Content-Type"] = "application/json"
                            body = json.dumps(body)
                        try:
                            connection.request(method, path, body=body, headers=headers)
                            response = connection.getresponse()
                            data = json.loads(response.read())
                            return response.status, response.getheader("Set-Cookie"), data
                        finally:
                            connection.close()

                    def wait_for(predicate):
                        deadline = time.monotonic() + 20
                        while time.monotonic() < deadline:
                            if process.poll() is not None:
                                self.fail(f"Server exited: {log_path.read_text()}")
                            try:
                                if predicate():
                                    return
                            except (OSError, http.client.HTTPException):
                                pass
                            time.sleep(0.1)
                        self.fail(f"Server did not reach expected state: {log_path.read_text()}")

                    wait_for(lambda: request("GET", "/api/health")[0] == 200)
                    status, cookie, _ = request("POST", "/api/account/register",
                                                {"email": "reload@example.com", "password": "long enough password"})
                    self.assertEqual(status, 200)
                    self.assertIsNotNone(cookie)
                    cookie = cookie.split(";", 1)[0]
                    config = source / "pymd_editor" / "config.py"
                    content = config.read_text(encoding="utf-8-sig")
                    config.write_text(content.replace('APP_VERSION = "0.4.0"', 'APP_VERSION = "reload-test"'), encoding="utf-8")
                    wait_for(lambda: request("GET", "/api/health")[2]["version"] == "reload-test")
                    flags = request("GET", "/api/health")[2]["features"]
                    self.assertTrue(all(flags[key] for key in
                                        ("user_accounts", "picture_organization", "direct_upload", "protected_direct_upload")))
                    self.assertEqual(request("GET", "/api/account/me", cookie=cookie)[0], 200)
                    self.assertEqual(request("GET", "/api/direct/config", cookie=cookie)[2]["ice_servers"],
                                     [{"urls": "stun:stun.l.google.com:19302"}])
                    frontend = source / "pymd_editor" / "server" / "static" / "app.js"
                    frontend.write_text(frontend.read_text(encoding="utf-8") + "\n", encoding="utf-8")
                    wait_for(lambda: "app.js" in log_path.read_text())
                finally:
                    process.terminate()
                    process.wait(timeout=15)


if __name__ == "__main__":
    unittest.main()
