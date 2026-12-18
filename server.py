"""MAIL-GPU controller. Run as a single local Uvicorn worker."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import threading
import time
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from ssh_catalog import discover

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "static"
CONFIG = ROOT / "config.json"
LOG = ROOT / "audit.jsonl"
VIEWS = ROOT / "views.json"
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=WEB), name="static")
lock = threading.RLock()
poll_lock = threading.Lock()
targets = {}
views = {}
cache_scope = None
hosts, events = {}, []
cache = None
last_poll = -100.0
scan_started = -100.0


@app.middleware("http")
async def headers(request: Request, call_next):
    host = request.headers.get("host", "")
    if not re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", host):
        return JSONResponse({"detail": "仅限本机访问"}, status_code=400)
    if request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if (origin and origin != f"{request.url.scheme}://{host}") or site not in (
            None,
            "same-origin",
            "none",
        ):
            return JSONResponse({"detail": "不接受跨站请求"}, status_code=403)
        if request.method == "POST" and request.headers.get("x-mail-gpu") != "1":
            return JSONResponse({"detail": "请从本机控制台操作"}, status_code=403)
    response = await call_next(request)
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
            "Referrer-Policy": "no-referrer",
        }
    )
    return response


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/mode")
def mode():
    return {"sudoMode": "direct"}


SUDO_PROMPT = b"MAILGPU_PASSWORD:"
READY = b"MAILGPU_READY\n"
# Supply trusted local code as a fixed argument. Only the verified target UID
# varies. No shell interpolation of request data, passwords, PIDs or commands.
SUDO_CODE = (ROOT / "node_agent.py").read_text("utf8")


def sudo_command(owner_uid):
    if type(owner_uid) is not int or not 1000 <= owner_uid < 65534:
        raise RuntimeError("目标用户不允许跨用户操作")
    # Run as the process owner, never as root. -I -S excludes user/site modules.
    argv = [
        "/usr/bin/sudo", "-k", "-S", "-H", "-p", SUDO_PROMPT.decode(),
        "-u", f"#{owner_uid}", "--", "/usr/bin/python3", "-I", "-S",
        "-c", SUDO_CODE, "--sudo-stop",
    ]
    return (
        "test -x /usr/bin/sudo && test -x /usr/bin/python3 && test -x /usr/bin/nvidia-smi "
        "|| { echo MAILGPU_MISSING; exit 1; }; "
        "exec " + shlex.join(argv) + " 2>&1"
    )


def ssh_args(alias, command):
    return [
        "ssh",
        "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oConnectTimeout=4",
        "-oClearAllForwardings=yes",
        "-oForwardAgent=no",
        alias,
        command,
    ]


def sudo_request(alias, req, secret):
    if alias.startswith("fixed:") or req.get("action") != "signal":
        raise RuntimeError("此连接不支持 sudo")
    if not secret or any(c in secret for c in "\r\n\x00") or len(secret.encode()) > 512:
        raise RuntimeError("请提供单行 sudo 密码")
    caller = req.get("callerUid")
    if type(caller) is not int or caller <= 0 or caller == req.get("ownerUid"):
        raise RuntimeError("请使用非 root SSH 账号操作其他用户的进程")
    # Wait for sudo to prompt and for the one-shot process to confirm its UID.
    # In particular, NOPASSWD is not accepted for this flow.
    try:
        with subprocess.Popen(
            ssh_args(alias, sudo_command(req.get("ownerUid"))),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        ) as child:
            deadline = threading.Timer(20, child.kill)
            deadline.start()
            sent = False
            try:
                tail = b""
                for _ in range(8192):
                    ch = child.stdout.read(1)
                    if not ch:
                        raise RuntimeError(
                            "sudo 验证失败，或账号无权以目标用户身份运行系统 Python"
                            if sent
                            else "SSH 连接失败或 sudo 策略不支持密码验证"
                        )
                    tail = (tail + ch)[-80:]
                    if tail.endswith(b"MAILGPU_MISSING\n"):
                        raise RuntimeError("节点需要 /usr/bin 下的 sudo、python3 和 nvidia-smi")
                    if tail.endswith(SUDO_PROMPT):
                        if sent:
                            raise RuntimeError("sudo 密码错误或验证未通过")
                        sent = True
                        child.stdin.write(secret.encode("utf8") + b"\n")
                        tail = b""
                    if tail.endswith(READY):
                        if not sent:
                            raise RuntimeError("服务器未要求输入密码，已拒绝免密 sudo 操作")
                        break
                else:
                    raise RuntimeError("无法确认 sudo 验证状态")
                out, _ = child.communicate(input=json.dumps(req).encode() + b"\n", timeout=12)
                if child.returncode:
                    raise RuntimeError("无法确认 sudo 执行结果，请刷新核实")
            finally:
                deadline.cancel()
                if child.poll() is None:
                    child.kill()
        result = json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("sudo 请求失败或超时，请刷新核实") from None
    if not isinstance(result, dict) or type(result.get("exited")) is not bool:
        # Never forward arbitrary remote error output to the browser/audit log.
        raise RuntimeError("节点拒绝操作，请检查进程身份、GPU 计算进程归属与 pidfd 支持")
    return result


def remote(alias, req):
    # Only aliases from the local admin's configuration. No shell or user-supplied remote command.
    fixed = alias.startswith("fixed:")
    alias = alias.removeprefix("fixed:")
    payload = json.dumps(req).encode() + b"\n"
    if not fixed:
        code = (ROOT / "node_agent.py").read_text("utf8").split('if __name__ == "__main__":')[0]
        payload = (code + f"\nprint(json.dumps(main({payload!r}), ensure_ascii=True))\n").encode()
    cmd = ssh_args(alias, "labgpu-node" if fixed else "python3 -I -")
    try:
        p = subprocess.run(cmd, input=payload, capture_output=True, timeout=12)
        if p.returncode:
            err = p.stderr.decode(errors="replace")
            for keyword, msg in [
                ("Permission denied", "SSH 密钥认证失败"),
                ("Host key", "SSH 主机密钥未验证"),
                ("not found", "找不到节点程序或 Python 3"),
            ]:
                if keyword in err:
                    raise RuntimeError(msg)
            raise RuntimeError("SSH 连接或节点程序失败")
        reply = json.loads(p.stdout)
        if "error" in reply:
            raise RuntimeError(str(reply["error"])[:200])
        return reply
    except subprocess.TimeoutExpired:
        raise RuntimeError("节点请求超时，请刷新确认状态")
    except (ValueError, OSError):
        raise RuntimeError("请检查 OpenSSH 和节点返回格式")


def fetch(pair):
    name, alias = pair
    try:
        snapshot = remote(alias, {"action": "snapshot"})
        cards = snapshot["cards"]
        login_uid = snapshot.get("loginUid")
        if not isinstance(cards, list) or not cards:
            raise ValueError()
        for c in cards:
            for p in c["procs"]:
                if type(p["pid"]) is not int or not isinstance(p["tag"], str):
                    raise ValueError()
                # Fail closed for older nodes with no verified caller identity.
                uid = p.get("uid")
                eligible = (
                    type(uid) is int
                    and 1000 <= uid < 65534
                    and type(login_uid) is int
                    and login_uid > 0
                    and p["pid"] > 1
                    and bool(p["tag"])
                )
                p["allowed"] = bool(eligible and p.get("allowed") and uid == login_uid)
                p["sudoRequired"] = bool(
                    eligible
                    and p.get("sudoRequired")
                    and uid != login_uid
                    and not alias.startswith("fixed:")
                )
                if p["sudoRequired"]:
                    p["login"] = snapshot.get("login") or str(login_uid)
                    p["callerUid"] = login_uid
                    p["alias"] = alias
        return dict(name=name, cards=cards)
    except RuntimeError as e:
        return dict(name=name, cards=[], error=str(e))
    except Exception:
        return dict(name=name, cards=[], error="节点数据格式不正确")


def inventory():
    # Existing hosts and restricted fixed: routes always take precedence.
    options = hosts.copy()
    defaults = hosts.keys()
    aliases, note = discover()
    reserved = {a.removeprefix("fixed:").casefold() for a in hosts.values()}
    reserved.update(n.casefold() for n in hosts)
    options.update((a, a) for a in aliases if a.casefold() not in reserved)
    result = []
    saved = views.get("_local")
    if saved is None and views:
        # Reuse an unambiguous earlier selection; never merge several operators’ hosts.
        saved = next(iter(views.values())) if len(views) == 1 else []
    for name, route in options.items():
        key = hashlib.sha256(json.dumps([name, route]).encode()).hexdigest()
        result.append(
            dict(
                id=key,
                name=name,
                alias=route.removeprefix("fixed:"),
                source="平台配置" if name in hosts else "SSH config",
                enabled=name in defaults if saved is None else key in saved,
            )
        )
    return options, result, note


def active():
    options, records, _ = inventory()
    return {r["name"]: options[r["name"]] for r in records if r["enabled"]}


@app.get("/api/servers")
def servers():
    with lock:
        _, records, note = inventory()
        return dict(items=records, note=note)


class Selection(BaseModel):
    ids: list[str] = Field(max_length=4096)


@app.post("/api/servers")
def choose(data: Selection):
    global cache
    with lock:
        _, records, _ = inventory()
        keys = set(data.ids)
        if not keys.issubset({r["id"] for r in records}):
            raise HTTPException(409, "服务器列表已变化，请重新读取")
        selection = sorted(keys)
        temp = VIEWS.with_suffix(".tmp")
        try:
            temp.write_text(
                json.dumps({**views, "_local": selection}, ensure_ascii=False, indent=2), "utf8"
            )
            temp.chmod(0o600)
            temp.replace(VIEWS)
        except OSError:
            raise HTTPException(500, "无法保存选择，请检查管理端目录写入权限")
        views["_local"] = selection
        targets.clear()
        cache = None
        return {"count": len(keys)}


@app.get("/api/state")
def refresh():
    global cache, last_poll, cache_scope, scan_started
    with poll_lock:
        with lock:
            selected = active()
            # Coalesce nearby requests without reusing a snapshot on the next refresh tick.
            started = time.monotonic()
            if cache is not None and cache_scope == selected and started - scan_started < 0.75:
                return cache
        with ThreadPoolExecutor(max_workers=16) as pool:
            data = list(pool.map(fetch, selected.items()))
        fresh = {}
        for host in data:
            for card in host["cards"]:
                for p in card["procs"]:
                    tag = p.pop("tag")
                    key = hashlib.sha256(
                        json.dumps(
                            [host["name"], selected[host["name"]], card["uuid"], p["pid"], tag]
                        ).encode()
                    ).hexdigest()
                    p["key"] = key
                    if (p["allowed"] or p.get("sudoRequired")) and tag:
                        fresh[key] = (
                            host["name"],
                            card["uuid"],
                            p["pid"],
                            tag,
                            p["user"],
                            card["index"],
                            bool(p.get("sudoRequired")),
                            p.get("callerUid"),
                            p.get("uid"),
                            p.get("login"),
                        )
        with lock:
            if selected != active():
                raise HTTPException(409, "服务器选择已更新，请刷新")
            scan_started = started
            cache_scope = selected
            cache = {"hosts": data, "time": int(time.time() * 1000)}
            last_poll = time.monotonic()
            targets.clear()
            targets.update(fresh)
            return cache


def audit(item):
    row = dict(item, time=int(time.time() * 1000))
    with lock:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        events.insert(0, row)
        del events[200:]


@app.get("/api/events")
def history():
    with lock:
        return list(events)


@app.exception_handler(RequestValidationError)
async def safe_validation(request: Request, exc: RequestValidationError):
    if request.url.path.rstrip("/") == "/api/stop":
        return JSONResponse({"detail": "终止请求格式错误"}, status_code=422)
    return await request_validation_exception_handler(request, exc)


class Stop(BaseModel):
    key: str = Field(min_length=64, max_length=64)
    pid: int = Field(gt=1)
    sig: Literal["TERM", "KILL"]
    password: SecretStr | None = Field(default=None, repr=False)


@app.post("/api/stop")
def stop(data: Stop):
    global cache
    with lock:
        target = targets.get(data.key)
        if (
            not target
            or target[2] != data.pid
            or time.monotonic() - last_poll > 45
            or cache_scope != active()
        ):
            raise HTTPException(409, "目标已变化或数据过期，请刷新后重试")
        selected = cache_scope
        name, uuid, pid, tag, owner, index, privileged, caller, uid, login = target
        if privileged and (not data.password or not data.password.get_secret_value()):
            raise HTTPException(403, "需要本次操作的 sudo 密码")
        if data.password is not None and not privileged:
            raise HTTPException(409, "目标不需要 sudo 密码，请刷新")
        for key, value in list(targets.items()):
            if value[0] == name and value[2] == pid:
                del targets[key]
    actor = f"{login} · sudo" if privileged else "本机"
    item = dict(actor=actor, host=name, gpu=index, user=owner, pid=pid, sig=data.sig)
    audit(dict(item, result="已请求"))
    try:
        req = dict(action="signal", uuid=uuid, pid=pid, tag=tag, sig=data.sig)
        if privileged:
            req.update(callerUid=caller, ownerUid=uid)
            reply = sudo_request(selected[name], req, data.password.get_secret_value())
        else:
            reply = remote(selected[name], req)
        exited = reply.get("exited") is True
        result = "进程已退出" if exited else "信号已发送，尚未确认退出"
        audit(dict(item, result=result))
        return {"message": result}
    except RuntimeError as e:
        audit(dict(item, result=str(e)))
        raise HTTPException(409, str(e))
    finally:
        with poll_lock, lock:
            cache = None
            targets.clear()


def dashboard_running(port, *, legacy=False):
    """Verify the local dashboard and its sudo capability before opening it."""
    from http.client import HTTPConnection, HTTPException as HTTPError

    conn = HTTPConnection("127.0.0.1", port, timeout=1.5)
    try:
        conn.request("GET", "/api/mode")
        response = conn.getresponse()
        info = json.loads(response.read(2048))
        if response.status != 200 or not isinstance(info, dict):
            return False
        if info.get("sudoMode") != (None if legacy else "direct"):
            return False
        conn.request("GET", "/")
        response = conn.getresponse()
        return response.status == 200 and b"<title>MAIL-GPU" in response.read(16384)
    except (HTTPError, OSError, ValueError):
        return False
    finally:
        conn.close()


def open_dashboard(port, *, wait=False):
    import webbrowser

    url = f"http://127.0.0.1:{port}/"
    deadline = time.monotonic() + (20 if wait else 0)
    while not dashboard_running(port):
        if not wait:
            return False
        if time.monotonic() >= deadline:
            print(f"未能确认服务就绪，请检查启动信息。地址为 {url}", flush=True)
            return False
        time.sleep(0.2)
    print(f"MAIL-GPU  {url}", flush=True)
    try:
        if webbrowser.open(url, new=2):
            return True
    except (OSError, webbrowser.Error):
        pass
    print(f"未能打开默认浏览器，请手动访问 {url}", flush=True)
    if not wait:
        raise SystemExit(1)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int)
    parser.add_argument("--open", action="store_true", help="Open the dashboard in the default browser")
    args = parser.parse_args()
    port = args.port or 8867
    if args.open and not args.port and dashboard_running(port, legacy=True):
        print("8867 上的旧版仍在运行，本次使用 8868 打开新版。请勿同时操作两个版本。", flush=True)
        port = 8868
    if args.open and open_dashboard(port):
        raise SystemExit(0)
    cfg = json.loads(CONFIG.read_text("utf8")) if CONFIG.exists() else {}
    hosts = cfg.get("hosts", {})
    if VIEWS.exists():
        views = json.loads(VIEWS.read_text("utf8"))
    if not all(
        re.fullmatch(r"(?:fixed:)?[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", a) for a in hosts.values()
    ):
        raise SystemExit("Check hosts in config.json. Use simple SSH aliases.")
    if LOG.exists():
        from collections import deque

        with LOG.open(encoding="utf8") as f:
            events = [json.loads(s) for s in reversed(deque(f, 200))]
    if args.open:
        print("请保持此窗口开启。按 Ctrl+C 停止本地服务。", flush=True)
        threading.Thread(
            target=open_dashboard, args=(port,), kwargs={"wait": True}, daemon=True
        ).start()
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        proxy_headers=False,
        access_log=False,
    )
