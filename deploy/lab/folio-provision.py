"""Root-owned socket helper. Only fixed units, a pinned image, and named Docker volumes."""
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.request

IMAGE = "sha256:039f78c89e67e0403d9cf11f7acda1ace7cf9564456c5db65ba67aa1f52fce7e"


def command(*argv, data=None):
    return subprocess.run(argv, input=data, check=True, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL,timeout=60)


def setup(req):
    uid = req["uid"]
    if type(uid) != int or not 2 <= uid < 1000 or type(req["qq"]) != bool:
        raise ValueError()
    if not all(isinstance(req[k],str) and re.fullmatch("[a-f0-9]{64}",req[k]) for k in ("web","ws")):
        raise ValueError()
    command("systemctl","enable","--now",f"folio-workspace@{uid}.service")
    if req["qq"]:
        name=f"folio-qq-{uid}"
        found=subprocess.run(["docker","container","inspect",name],capture_output=True).returncode==0
        if not found:
            command("docker","create","--name",name,"--label","folio.managed=1",
                    "--restart","unless-stopped","--memory","2g","--cpus","1.5","--pids-limit","600",
                    "--log-opt","max-size=10m","--log-opt","max-file=2",
                    "-p",f"127.0.0.1:{23000+uid}:6099","-p",f"127.0.0.1:{25000+uid}:3001",
                    "-v",f"{name}-config:/app/napcat/config","-v",f"{name}-session:/app/.config/QQ",
                    "-e","NAPCAT_UID=1000","-e","NAPCAT_GID=1000",IMAGE)
        # Seed only a newly created instance (or resume after interrupted creation).
        if not os.path.exists(f"/var/lib/folio-provision/{uid}.ready"):
            files={"webui.json":{"host":"0.0.0.0","port":6099,"token":req["web"],"loginRate":3},
                   "onebot11.json":{"network":{"httpServers":[],"httpSseServers":[],"httpClients":[],
                      "websocketClients":[],"plugins":[],"websocketServers":[{
                          "enable":True,"name":"ws","host":"0.0.0.0","port":3001,"token":req["ws"],
                          "enableForcePushEvent":True,"reportSelfMessage":False,"messagePostFormat":"array",
                          "debug":False,"heartInterval":30000}]}}}
            stream=io.BytesIO()
            with tarfile.open(fileobj=stream,mode="w") as tar:
                for path,doc in files.items():
                    content=json.dumps(doc).encode()
                    entry=tarfile.TarInfo(path);entry.mode=0o600;entry.size=len(content)
                    tar.addfile(entry,io.BytesIO(content))
            command("docker","cp","-",name+":/app/napcat/config",data=stream.getvalue())
            open(f"/var/lib/folio-provision/{uid}.ready","a").close()
        command("docker","start",name)
        command("systemctl","enable","--now",f"folio-bridge@{uid}.service")
    op=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(25):
        try:
            with op.open(f"http://127.0.0.1:{20000+uid}/health/ready",timeout=1) as r:
                if r.status==200:return
        except OSError:pass
        time.sleep(.2)
    raise RuntimeError("workspace not ready")


if __name__=="__main__":
    try:
        req=json.loads(sys.stdin.buffer.readline(1024))
        os.makedirs("/var/lib/folio-provision",mode=0o700,exist_ok=True)
        with open("/var/lib/folio-provision/lock","a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            setup(req)
        print("ok")
    except Exception:
        print("error")
