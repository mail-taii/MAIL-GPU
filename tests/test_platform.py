from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

import node_agent as node
import server as app


class NodeTests(unittest.TestCase):
    def test_nvitop(self):
        device = MagicMock(index=2)
        device.uuid.return_value = "GPU-abc"
        device.name.return_value = "A100"
        device.temperature.return_value = 45
        device.memory_used.return_value = 1024 * 1024
        device.memory_total.return_value = 4096 * 1024 * 1024
        device.gpu_utilization.return_value = 51
        job = MagicMock()
        job.gpu_memory.return_value = 1024 * 1024
        job.gpu_sm_utilization.return_value = 34
        device.processes.return_value = {73: job}
        package = MagicMock()
        package.Device.all.return_value = [device]
        with patch.dict(sys.modules, {"nvitop": package}), patch.object(
            node, "identity", return_value={"pid": 73}
        ):
            with patch.object(node, "cpu_sample", return_value=None), patch.object(node, "pmon_usage") as pmon:
                card = node.snapshot()["cards"][0]
            pmon.assert_not_called()
            self.assertEqual(card["procs"][0]["gpuUtil"], 34)
            self.assertIsNone(card["procs"][0]["cpuUtil"])
            self.assertEqual(
                (card["uuid"], card["total"], card["procs"][0]["mem"]), ("GPU-abc", 4096, 1)
            )

    def test_racktop_driver_fallback(self):
        gpu = b"0, NVIDIA A100, GPU-a, 21, 4096, 81920, 55\n1, RTX, GPU-b, 4, 30, 100, 40\n"
        processes = b"GPU-b, 4242, python, 27\n"

        def call(cmd, **kw):
            option = cmd[1]
            if option == "pmon":
                output = b"# gpu pid type sm mem command\n# Idx # C/G % % name\n1 4242 C 47 3 python\n"
                return subprocess.CompletedProcess(cmd, 0, output)
            reject = option.endswith("used_gpu_memory")
            data = gpu if "query-gpu" in option else processes
            return subprocess.CompletedProcess(cmd, int(reject), data)

        with patch.object(node.os, "geteuid", create=True, return_value=1000), patch(
            "subprocess.run", side_effect=call
        ), patch.dict(sys.modules, {"nvitop": None}), patch.object(
            node, "identity", return_value=dict(user="test", pid=4242)
        ):
            cards = node.snapshot()["cards"]
            self.assertEqual(cards[0]["procs"], [])
            self.assertEqual(cards[1]["procs"][0]["mem"], 27)
            self.assertEqual(cards[1]["procs"][0]["gpuUtil"], 47)
            self.assertEqual(
                (cards[0]["used"], cards[0]["total"], cards[0]["temp"]), (4096, 81920, 55)
            )

    def test_cpu_samples(self):
        fields = [b"S"] + [b"0"] * 19
        fields[11], fields[12], fields[19] = b"50", b"10", b"731"
        line = b"73 (train ) worker) " + b" ".join(fields)
        with patch.object(Path, "read_bytes", return_value=line), patch.object(
            node.time, "monotonic", return_value=10.0
        ):
            first = node.cpu_sample(73)
        self.assertEqual(first, (b"731", 60, 10.0))
        self.assertEqual(node.cpu_percent(first, (b"731", 135, 10.5), 100), 150.0)
        self.assertEqual(node.cpu_percent(first, (b"731", 60, 10.5), 100), 0.0)
        for last in [None, first, (b"732", 200, 11), (b"731", 45, 11)]:
            self.assertIsNone(node.cpu_percent(first, last, 100))

    def test_shared_pid_per_gpu(self):
        cards = [dict(index=i, procs=[dict(pid=73, gpuUtil=None)]) for i in (0, 1)]
        raw = (b"# gpu pid type sm mem enc dec jpg ofa command\n"
               b"0 73 C 0 10 - - - - job\n1 73 C 79 30 0 0 - - job\n"
               b"1 85 C - 0 - - - - job\n0 96 C 101 3 - - - - job\n")
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, raw)) as run, \
             patch.object(node.os, "sysconf", create=True, return_value=100), \
             patch.object(node.time, "sleep"), \
             patch.object(node, "cpu_sample", return_value=(b"12", 125, 10.5)) as sample:
            node.add_usage(cards, {73: (b"12", 50, 10.0)})
            run.assert_called_once()
            sample.assert_called_once_with(73)
            self.assertIsNone(node.pmon_usage()[1, 85])
            self.assertIsNone(node.pmon_usage()[0, 96])
        self.assertEqual([c["procs"][0]["gpuUtil"] for c in cards], [0, 79])
        self.assertEqual([c["procs"][0]["cpuUtil"] for c in cards], [150.0, 150.0])

    def test_missing_utilization(self):
        proc = dict(pid=73, gpuUtil=None)
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("pmon", 2.5)):
            node.add_usage([dict(index=0, procs=[proc])], {73: None})
        self.assertIsNone(proc["cpuUtil"])
        self.assertIsNone(proc["gpuUtil"])

    def test_redaction(self):
        self.assertEqual(
            node.redact(["train", "--token", "abc", "--password=xyz"]),
            "train --token •••• --password=••••",
        )

    def test_pinned_pid(self):
        card = node.SmiCard(["0", "gpu", "GPU-a"])
        card.jobs = {4242: 8}
        req = dict(pid=4242, sig="TERM", tag="old", uuid="GPU-a")
        rec = dict(allowed=True, tag="new")
        with patch.object(node.os, "geteuid", create=True, return_value=1000), patch.object(
            node.os, "pidfd_open", create=True, return_value=8
        ), patch.object(node.os, "close") as close, patch.object(
            node.signal, "pidfd_send_signal", create=True
        ) as send, patch.object(
            node, "identity", return_value=rec
        ), patch.object(
            node, "devices", return_value=[card]
        ), patch(
            "select.poll", create=True
        ) as poll, patch(
            "select.POLLIN", 1, create=True
        ):
            with self.assertRaisesRegex(RuntimeError, "身份"):
                node.terminate(req)
            close.assert_called_once_with(8)
            rec["tag"] = "old"
            rec["allowed"] = False
            with self.assertRaises(PermissionError):
                node.terminate(req)
            rec["allowed"] = True
            with self.assertRaisesRegex(RuntimeError, "离开"):
                node.terminate(dict(req, uuid="GPU-b"))
            send.assert_not_called()
            poll.return_value.poll.return_value = []
            self.assertFalse(node.terminate(req)["exited"])
            send.assert_called_once_with(8, node.signal.SIGTERM)

    def test_agent_transport(self):
        run = subprocess.run

        def fake_ssh(cmd, input, **kw):
            self.assertIn("-oStrictHostKeyChecking=yes", cmd)
            self.assertEqual(cmd[-1], "python3 -I -")
            return run([sys.executable, "-I", "-"], input=input, **kw)

        with patch("subprocess.run", side_effect=fake_ssh):
            with self.assertRaisesRegex(RuntimeError, "ValueError"):
                app.remote("node", dict(action="unknown"))


class ControllerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.signals = []
        self.gpus = ["GPU-a"]

        def ssh(alias, req):
            if alias == "offline":
                raise RuntimeError("SSH failed")
            if req["action"] == "snapshot":
                proc = dict(pid=73, user="alice", uid=1001, allowed=True, tag="start")
                cards = [dict(index=i, uuid=u, procs=[proc.copy()]) for i, u in enumerate(self.gpus)]
                return dict(cards=cards, login="alice", loginUid=1001)
            self.signals.append(req)
            return {"exited": self.exited}

        self.exited = True
        ctx = patch.multiple(
            app, cache=None, views={}, targets={}, events=[], hosts={"node": "online"},
            discover=lambda: ([], ""), remote=ssh, LOG=Path(tmp.name) / "audit.jsonl",
            VIEWS=Path(tmp.name) / "views.json", last_poll=-100, scan_started=-100, cache_scope=None,
        )
        ctx.start()
        self.addCleanup(ctx.stop)
        self.client = TestClient(
            app.app, base_url="http://127.0.0.1:8867", headers={"X-Mail-GPU": "1"}
        )

    def get_target(self):
        h = self.client.get("/api/state").json()["hosts"][0]
        p = h["cards"][0]["procs"][0]
        return dict(key=p["key"], pid=p["pid"], sig="TERM")

    def test_direct_access(self):
        self.assertEqual(self.client.get("/api/state").status_code, 200)
        self.assertEqual(self.client.get("/api/events").status_code, 200)
        self.assertEqual(self.client.post("/api/login").status_code, 404)
        self.assertEqual(self.client.post("/api/logout").status_code, 404)
        self.assertNotIn('type="password"', self.client.get("/").text)

    def test_local_boundary(self):
        req = self.get_target()
        for headers in [
            {"Origin": "https://unrelated.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
            {"X-Mail-GPU": ""},
        ]:
            self.assertEqual(
                self.client.post("/api/stop", json=req, headers=headers).status_code, 403
            )
        self.assertEqual(
            self.client.get("/api/state", headers={"host": "elsewhere.invalid"}).status_code, 400
        )
        self.assertEqual(
            self.client.get("/api/state", headers={"host": "localhost:8867"}).status_code, 200
        )
        self.assertFalse(app.events)

    def test_target_checks(self):
        req = self.get_target()
        self.assertEqual(self.client.post("/api/stop", json=dict(req, pid=333)).status_code, 409)
        self.assertEqual(
            self.client.post("/api/stop", json=dict(req, sig="OTHER")).status_code, 422
        )
        app.last_poll -= 46
        self.assertEqual(self.client.post("/api/stop", json=req).status_code, 409)

    def test_multi_card(self):
        self.gpus.append("GPU-b")
        req = self.get_target()
        sibling = app.cache["hosts"][0]["cards"][1]["procs"][0]["key"]
        self.assertEqual(self.client.post("/api/stop", json=req).status_code, 200)
        self.assertEqual(self.client.post("/api/stop", json=dict(req, key=sibling)).status_code, 409)
        self.assertEqual(len(self.signals), 1)
        self.assertEqual(app.events[0]["result"], "进程已退出")

    def test_disabled_server_cannot_be_signalled(self):
        req = self.get_target()
        self.assertEqual(self.client.post("/api/servers", json={"ids": []}).status_code, 200)
        self.assertEqual(self.client.post("/api/stop", json=req).status_code, 409)
        self.assertFalse(self.signals)

    def test_partial_failure(self):
        app.hosts["bad"] = "offline"
        self.exited = False
        req = self.get_target()
        self.assertEqual(app.cache["hosts"][1]["error"], "SSH failed")
        self.assertIn("尚未确认", self.client.post("/api/stop", json=req).json()["message"])
        self.assertEqual(self.signals, [
            dict(action="signal", uuid="GPU-a", pid=73, tag="start", sig="TERM")
        ])
