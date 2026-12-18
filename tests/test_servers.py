import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import server as app
from ssh_catalog import discover


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.config = self.directory / "config"
        self.config.write_text(
            """Host atlas A1
  HostName 192.0.2.10
  IdentityFile ~/.ssh/private_key
Host *.gpu !excluded *
Include "conf.d/*.conf"
Host = "test-box" atlas # comment
Match exec "exit 1"
Host -oBad=1
""",
            encoding="utf-8-sig",
        )
        (self.directory / "conf.d").mkdir()
        (self.directory / "conf.d" / "lab.conf").write_text(
            "Include config\nHOST Orion orion\n", encoding="utf8"
        )

    def test_ssh_config(self):
        with patch("subprocess.run") as run:
            self.assertEqual(discover(self.config), (["atlas", "A1", "Orion", "test-box"], ""))
            run.assert_not_called()
        self.assertTrue(discover(self.directory / "missing")[1])

    def test_local_selection_and_routes(self):
        path = self.directory / "views.json"
        with patch.object(app, "VIEWS", path), patch.object(app, "views", {}), patch.object(app, "cache", None), patch.object(
            app, "hosts", {"公共节点": "fixed:atlas"}
        ), patch.object(
            app, "targets", {}
        ), patch(
            "ssh_catalog.CONFIG", self.config
        ), patch.object(
            app, "remote", side_effect=RuntimeError("offline")
        ) as remote:
            client = TestClient(app.app, base_url="http://localhost", headers={"X-Mail-GPU": "1"})
            url = "/api/servers"

            def listing():
                return client.get(url).json()["items"]

            def save(ids):
                return client.post(url, json={"ids": ids})

            entries = listing()
            self.assertEqual([x["name"] for x in entries], ["公共节点", "A1", "Orion", "test-box"])
            self.assertNotIn("private_key", str(entries))
            self.assertEqual(save(["-oBad"]).status_code, 409)
            key = entries[1]["id"]
            self.assertEqual(save([key]).status_code, 200)
            remote.assert_not_called()
            app.views = json.loads(path.read_text("utf8"))
            self.assertEqual([x["enabled"] for x in listing()], [False, True, False, False])
            client.get("/api/state")
            remote.assert_called_once_with("A1", {"action": "snapshot"})
            remote.reset_mock()
            save([])
            self.assertFalse(client.get("/api/state").json()["hosts"])
            remote.assert_not_called()
            save([entries[0]["id"]])
            client.get("/api/state")
            remote.assert_called_once_with("fixed:atlas", {"action": "snapshot"})
            self.config.write_text("Host new-host\n", encoding="utf8")
            self.assertEqual(listing()[1]["name"], "new-host")
            self.assertEqual(save([key]).status_code, 409)

    def test_legacy_views(self):
        with patch.object(
            app, "discover", return_value=(["atlas"], "")
        ), patch.object(app, "hosts", {}), patch.object(app, "views", {}):
            key = app.inventory()[1][0]["id"]
            app.views["previous"] = [key]
            self.assertEqual(app.active(), {"atlas": "atlas"})
            app.views["another"] = []
            self.assertFalse(app.active())
            app.views["_local"] = [key]
            self.assertEqual(app.active(), {"atlas": "atlas"})
