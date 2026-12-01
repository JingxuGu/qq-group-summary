"""Read screenshot text locally, within a workspace's usual media access scope."""
import asyncio
import json
import logging
import os

from fastapi import HTTPException

logger = logging.getLogger(__name__)


async def recognize(media, source):
    count = sum(s["type"] == "image" for s in json.loads(source["segments_json"]))
    parts = []
    failed = False
    for index in range(min(count, 3)):
        try:
            spool, _, _ = await media.download(source, index, max_bytes=8 * 1024 * 1024)
            with spool:
                # Leptonica decodes untrusted compressed images in a bounded child.
                process = await asyncio.create_subprocess_exec(
                    "prlimit", "--as=536870912", "--cpu=10", "--", "tesseract",
                    "stdin", "stdout", "-l", "eng+chi_sim",
                    stdin=spool, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                )
                try:
                    output, _ = await asyncio.wait_for(process.communicate(), timeout=15)
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                if process.returncode:
                    raise ValueError("OCR failed")
            words = " ".join(output.decode("utf-8", errors="replace").split())
            if words:
                parts.append(f"图{index+1} {words[:1200]}")
        except (HTTPException, ValueError, OSError, TimeoutError):
            logger.info("Image text unavailable for message %s, image %s", source["id"], index)
            failed = True
    return None if failed and not parts else "\n".join(parts)[:2400]
