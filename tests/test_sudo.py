"""Local tests only. No real ssh, sudo, GPU or signal is used."""

import json
import shlex
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import node_agent as node
import server as app


class Transport(unittest.TestCase):
    def exchange(self, program, password="fake-password"):
        real = subprocess.Popen

        def spawn(argv, **kwargs):
            self.assertNotIn(password, str(argv))
            self.assertIn("-oStrictHostKeyChecking=yes", argv)
            self.assertEqual(argv[-1], app.sudo_command(1002))
            return real([sys.executable, "-u", "-c", "import sys,json\n" + program], **kwargs)

        with patch("server.subprocess.Popen", side_effect=spawn):
            return app.sudo_request("test-alias", {"action": "signal", "pid": 84, "ownerUid": 1002, "callerUid": 1001}, password)

    def test_no_installed_helper_or_root(self):
        command = app.sudo_command(1002)
        self.assertNotIn("/opt/mailGPU", command)
        argv = shlex.split(command.split("exec ", 1)[1].removesuffix(" 2>&1"))
        self.assertEqual(argv[:9], ["/usr/bin/sudo", "-k", "-S", "-H", "-p", "MAILGPU_PASSWORD:", "-u", "#1002", "--"])
        self.assertEqual(argv[9:13], ["/usr/bin/python3", "-I", "-S", "-c"])
        self.assertEqual(argv[13], app.SUDO_CODE)
        self.assertEqual(argv[14:], ["--sudo-stop"])
        compile(argv[13], "<ssh>", "exec")
        for invalid in [0, 999, 65534, "1002", True, "1002; echo"]:
            with self.assertRaises(RuntimeError):
                app.sudo_command(invalid)

    def test_wrong_caller(self):
        with patch("server.subprocess.Popen") as spawn:
            for caller in (0, 1002, None):
                with self.assertRaises(RuntimeError):
                    app.sudo_request("node", dict(action="signal", ownerUid=1002, callerUid=caller), "fake")
            spawn.assert_not_called()

    def test_handshake(self):
        result = self.exchange(
            """
print('MAILGPU_PASSWORD:',end='')
assert sys.stdin.buffer.readline()==b'fake-password\\n'
sys.stdout.buffer.write(b'MAILGPU_READY\\n')
req=json.loads(sys.stdin.buffer.readline())
assert req==dict(action='signal',pid=84,ownerUid=1002,callerUid=1001)
print(json.dumps(dict(exited=True)))
"""
        )
        self.assertTrue(result["exited"])

    def test_no_password_prompt(self):
        with self.assertRaisesRegex(RuntimeError, "免密"):
            self.exchange("sys.stdout.buffer.write(b'MAILGPU_READY\\n')\nsys.stdin.readline()")

    def test_wrong_password(self):
        with self.assertRaisesRegex(RuntimeError, "错误"):
            self.exchange(
                """
print('MAILGPU_PASSWORD:',end='')
secret=sys.stdin.readline()
print(secret+'MAILGPU_PASSWORD:',end='')
sys.stdin.readline()
"""
            )

    def test_bad_input(self):
        with patch("server.subprocess.Popen") as spawn:
            for pw in ["", "pass\nnext", "a\0b", "a" * 513]:
                with self.assertRaises(RuntimeError):
                    app.sudo_request("test-alias", dict(action="signal", ownerUid=1002, callerUid=1001), pw)
            spawn.assert_not_called()


class Authorization(unittest.TestCase):
    def test_privileged_identity_checks(self):
        proc = dict(allowed=True, sudoRequired=False, tag="a", uid=1002)
        req = dict(
            action="signal", uuid="A", pid=73, tag="a", callerUid=1001, ownerUid=1002, sig="TERM"
        )
        with patch.object(node, "query_smi", return_value=[["A", "73"]]) as query, patch.dict(
            node.os.environ, {"SUDO_UID": "1001"}
        ), patch.object(node.os, "geteuid", create=True, return_value=1002) as euid, patch.object(
            node.os, "pidfd_open", create=True, return_value=99
        ), patch.object(
            node.os, "close"
        ), patch.object(
            node.signal, "pidfd_send_signal", create=True
        ) as send, patch.object(
            node, "identity", return_value=proc
        ), patch(
            "select.poll", create=True
        ) as poll, patch(
            "select.POLLIN", 1, create=True
        ):
            for invalid_uid in (0, 999, 1001, 1003, 65534):
                euid.return_value = invalid_uid
                self.assertIn("error", node.main(json.dumps(req), privileged=True))
            euid.return_value = 1002
            query.assert_not_called()
            query.return_value = [["A", "730"], ["B", "73"]]
            self.assertIn("error", node.main(json.dumps(req), privileged=True))
            query.return_value = [["A", "73"]]
            for bad in (dict(allowed=False), dict(uid=1004)):
                with patch.dict(proc, bad):
                    self.assertIn("error", node.main(json.dumps(req), privileged=True))
            for change in [
                dict(ownerUid=1003),
                dict(callerUid=1003),
                dict(tag="bad"),
                dict(uuid="B"),
                dict(action="snapshot"),
            ]:
                self.assertIn("error", node.main(json.dumps({**req, **change}), privileged=True))
            send.assert_not_called()
            poll.return_value.poll.return_value = [(99, 1)]
            self.assertTrue(node.main(json.dumps(req), privileged=True)["exited"])
            send.assert_called_once_with(99, node.signal.SIGTERM)
            query.assert_called_with("compute-apps", ["gpu_uuid,pid"], program="/usr/bin/nvidia-smi")

    def test_api_scope_and_redaction(self):
        def snapshot(*args):
            proc = dict(
                pid=555, uid=1002, user="other", tag="valid", sudoRequired=True, allowed=False
            )
            return dict(loginUid=1001, login="test", cards=[dict(index=0, uuid="A", procs=[proc])])

        with patch.object(app, "cache", None), patch.object(
            app, "views", {}
        ), patch.object(app, "hosts", {"GPU": "node"}), patch.object(
            app, "targets", {}
        ), patch.object(
            app, "discover", return_value=([], "")
        ), patch.object(
            app, "remote", side_effect=snapshot
        ) as ordinary, patch.object(
            app, "sudo_request", return_value={"exited": True}
        ) as sudo, patch.object(
            app, "audit"
        ) as audit:
            client = TestClient(app.app, base_url="http://localhost", headers={"X-Mail-GPU": "1"})
            p = client.get("/api/state").json()["hosts"][0]["cards"][0]["procs"][0]
            self.assertFalse(p["allowed"])
            self.assertTrue(p["sudoRequired"])
            req = dict(pid=555, key=p["key"], sig="TERM")
            self.assertEqual(client.post("/api/stop", json=req).status_code, 403)
            invalid = client.post("/api/stop", json=dict(req, password=["testSecret"]))
            self.assertEqual(invalid.status_code, 422)
            self.assertNotIn("testSecret", invalid.text)
            sudo.assert_not_called()
            r = client.post("/api/stop", json=dict(req, password="testSecret"))
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("testSecret", str(audit.call_args_list) + r.text)
            self.assertEqual(ordinary.call_count, 1)
            self.assertEqual(sudo.call_count, 1)
            self.assertEqual(sudo.call_args.args[1]["callerUid"], 1001)
            self.assertEqual(sudo.call_args.args[1]["ownerUid"], 1002)
            self.assertNotIn("password", sudo.call_args.args[1])
            self.assertEqual(
                client.post("/api/stop", json=dict(req, password="testSecret")).status_code, 409
            )
            self.assertFalse(
                app.fetch(("GPU", "fixed:node"))["cards"][0]["procs"][0]["sudoRequired"]
            )
