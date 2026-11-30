"""Exercise direct transfers against an isolated FileSpan test server."""

import asyncio
import hashlib
import json
import secrets

import httpx
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription


async def connect(client, path=None):
    response = await client.get("/api/direct/config")
    response.raise_for_status()
    servers = [RTCIceServer(**server) for server in response.json()["ice_servers"]]
    peer = RTCPeerConnection(RTCConfiguration(iceServers=servers))
    channel = peer.createDataChannel("filespan-download" if path else "filespan-upload")
    opened = asyncio.Event()
    messages = asyncio.Queue()
    channel.on("open", opened.set)
    channel.on("message", messages.put_nowait)
    await peer.setLocalDescription(await peer.createOffer())
    response = await client.post("/api/direct/offer", json={
        "sdp": peer.localDescription.sdp, "download_path": path,
    })
    response.raise_for_status()
    await peer.setRemoteDescription(RTCSessionDescription(**response.json()))
    await asyncio.wait_for(opened.wait(), 30)
    pairs = peer.sctp.transport.transport._connection._nominated
    if not pairs:
        raise RuntimeError("No nominated ICE candidate pair")
    for pair in pairs.values():
        local, remote = pair.local_candidate, pair.remote_candidate
        if "relay" in (local.type, remote.type):
            raise RuntimeError("A relayed candidate was selected")
        print(f"ICE: {local.type} {local.host}:{local.port} -> {remote.type} {remote.host}:{remote.port}")
    return peer, channel, messages


async def main():
    content = secrets.token_bytes(128 * 1024)
    digest = hashlib.sha256(content).hexdigest()
    async with httpx.AsyncClient(base_url="http://127.0.0.1:18766", timeout=60,
                                 headers={"X-FileSpan-Request": "1"}) as client:
        response = await client.post("/api/account/register", json={
            "email": f"wan-{secrets.token_hex(12)}@example.com",
            "password": secrets.token_urlsafe(24),
        })
        response.raise_for_status()
        peer, channel, messages = await connect(client)
        try:
            channel.send(json.dumps({"type": "start", "name": "wan-test.md", "size": len(content)}))
            assert json.loads(await asyncio.wait_for(messages.get(), 30))["type"] == "ready"
            for offset in range(0, len(content), 16384):
                channel.send(content[offset:offset + 16384])
            channel.send(json.dumps({"type": "finish"}))
            assert json.loads(await asyncio.wait_for(messages.get(), 30))["type"] == "complete"
            print(f"Upload: {len(content)} bytes")
        finally:
            await peer.close()

        peer, channel, messages = await connect(client, "wan-test.md")
        try:
            channel.send('{"type":"start"}')
            start = json.loads(await asyncio.wait_for(messages.get(), 30))
            assert start["type"] == "start" and start["size"] == len(content)
            chunks = []
            while True:
                message = await asyncio.wait_for(messages.get(), 30)
                if isinstance(message, str):
                    result = json.loads(message)
                    break
                chunks.append(message)
            assert result["type"] == "complete"
            assert result["sha256"] == digest
            assert hashlib.sha256(b"".join(chunks)).hexdigest() == digest
            print(f"Download: {sum(map(len, chunks))} bytes; SHA-256 verified")
        finally:
            await peer.close()


if __name__ == "__main__":
    asyncio.run(main())