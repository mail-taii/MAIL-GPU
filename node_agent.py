"""Linux GPU host helper. Read one request on stdin and exit. No network listener."""

import hashlib
import json
import os
import re
import signal
import sys
import time
from pathlib import Path

# Set to False on hosts dedicated to monitoring.
ALLOW_SIGNALS = True
MIN_UID = 1000


def metric(value, divisor=1):
    try:
        value = int(value)
        return round(value / divisor) if 0 <= value < 2**60 else None
    except (ValueError, TypeError, OverflowError):
        return None


def redact(args):
    sensitive = re.compile(
        r"password|passwd|secret|token|api[-_]?key|credential|authorization", re.I
    )
    out = []
    mask_next = False
    for s in args:
        if mask_next:
            out.append("••••")
            mask_next = False
        elif sensitive.search(s.split("=", 1)[0]):
            out.append(s.split("=", 1)[0] + ("=••••" if "=" in s else ""))
            mask_next = "=" not in s
        else:
            out.append(re.sub(r"(://[^/\s:@]+:)[^@\s]+@", r"\1••••@", s))
    return " ".join(out)[:2048]


def identity(pid):
    import pwd

    base = Path("/proc") / str(pid)

    def start():
        return (base / "stat").read_bytes().rsplit(b")", 1)[1].split()[19].decode()

    first = start()
    ids = next(
        line.split()[1:]
        for line in (base / "status").read_bytes().splitlines()
        if line.startswith(b"Uid:")
    )
    uid = int(ids[0])
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = f"uid:{uid}"
    with (base / "cmdline").open("rb") as stream:
        raw = stream.read(131072)
    cmd = redact(raw.decode("utf8", "replace").rstrip("\0").split("\0"))
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if first != start() or not cmd.strip():
        raise ProcessLookupError()
    tag = hashlib.sha256(f"{boot}:{first}:{pid}:{ids}".encode() + raw).hexdigest()
    eligible = (
        ALLOW_SIGNALS
        and pid > 1
        and uid != 0
        and MIN_UID <= uid < 65534
        and len(set(ids)) == 1
        and hasattr(os, "pidfd_open")
        and hasattr(signal, "pidfd_send_signal")
    )
    age = int(
        float(Path("/proc/uptime").read_text().split()[0]) - int(first) / os.sysconf("SC_CLK_TCK")
    )
    own = uid == os.geteuid()
    return dict(
        pid=pid,
        user=user,
        cmd=cmd,
        tag=tag,
        age=max(0, age),
        uid=uid,
        allowed=eligible and own,
        sudoRequired=eligible and not own,
    )


# Ported from Tongzh-SEU/RackTop src-tauri/src/collector.rs (GPL-3.0).
# Modified 2026-12-18 for MAIL-GPU. See NOTICE.md.
def query_smi(kind, variants, *, program="nvidia-smi"):
    import csv
    import subprocess

    for fields in variants:
        try:
            res = subprocess.run(
                [program, "--query-" + kind + "=" + fields, "--format=csv,noheader,nounits"],
                capture_output=True,
                timeout=4,
                env=dict(os.environ, LC_ALL="C"),
            )
        except FileNotFoundError:
            raise RuntimeError("节点缺少 nvidia-smi，请检查 NVIDIA 驱动")
        if res.returncode == 0:
            return list(
                csv.reader(res.stdout.decode(errors="replace").splitlines(), skipinitialspace=True)
            )
    raise RuntimeError("nvidia-smi 查询失败：" + kind)


class SmiCard:
    def __init__(self, fields):
        self.index = int(fields[0])
        self.fields = fields
        self.jobs = {}

    def uuid(self):
        return self.fields[2]

    def processes(self):
        return self.jobs


def racktop_devices():
    rows = query_smi(
        "gpu", ["index,name,uuid,utilization.gpu,memory.used,memory.total,temperature.gpu"]
    )
    cards = {row[2]: SmiCard(row) for row in rows if row}
    jobs = query_smi(
        "compute-apps",
        ["gpu_uuid,pid,process_name,used_gpu_memory", "gpu_uuid,pid,process_name,used_memory"],
    )
    for row in jobs:
        if not row:
            continue
        if len(row) < 4 or row[0] not in cards:
            raise RuntimeError("GPU UUID 无法匹配，请检查 MIG 配置")
        cards[row[0]].jobs[int(row[1])] = metric(row[-1])
    return list(cards.values())


def devices():
    try:
        from nvitop import Device
    except ImportError:
        result = racktop_devices()
    else:
        result = Device.all()
    if not result:
        raise RuntimeError("未发现 GPU，请检查 NVIDIA 驱动与 NVML")
    return result


def cpu_sample(pid):
    try:
        # Fields after the last ')' begin at field 3. Ignore child CPU time.
        fields = (Path("/proc") / str(pid) / "stat").read_bytes().rsplit(b")", 1)[1].split()
        return fields[19], int(fields[11]) + int(fields[12]), time.monotonic()
    except (OSError, ValueError, IndexError):
        return None


def cpu_percent(first, last, hz):
    if not first or not last or first[0] != last[0] or hz <= 0:
        return None
    ticks = last[1] - first[1]
    elapsed = last[2] - first[2]
    if ticks < 0 or elapsed <= 0:
        return None
    return round(100 * ticks / (hz * elapsed), 1)


def sm_percent(value):
    value = metric(value)
    return value if value is not None and value <= 100 else None


def pmon_usage():
    import subprocess

    try:
        result = subprocess.run(
            ["nvidia-smi", "pmon", "-s", "u", "-c", "1"],
            capture_output=True, timeout=2.5, env=dict(os.environ, LC_ALL="C"),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if result.returncode:
        return {}
    usage = {}
    # The driver may add columns. Read GPU index, PID and SM by header name.
    columns = None
    for line in result.stdout.decode(errors="replace").splitlines():
        line = line.strip()
        if line.startswith("#"):
            names = line.lstrip("#").lower().split()
            if "pid" in names:
                columns = [names.index(k) for k in ("gpu", "pid", "sm")] if {"gpu", "sm"} <= set(names) else None
            continue
        if columns:
            fields = line.split()
            try:
                gpu, pid, sm = (fields[i] for i in columns)
                usage[int(gpu), int(pid)] = sm_percent(sm)
            except (ValueError, IndexError):
                continue
    return usage


def add_usage(cards, first):
    rows = [(c["index"], p) for c in cards for p in c["procs"]]
    if not rows:
        return
    # One sampling interval per host, shared by every process and GPU.
    start = time.monotonic()
    fallback = pmon_usage() if any(p["gpuUtil"] is None for _, p in rows) else {}
    cpu = {}
    if any(first.values()):
        remaining = 0.35 - (time.monotonic() - start)
        if remaining > 0:
            time.sleep(remaining)
        hz = os.sysconf("SC_CLK_TCK")
        cpu = {pid: cpu_percent(sample, cpu_sample(pid), hz) for pid, sample in first.items()}
    for gpu, proc in rows:
        pid = proc["pid"]
        if proc["gpuUtil"] is None:
            proc["gpuUtil"] = fallback.get((gpu, pid))
        proc["cpuUtil"] = cpu.get(pid)


def snapshot():
    cards = []
    first = {}
    for dev in devices():
        processes = []
        is_smi = isinstance(dev, SmiCard)
        for pid, task in dev.processes().items():
            if pid not in first:
                first[pid] = cpu_sample(pid)
            try:
                proc = identity(pid)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except (OSError, ValueError, IndexError, StopIteration):
                proc = dict(
                    pid=pid, user="不可见", cmd="没有读取权限", tag="", age=None, allowed=False
                )
            proc["mem"] = task if is_smi else metric(task.gpu_memory(), 2**20)
            proc["gpuUtil"] = None
            if not is_smi:
                try:
                    proc["gpuUtil"] = sm_percent(task.gpu_sm_utilization())
                except (AttributeError, OSError, RuntimeError, ValueError, TypeError):
                    pass
            processes.append(proc)
        if is_smi:
            if os.geteuid() == 0:
                for p in processes:
                    p["allowed"] = False
            f = dev.fields
            cards.append(
                dict(
                    index=dev.index,
                    uuid=dev.uuid(),
                    model=f[1],
                    used=metric(f[4]),
                    total=metric(f[5]),
                    util=metric(f[3]),
                    temp=metric(f[6]),
                    procs=processes,
                )
            )
            continue
        cards.append(
            dict(
                index=int(dev.index),
                uuid=str(dev.uuid()),
                model=str(dev.name()),
                used=metric(dev.memory_used(), 2**20),
                total=metric(dev.memory_total(), 2**20),
                util=metric(dev.gpu_utilization()),
                temp=metric(dev.temperature()),
                procs=processes,
            )
        )
    add_usage(cards, first)
    import getpass

    try:
        import pwd

        login = pwd.getpwuid(os.geteuid()).pw_name
    except (ImportError, KeyError, AttributeError):
        login = getpass.getuser()
    return {"cards": cards, "login": login, "loginUid": getattr(os, "geteuid", lambda: None)()}


def terminate(req, *, privileged=False):
    pid = req["pid"]
    if type(pid) is not int or pid <= 1 or req["sig"] not in ("TERM", "KILL"):
        raise ValueError("请求无效")
    if (
        not ALLOW_SIGNALS
        or not hasattr(os, "pidfd_open")
        or not hasattr(signal, "pidfd_send_signal")
    ):
        raise PermissionError()
    # Pin the kernel process before querying GPU membership. Never fall back to kill(pid).
    fd = os.pidfd_open(pid)
    try:
        if privileged:
            caller = os.environ.get("SUDO_UID", "")
            owner = os.geteuid()
            if (
                not MIN_UID <= owner < 65534
                or not caller.isdecimal()
                or int(caller) <= 0
                or int(caller) != req.get("callerUid")
                or owner != req.get("ownerUid")
                or owner == int(caller)
            ):
                raise PermissionError()
            # No third-party modules or installation required for a sudo action.
            rows = query_smi("compute-apps", ["gpu_uuid,pid"], program="/usr/bin/nvidia-smi")
            if not any(len(row) == 2 and row == [req["uuid"], str(pid)] for row in rows):
                raise RuntimeError("无法确认此 GPU 上的计算进程，请刷新")
        else:
            dev = next((d for d in devices() if str(d.uuid()) == req["uuid"]), None)
            if dev is None or pid not in dev.processes():
                raise RuntimeError("目标已离开此 GPU，请刷新")
        proc = identity(pid)
        if not proc["allowed"] or (privileged and proc["uid"] != owner):
            raise PermissionError()
        if not req["tag"] or proc["tag"] != req["tag"]:
            raise RuntimeError("进程身份已改变，操作已取消")
        signal.pidfd_send_signal(fd, signal.SIGTERM if req["sig"] == "TERM" else signal.SIGKILL)
        import select

        poll = select.poll()
        poll.register(fd, select.POLLIN)
        return {"exited": bool(poll.poll(1200))}
    finally:
        os.close(fd)


def main(payload=None, *, privileged=False):
    try:
        req = json.loads(payload or sys.stdin.buffer.readline(4097))
        if privileged:
            if req.get("action") != "signal":
                raise PermissionError()
            return terminate(req, privileged=True)
        if req["action"] == "snapshot":
            return snapshot()
        if req["action"] == "signal":
            return terminate(req)
        raise ValueError("未知请求")
    except PermissionError:
        return {"error": "节点没有操作权限或未启用安全终止"}
    except (ProcessLookupError, FileNotFoundError):
        return {"error": "进程已退出或节点文件不可用，请刷新"}
    except ImportError:
        return {"error": "节点缺少依赖，请检查 nvitop 环境"}
    except RuntimeError as exc:
        return {"error": str(exc)[:180]}
    except Exception as exc:
        return {"error": "节点采集或执行失败：" + type(exc).__name__}


if __name__ == "__main__":
    if sys.argv[1:] == ["--sudo-stop"]:
        if not MIN_UID <= os.geteuid() < 65534 or not os.environ.get("SUDO_UID"):
            sys.exit(1)
        print("MAILGPU_READY", flush=True)
        print(json.dumps(main(privileged=True), ensure_ascii=True))
    else:
        print(json.dumps(main(), ensure_ascii=True))
