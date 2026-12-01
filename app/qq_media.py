"""Resolve retained QQ message images using this workspace's OneBot connection."""
import asyncio
import json
from tempfile import SpooledTemporaryFile
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException


def qq_image_url(value):
    url = urlsplit(value)
    if (url.scheme not in {"http", "https"} or url.username is not None or url.password is not None
            or url.port not in (None, 80, 443)
            or url.hostname not in {"multimedia.nt.qq.com.cn", "gchat.qpic.cn", "c2cpicdw.qpic.cn"}):
        raise ValueError("Unsupported QQ image host")
    return urlunsplit(("https", url.hostname, url.path, url.query, ""))


def image_type(prefix):
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if prefix.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if prefix.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Unsupported image data")


class QQMedia:
    def __init__(self, env):
        self.url = env.get("NAPCAT_ONEBOT_WS_URL", "ws://127.0.0.1:3001")
        self.token = env.get("ONEBOT_ACCESS_TOKEN", "")
        self.downloads = asyncio.Semaphore(4)

    async def image_url(self, source, index):
        headers = {"Authorization": "Bearer " + self.token} if self.token else {}
        async with connect(self.url, additional_headers=headers, open_timeout=5, close_timeout=1) as ws:
            await ws.send(json.dumps({"action":"get_msg", "params":{"message_id":int(source["qq_message_id"])},
                                      "echo":"original-image"}))
            async for raw in ws:
                packet = json.loads(raw)
                if packet.get("echo") != "original-image":
                    continue
                data = packet.get("data") or {}
                if (packet.get("retcode") != 0 or str(data.get("group_id")) != source["qq_group_id"]
                        or str(data.get("message_id")) != source["qq_message_id"]
                        or str(data.get("user_id")) != source["sender_id"]):
                    break
                images = [s["data"] for s in data["message"] if s["type"] == "image"]
                if index < len(images):
                    return qq_image_url(images[index]["url"])
                break
        raise ValueError("Original message unavailable")

    async def download(self, source, index, *, max_bytes):
        spool = SpooledTemporaryFile(max_size=1024*1024)
        try:
            async with self.downloads, asyncio.timeout(45):
                url = await self.image_url(source, index)
                async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
                    for _ in range(4):
                        async with client.stream("GET", url) as response:
                            if response.is_redirect:
                                url = qq_image_url(urljoin(url, response.headers["location"]))
                                continue
                            response.raise_for_status()
                            async for chunk in response.aiter_bytes(65536):
                                if spool.tell() + len(chunk) > max_bytes:
                                    raise ValueError("Image too large")
                                spool.write(chunk)
                            break
            size = spool.tell()
            spool.seek(0)
            mime = image_type(spool.read(16))
            spool.seek(0)
            return spool, size, mime
        except (ValueError, KeyError, TypeError, OSError, TimeoutError, WebSocketException, httpx.HTTPError) as exc:
            spool.close()
            raise HTTPException(502, "QQ could not provide this original image.") from exc
        except BaseException:
            spool.close()
            raise

    async def original(self, source, index):
        spool, size, mime = await self.download(source, index, max_bytes=100 * 1024 * 1024)
        return StreamingResponse(iter(lambda:spool.read(65536), b""), media_type=mime,
                                     headers={"Content-Length":str(size), "Cache-Control":"private, no-store",
                                              "X-Content-Type-Options":"nosniff"},
                                     background=BackgroundTask(spool.close))
