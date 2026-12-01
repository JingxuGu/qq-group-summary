"""Create isolated config and request loopback-only services via a narrow local broker."""
import asyncio
import json
import os
import secrets
import tempfile
import shutil
from pathlib import Path

import yaml
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
SOCKET = "/run/folio-provision.sock"


def backend_port(uid):
    if not 1 <= uid < 1000:
        raise ValueError("Account limit reached")
    return 18765 if uid == 1 else 20000 + uid


def prepare(data, uid):
    port = backend_port(uid)
    if uid == 1:
        raise ValueError("Owner workspace already exists")
    parent = data / "workspaces"
    parent.mkdir(mode=0o700,exist_ok=True)
    dest = parent / str(uid)
    if not dest.exists():
        temp = Path(tempfile.mkdtemp(dir=parent))
        try:
            cfg = yaml.safe_load((ROOT/"config.example.yaml").read_text())
            cfg["app"].update({"host":"127.0.0.1","port":port,"napcat_webui_url":f"http://127.0.0.1:{23000+uid}/webui"})
            (temp/"config.yaml").write_text(yaml.safe_dump(cfg))
            env = {"MESSAGE_INGEST_TOKEN":secrets.token_hex(32),"ONEBOT_ACCESS_TOKEN":secrets.token_hex(32),
                   "NAPCAT_WEBUI_TOKEN":secrets.token_hex(32),"SUMMARY_API_ROOT":f"http://127.0.0.1:{port}/api/v1",
                   "NAPCAT_ONEBOT_WS_URL":f"ws://127.0.0.1:{25000+uid}"}
            (temp/"backend.key").write_text(secrets.token_hex(32))
            (temp/".env").write_text("".join(f"{k}={v}\n" for k,v in env.items()))
            try:
                temp.rename(dest)
            except OSError:
                if not dest.is_dir():
                    raise
        finally:
            if temp.exists():
                shutil.rmtree(temp)
    return dotenv_values(dest/".env")


async def provision(data, uid, qq=False):
    env = prepare(data,uid)
    r,w = await asyncio.wait_for(asyncio.open_unix_connection(SOCKET),5)
    try:
        request={"uid":uid,"qq":qq,"ws":env["ONEBOT_ACCESS_TOKEN"],"web":env["NAPCAT_WEBUI_TOKEN"]}
        w.write(json.dumps(request).encode()+b"\n")
        await w.drain()
        if await asyncio.wait_for(r.readline(),90) != b"ok\n":
            raise RuntimeError("Workspace service could not be started")
    finally:
        w.close()
        await w.wait_closed()
