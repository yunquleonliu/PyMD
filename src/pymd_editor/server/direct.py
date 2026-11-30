"""Experimental, account-scoped WebRTC upload transport."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import uuid
from pathlib import Path
from typing import Callable

from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.rtcicetransport import parse_stun_turn_uri

MAX_FILE_SIZE = 64 * 1024 * 1024
MAX_CHUNK_SIZE = 16 * 1024
MAX_PEERS = 8
SESSION_TIMEOUT = 180
logger = logging.getLogger(__name__)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _save_protected_upload(
    temporary: Path, raw_directory: Path, directory: Path, root: Path,
    name: str, expected_hash: str, authorized: Callable[[], bool],
) -> dict[str, str]:
    if not hmac.compare_digest(_file_sha256(temporary), expected_hash):
        raise ValueError("Uploaded file checksum does not match")
    file_id = uuid.uuid4().hex
    raw_path = raw_directory / f"{file_id}.original"
    metadata_path = raw_directory / f"{file_id}.json"
    working_temp = None
    metadata_temp = None
    published: list[Path] = []
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".filespan-upload-", dir=directory, delete=False
        ) as working:
            working_temp = Path(working.name)
            with temporary.open("rb") as source:
                shutil.copyfileobj(source, working, length=1024 * 1024)
            working.flush()
            os.fsync(working.fileno())
        if not hmac.compare_digest(_file_sha256(working_temp), expected_hash):
            raise ValueError("Working copy checksum does not match")
        if not authorized():
            raise PermissionError("Session expired")
        if not directory.is_dir() or not directory.resolve().is_relative_to(root.resolve()):
            raise ValueError("Upload directory is unavailable")

        os.chmod(temporary, 0o400)
        os.link(temporary, raw_path)
        published.append(raw_path)
        candidate = directory / name
        if candidate.exists() or candidate.is_symlink():
            suffix = Path(name).suffix
            candidate = directory / f"{Path(name).stem}-{file_id}{suffix}"
        os.link(working_temp, candidate)
        published.append(candidate)
        relative_path = str(candidate.relative_to(root))
        record = {
            "id": file_id, "original_name": name, "working_path": relative_path,
            "sha256": expected_hash, "size": temporary.stat().st_size,
        }
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=".filespan-upload-",
            dir=raw_directory, delete=False,
        ) as metadata:
            metadata_temp = Path(metadata.name)
            json.dump(record, metadata, ensure_ascii=False)
            metadata.flush()
            os.fsync(metadata.fileno())
        os.link(metadata_temp, metadata_path)
        published.append(metadata_path)
        _sync_directory(raw_directory)
        _sync_directory(directory)
        temporary.unlink()
        return {"name": name, "path": relative_path, "id": file_id, "sha256": expected_hash}
    except (OSError, ValueError, PermissionError):
        for path in reversed(published):
            path.unlink(missing_ok=True)
        raise
    finally:
        if working_temp is not None:
            working_temp.unlink(missing_ok=True)
        if metadata_temp is not None:
            metadata_temp.unlink(missing_ok=True)


class DirectUploadManager:
    def __init__(self, stun_url: str, raw_root: Path | None = None):
        if stun_url:
            parsed = parse_stun_turn_uri(stun_url)
            if parsed["scheme"] != "stun" or not 1 <= parsed["port"] <= 65535:
                raise ValueError("A valid stun: URL is required")
        self.stun_url = stun_url
        self.raw_root = raw_root
        self.peers: set[RTCPeerConnection] = set()

    async def close(self) -> None:
        await asyncio.gather(*(peer.close() for peer in list(self.peers)))

    async def answer(
        self,
        sdp: str,
        root: Path,
        directory: Path,
        allowed_extensions: set[str],
        authorized: Callable[[], bool],
        raw_directory: Path | None = None,
        download_path: Path | None = None,
        download_name: str | None = None,
    ) -> str:
        if len(self.peers) >= MAX_PEERS:
            raise RuntimeError("Too many direct connections")
        if any(" typ relay" in line for line in sdp.splitlines() if line.startswith("a=candidate:")):
            raise ValueError("Relay candidates are not supported")
        servers = [RTCIceServer(urls=self.stun_url)] if self.stun_url else []
        peer = RTCPeerConnection(RTCConfiguration(iceServers=servers))
        self.peers.add(peer)
        upload: dict = {
            "file": None, "path": None, "size": 0, "received": 0,
            "name": None, "state": "new", "channel": None, "expiry": None,
            "sha256": None,
        }

        def cleanup() -> None:
            if upload["file"] is not None:
                upload["file"].close()
                upload["file"] = None
            if upload["path"] is not None:
                Path(upload["path"]).unlink(missing_ok=True)
                upload["path"] = None

        @peer.on("datachannel")
        def on_channel(channel):
            if download_path is not None:
                if (channel.label != "filespan-download" or not channel.ordered
                        or channel.maxRetransmits is not None or channel.maxPacketLifeTime is not None
                        or upload["channel"] is not None):
                    channel.close()
                    return
                upload["channel"] = channel

                async def send_download():
                    try:
                        if not authorized():
                            raise PermissionError("Session expired")
                        path = download_path.resolve(strict=True)
                        if not path.is_relative_to(root.resolve()) or not path.is_file():
                            raise ValueError("File is unavailable")
                        with path.open("rb") as source:
                            size = os.fstat(source.fileno()).st_size
                            if size > MAX_FILE_SIZE:
                                raise ValueError("File exceeds the direct-download size limit")
                            channel.send(json.dumps({"type": "start", "name": download_name or path.name, "size": size}))
                            digest = hashlib.sha256()
                            total = 0
                            while total < size:
                                while channel.bufferedAmount > 512 * 1024:
                                    if channel.readyState != "open":
                                        return
                                    await asyncio.sleep(0.01)
                                if channel.readyState != "open":
                                    return
                                if not authorized():
                                    raise PermissionError("Session expired")
                                chunk = source.read(min(MAX_CHUNK_SIZE, size - total))
                                if not chunk:
                                    raise ValueError("File changed during download")
                                digest.update(chunk)
                                total += len(chunk)
                                channel.send(chunk)
                            if source.read(1):
                                raise ValueError("File changed during download")
                            if not authorized():
                                raise PermissionError("Session expired")
                            channel.send(json.dumps({"type": "complete", "sha256": digest.hexdigest()}))
                    except (OSError, ValueError, PermissionError, sqlite3.Error) as error:
                        if channel.readyState == "open":
                            channel.send(json.dumps({"type": "error", "detail": str(error)}))

                @channel.on("message")
                def on_download_message(message):
                    if upload["state"] != "new" or message != '{"type":"start"}':
                        channel.close()
                        return
                    upload["state"] = "sending"
                    asyncio.create_task(send_download())
                return
            if (channel.label != "filespan-upload" or not channel.ordered
                    or channel.maxRetransmits is not None or channel.maxPacketLifeTime is not None
                    or upload["channel"] is not None):
                channel.close()
                return
            upload["channel"] = channel

            @channel.on("message")
            def on_message(message):
                try:
                    if isinstance(message, bytes):
                        if upload["file"] is None or len(message) > MAX_CHUNK_SIZE:
                            raise ValueError("Unexpected upload chunk")
                        if upload["received"] + len(message) > upload["size"]:
                            raise ValueError("Upload exceeds declared size")
                        upload["file"].write(message)
                        upload["received"] += len(message)
                        return
                    if len(message) > 2048:
                        raise ValueError("Upload command is too large")
                    command = json.loads(message)
                    if not isinstance(command, dict):
                        raise ValueError("Invalid upload command")
                    if command.get("type") == "start" and upload["state"] == "new":
                        if not authorized():
                            raise PermissionError("Session expired")
                        name, size = command.get("name"), command.get("size")
                        if (not isinstance(name, str) or not name or Path(name).name != name
                                or "\\" in name or Path(name).suffix.lower() not in allowed_extensions):
                            raise ValueError("Invalid or unsupported filename")
                        if type(size) is not int or size < 0 or size > MAX_FILE_SIZE:
                            raise ValueError("File exceeds the direct-upload size limit")
                        sha256 = command.get("sha256")
                        if raw_directory is not None and (
                            not isinstance(sha256, str) or len(sha256) != 64
                            or any(ch not in "0123456789abcdef" for ch in sha256)
                        ):
                            raise ValueError("A SHA-256 checksum is required")
                        if not directory.is_dir() or not directory.resolve().is_relative_to(root.resolve()):
                            raise ValueError("Upload directory is unavailable")
                        dest = (directory / name).resolve()
                        if not dest.is_relative_to(root.resolve()):
                            raise ValueError("Destination outside workspace")
                        if raw_directory is not None:
                            if self.raw_root is None or raw_directory.parent != self.raw_root:
                                raise ValueError("Protected storage is unavailable")
                            if raw_directory.is_symlink():
                                raise ValueError("Invalid protected storage")
                            raw_directory.mkdir(mode=0o700, exist_ok=True)
                        upload["file"] = tempfile.NamedTemporaryFile(
                            mode="wb", prefix=".filespan-upload-",
                            dir=raw_directory if raw_directory is not None else directory, delete=False
                        )
                        upload["path"] = upload["file"].name
                        upload["size"], upload["name"] = size, name
                        upload["sha256"] = sha256
                        upload["state"] = "receiving"
                        channel.send(json.dumps({"type": "ready"}))
                    elif command.get("type") == "finish" and upload["state"] == "receiving":
                        if not authorized():
                            raise PermissionError("Session expired")
                        if upload["received"] != upload["size"]:
                            raise ValueError("Upload is incomplete")
                        dest = (directory / upload["name"]).resolve()
                        if not dest.is_relative_to(root.resolve()):
                            raise ValueError("Destination outside workspace")
                        upload["file"].flush()
                        if raw_directory is not None:
                            os.fsync(upload["file"].fileno())
                        upload["file"].close()
                        upload["file"] = None
                        if raw_directory is not None:
                            result = _save_protected_upload(
                                Path(upload["path"]), raw_directory, directory, root,
                                upload["name"], upload["sha256"], authorized,
                            )
                        else:
                            os.link(upload["path"], dest)
                            os.unlink(upload["path"])
                            result = {"name": upload["name"]}
                        upload["path"] = None
                        upload["state"] = "complete"
                        channel.send(json.dumps({"type": "complete", **result}))
                    else:
                        raise ValueError("Unexpected upload command")
                except (ValueError, PermissionError, OSError, sqlite3.Error) as error:
                    logger.warning("Direct upload rejected: %s", error)
                    cleanup()
                    upload["state"] = "failed"
                    channel.send(json.dumps({"type": "error", "detail": str(error)}))

            @channel.on("close")
            def on_close():
                cleanup()

        @peer.on("connectionstatechange")
        async def on_state_change():
            if peer.connectionState in ("failed", "closed"):
                cleanup()
                expiry = upload["expiry"]
                if expiry is not None and expiry is not asyncio.current_task():
                    expiry.cancel()
                await peer.close()
                self.peers.discard(peer)

        async def expire():
            await asyncio.sleep(SESSION_TIMEOUT)
            cleanup()
            await peer.close()
            self.peers.discard(peer)

        success = False
        try:
            await peer.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
            await peer.setLocalDescription(await peer.createAnswer())
            upload["expiry"] = asyncio.create_task(expire())
            assert peer.localDescription is not None
            success = True
            return peer.localDescription.sdp
        finally:
            if not success:
                cleanup()
                await peer.close()
                self.peers.discard(peer)
