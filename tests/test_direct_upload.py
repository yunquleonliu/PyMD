import asyncio
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from pymd_editor.server import api
from pymd_editor.server.accounts import AccountStore
if importlib.util.find_spec("aiortc"):
    from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection
    from pymd_editor.server.direct import DirectUploadManager


@unittest.skipUnless(importlib.util.find_spec("aiortc"), "install the direct extra for WebRTC tests")
class DirectUploadTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raw = tempfile.TemporaryDirectory()
        self.previous = (
            api.BASE_DIR, api.ACCOUNTS_REQUIRED, api.ACCOUNT_STORE,
            api.DIRECT_MANAGER, api.DIRECT_STUN_URL,
        )
        api.BASE_DIR = Path(self.tmp.name)
        api.ACCOUNTS_REQUIRED = True
        api.ACCOUNT_STORE = AccountStore(api.BASE_DIR)
        api.DIRECT_MANAGER = DirectUploadManager("", Path(self.raw.name).resolve())
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="http://localhost",
            headers={"X-FileSpan-Request": "1"},
        )
        self.peer = None

    async def asyncTearDown(self):
        if self.peer:
            await self.peer.close()
        await api.DIRECT_MANAGER.close()
        await self.client.aclose()
        (
            api.BASE_DIR, api.ACCOUNTS_REQUIRED, api.ACCOUNT_STORE,
            api.DIRECT_MANAGER, api.DIRECT_STUN_URL,
        ) = self.previous
        self.tmp.cleanup()
        self.raw.cleanup()

    async def connect(self, protected=False, stun_url="", download_path=None):
        servers = [RTCIceServer(urls=stun_url)] if stun_url else []
        self.peer = RTCPeerConnection(RTCConfiguration(iceServers=servers))
        channel = self.peer.createDataChannel("filespan-download" if download_path is not None else "filespan-upload")
        messages = asyncio.Queue()
        opened = asyncio.Event()
        channel.on("open", opened.set)
        channel.on("message", messages.put_nowait)
        await self.peer.setLocalDescription(await self.peer.createOffer())
        response = await self.client.post("/api/direct/offer", json={
            "sdp": self.peer.localDescription.sdp, "protected": protected, "download_path": download_path,
        })
        self.assertEqual(response.status_code, 200, response.text)
        from aiortc import RTCSessionDescription
        await self.peer.setRemoteDescription(RTCSessionDescription(**response.json()))
        await asyncio.wait_for(opened.wait(), 10)
        return channel, messages

    @unittest.skipUnless(os.getenv("FILESPAN_TEST_STUN_URL"), "set FILESPAN_TEST_STUN_URL to exercise public STUN")
    async def test_stun_candidate_direct_upload(self):
        stun_url = os.environ["FILESPAN_TEST_STUN_URL"]
        api.DIRECT_STUN_URL = stun_url
        api.DIRECT_MANAGER = DirectUploadManager(stun_url)
        await self.register()

        channel, messages = await self.connect(stun_url=stun_url)
        self.assertIn(" typ srflx ", self.peer.localDescription.sdp)
        self.assertNotIn(" typ relay ", self.peer.localDescription.sdp)

        content = b"FileSpan WebRTC direct upload via STUN"
        channel.send(json.dumps({"type": "start", "name": "stun.md", "size": len(content)}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
        channel.send(content)
        channel.send(json.dumps({"type": "finish"}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "complete")

        response = await self.client.get("/api/file/download", params={"path": "stun.md"})
        self.assertEqual(response.content, content)

    async def register(self):
        response = await self.client.post("/api/account/register", json={
            "email": "alice@example.com", "password": "long enough password"
        })
        self.assertEqual(response.status_code, 200, response.text)

    async def test_authenticated_direct_download(self):
        await self.register()
        content = b"direct download" * 5000
        await self.client.post("/api/files/upload", files={"files": ("note.md", content)})
        channel, messages = await self.connect(download_path="note.md")
        channel.send('{"type":"start"}')
        start = json.loads(await asyncio.wait_for(messages.get(), 10))
        self.assertEqual(start, {"type": "start", "name": "note.md", "size": len(content)})
        chunks = []
        while True:
            message = await asyncio.wait_for(messages.get(), 10)
            if isinstance(message, str):
                result = json.loads(message)
                break
            chunks.append(message)
        self.assertEqual(b"".join(chunks), content)
        self.assertEqual(result, {"type": "complete", "sha256": hashlib.sha256(content).hexdigest()})

    async def test_direct_download_rejects_other_workspace(self):
        await self.register()
        response = await self.client.post("/api/direct/offer", json={
            "sdp": "test", "download_path": "../other/note.md",
        })
        self.assertEqual(response.status_code, 403)

    async def test_direct_download_rechecks_session(self):
        await self.register()
        await self.client.post("/api/file", json={"path": "note.md", "content": "private"})
        channel, messages = await self.connect(download_path="note.md")
        await self.client.post("/api/account/logout")
        channel.send('{"type":"start"}')
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 10))["type"], "error")

    async def test_direct_download_rejects_oversize(self):
        await self.register()
        await self.client.post("/api/file", json={"path": "note.md", "content": "oversize"})
        channel, messages = await self.connect(download_path="note.md")
        with patch("pymd_editor.server.direct.MAX_FILE_SIZE", 1):
            channel.send('{"type":"start"}')
            self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 10))["type"], "error")

    async def test_protected_direct_download(self):
        await self.register()
        user = api.ACCOUNT_STORE.session_user(self.client.cookies.get("filespan_session"))
        directory = Path(self.raw.name).resolve() / user[0]
        directory.mkdir()
        file_id = "0123456789abcdef0123456789abcdef"
        content = b"protected original"
        (directory / f"{file_id}.original").write_bytes(content)
        (directory / f"{file_id}.json").write_text(json.dumps({
            "id": file_id, "original_name": "photo.jpg", "sha256": hashlib.sha256(content).hexdigest(),
        }))
        channel, messages = await self.connect(protected=True, download_path=file_id)
        channel.send('{"type":"start"}')
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 10))["name"], "photo.jpg")
        self.assertEqual(await asyncio.wait_for(messages.get(), 10), content)
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 10))["type"], "complete")

    async def test_authenticated_direct_upload(self):
        self.assertEqual((await self.client.get("/api/direct/config")).status_code, 401)
        await self.register()
        channel, messages = await self.connect()
        content = b"direct transfer"
        channel.send(json.dumps({"type": "start", "name": "note.md", "size": len(content)}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
        channel.send(content)
        channel.send(json.dumps({"type": "finish"}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "complete")
        response = await self.client.get("/api/file", params={"path": "note.md"})
        self.assertEqual(response.json()["content"], content.decode())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://localhost",
            headers={"X-FileSpan-Request": "1"},
        ) as bob:
            await bob.post("/api/account/register", json={
                "email": "bob@example.com", "password": "long enough password"
            })
            self.assertEqual((await bob.get("/api/file", params={"path": "note.md"})).status_code, 404)

    async def test_logout_prevents_commit_and_cleans_partial_file(self):
        await self.register()
        channel, messages = await self.connect()
        channel.send(json.dumps({"type": "start", "name": "note.md", "size": 4}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
        channel.send(b"test")
        await self.client.post("/api/account/logout")
        channel.send(json.dumps({"type": "finish"}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "error")
        self.assertEqual(list(api.ACCOUNT_STORE.users_dir.rglob("note.md")), [])
        self.assertEqual(list(api.ACCOUNT_STORE.users_dir.rglob(".filespan-upload-*")), [])

    async def test_invalid_filename_is_rejected(self):
        await self.register()
        channel, messages = await self.connect()
        channel.send(json.dumps({"type": "start", "name": "../escape.md", "size": 0}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "error")
        self.assertEqual(list(Path(self.tmp.name).rglob("escape.md")), [])

    async def test_direct_upload_accepts_photo_and_video(self):
        await self.register()
        for name, content in (("photo.heic", b"photo bytes"), ("video.mov", b"video bytes")):
            with self.subTest(name=name):
                channel, messages = await self.connect()
                channel.send(json.dumps({"type": "start", "name": name, "size": len(content)}))
                self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
                channel.send(content)
                channel.send(json.dumps({"type": "finish"}))
                self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "complete")
                response = await self.client.get("/api/file/download", params={"path": name})
                self.assertEqual(response.content, content)
                await self.peer.close()
                self.peer = None

    async def test_incomplete_upload_does_not_replace_existing_file(self):
        await self.register()
        await self.client.post("/api/file", json={"path": "note.md", "content": "original"})
        channel, messages = await self.connect()
        channel.send(json.dumps({"type": "start", "name": "note.md", "size": 4}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
        channel.send(b"ab")
        channel.send(json.dumps({"type": "finish"}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "error")
        response = await self.client.get("/api/file", params={"path": "note.md"})
        self.assertEqual(response.json()["content"], "original")
        self.assertEqual(list(api.ACCOUNT_STORE.users_dir.rglob(".filespan-upload-*")), [])

    async def test_direct_upload_does_not_replace_existing_media(self):
        await self.register()
        await self.client.post("/api/files/upload", files={"files": ("photo.jpg", b"original")})
        channel, messages = await self.connect()
        channel.send(json.dumps({"type": "start", "name": "photo.jpg", "size": 11}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
        channel.send(b"replacement")
        channel.send(json.dumps({"type": "finish"}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "error")
        response = await self.client.get("/api/file/download", params={"path": "photo.jpg"})
        self.assertEqual(response.content, b"original")

    async def test_relay_candidates_are_rejected(self):
        await self.register()
        response = await self.client.post("/api/direct/offer", json={
            "sdp": "v=0\r\na=candidate:1 1 udp 1 127.0.0.1 1234 typ relay\r\n"
        })
        self.assertEqual(response.status_code, 400)

    async def test_protected_upload_keeps_original_and_working_copy(self):
        await self.register()
        content = b"original photo bytes"
        digest = hashlib.sha256(content).hexdigest()
        paths = []
        for _ in range(2):
            channel, messages = await self.connect(protected=True)
            channel.send(json.dumps({
                "type": "start", "name": "photo.jpg", "size": len(content), "sha256": digest,
            }))
            self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
            channel.send(content)
            channel.send(json.dumps({"type": "finish"}))
            result = json.loads(await asyncio.wait_for(messages.get(), 5))
            self.assertEqual(result["type"], "complete")
            self.assertEqual(result["sha256"], digest)
            paths.append(result["path"])
            response = await self.client.get("/api/file/download", params={"path": result["path"]})
            self.assertEqual(response.content, content)
            await self.peer.close()
            self.peer = None

        self.assertNotEqual(*paths)
        originals = list(Path(self.raw.name).rglob("*.original"))
        records = list(Path(self.raw.name).rglob("*.json"))
        self.assertEqual(len(originals), 2)
        self.assertEqual(len(records), 2)
        self.assertEqual([path.read_bytes() for path in originals], [content, content])
        self.assertEqual((await self.client.get(
            "/api/file/download", params={"path": str(originals[0])}
        )).status_code, 403)
        listed = (await self.client.get("/api/protected/files")).json()["files"]
        self.assertEqual(len(listed), 2)
        await self.client.post("/api/files/upload", files={"files": ("photo.jpg", b"changed")})
        original = await self.client.get(f"/api/protected/file/{listed[0]['id']}")
        self.assertEqual(original.content, content)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://localhost",
            headers={"X-FileSpan-Request": "1"},
        ) as bob:
            await bob.post("/api/account/register", json={
                "email": "bob@example.com", "password": "long enough password"
            })
            self.assertEqual((await bob.get("/api/protected/files")).json()["files"], [])
            self.assertEqual((await bob.get(f"/api/protected/file/{listed[0]['id']}")).status_code, 404)
        damaged = next(path for path in originals if path.stem == listed[0]["id"])
        damaged.chmod(0o600)
        damaged.write_bytes(b"corrupted")
        self.assertEqual((await self.client.get(
            f"/api/protected/file/{listed[0]['id']}"
        )).status_code, 500)

    async def test_protected_checksum_mismatch_never_publishes_files(self):
        await self.register()
        channel, messages = await self.connect(protected=True)
        channel.send(json.dumps({
            "type": "start", "name": "photo.jpg", "size": 3,
            "sha256": hashlib.sha256(b"bad").hexdigest(),
        }))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
        channel.send(b"abc")
        channel.send(json.dumps({"type": "finish"}))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "error")
        self.assertEqual(list(Path(self.raw.name).rglob("*.*")), [])
        self.assertEqual(list(api.ACCOUNT_STORE.users_dir.rglob("photo.jpg")), [])

    async def test_protected_publication_failure_rolls_back_both_copies(self):
        await self.register()
        channel, messages = await self.connect(protected=True)
        content = b"photo"
        channel.send(json.dumps({
            "type": "start", "name": "photo.jpg", "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }))
        self.assertEqual(json.loads(await asyncio.wait_for(messages.get(), 5))["type"], "ready")
        channel.send(content)
        with patch("pymd_editor.server.direct._sync_directory", side_effect=OSError("disk failure")):
            channel.send(json.dumps({"type": "finish"}))
            result = json.loads(await asyncio.wait_for(messages.get(), 5))
        self.assertEqual(result["type"], "error")
        self.assertEqual(list(Path(self.raw.name).rglob("*.*")), [])
        self.assertEqual(list(api.ACCOUNT_STORE.users_dir.rglob("photo.jpg")), [])
