"""Exercise the authenticated console against a fresh, isolated workspace."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib import console, workspace


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve() / "sample"
        self.root = workspace.create(self.home)
        self.server = self.enterContext(console.Console(self.root, self.home / "state", 60))
        self.thread = Thread(target=self.server.run)
        self.thread.start()
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.server.stopped.set)

    def call(self, action, expected=200, **fields):
        conn = HTTPConnection(*self.server.server_address, timeout=6)
        try:
            headers = {"Origin": self.server.origin, "Content-Type": "application/json",
                       "X-EWAH-Token": self.server.token}
            conn.request("POST", "/api", json.dumps(dict(action=action, **fields)), headers)
            response = conn.getresponse()
            body = json.loads(response.read())
            self.assertEqual(response.status, expected, body)
            return body
        finally:
            conn.close()

    def test_snapshot_and_restore_require_confirmation_and_preserve_original(self):
        self.assertEqual(self.call("environment_status")["backups"], [])
        for value in (1, False, None):
            self.call("environment_backup", 409, confirm=value)
        self.assertEqual(self.call("environment_status")["backups"], [])
        self.assertEqual(self.call("status")["items"], [])
        saved = Path(self.call("environment_backup", confirm=True)["saved"])
        self.assertTrue(saved.is_file())
        name, = self.call("environment_status")["backups"]
        self.call("environment_restore", 409, confirm=True, id="../" + name)
        self.call("environment_restore", 409, confirm=False, id=name)
        self.add_note()
        copy = Path(self.call("environment_restore", confirm=True, id=name)["destination"])
        self.assertNotEqual(copy, self.home)
        self.assertEqual(len(self.call("status")["items"]), 1)
        with console.Console(copy / "knowledge", copy / "state", 60) as restored:
            status, value = restored.dispatch({"action": "status"})
            self.assertEqual((status, value["items"]), (200, []))

    def test_missing_notebook_allows_only_workspace_copy_recovery(self):
        self.call("environment_backup", confirm=True)
        self.root.rename(self.home / "unavailable")
        with console.Console(self.root, self.home / "state", 60) as recovery:
            for action in ("care_scan", "status", "handoff_export", "environment_backup"):
                self.assertEqual(recovery.dispatch({"action": action})[0], 409)
            code, info = recovery.dispatch({"action": "environment_status"})
            self.assertTrue(info["recovery_only"])
            self.assertEqual(code, 200)
            code, result = recovery.dispatch(dict(action="environment_restore", id=info["backups"][0], confirm=True))
            self.assertEqual(code, 200)
            self.assertTrue((Path(result["destination"]) / "knowledge").is_dir())
            self.assertFalse(self.root.exists())

    def add_note(self):
        initial = self.call("status")
        preview = self.call("preview", revision=initial["revision"], project="work", reason="例を確認",
                            add=dict(title="合成の例", claim="例が動く", scope="検査", resolution="次回も試す"))
        self.assertEqual(self.call("status")["items"], initial["items"])
        return self.call("apply", project="work", token=preview["token"])

    def test_first_use_scan_and_manual_exchange(self):
        self.assertEqual(self.call("care_scan", project=None)["latest"]["checked"], 0)
        value = self.add_note()
        self.assertEqual(len(value["roles"]), 6)
        self.assertTrue(self.call("care_status")["latest"]["outdated"])
        self.assertEqual(self.call("handoff_export", project="work", ids=[])["items"], [])
        key = value["items"][0]["id"]
        self.assertEqual([row["id"] for row in self.call("handoff_export", project="work", ids=[key])["items"]], [key])
        proposal = json.dumps(dict(format="ewah.proposal.v1", project="work", title="表示順の確認",
                                   claim="表示順が変わる", scope="合成表", resolution="行番号を比べる",
                                   reason="件数だけでは分からない", evidence="二行の合成表で再現"))
        old = self.call("care_status")
        paused = self.call("care_set", setting="automatic", revision=old["revision"], enabled=False)
        self.assertEqual(self.call("handoff_import", project="work", text=proposal),
                         {"state": "skipped", "reason": "disabled"})
        self.assertEqual(self.call("inbox")["count"], 0)
        self.call("care_set", setting="automatic", revision=paused["revision"], enabled=True)
        self.assertEqual(self.call("handoff_import", project="work", text=proposal)["state"], "pending")
        self.assertEqual(self.call("status")["items"], value["items"])
        self.assertEqual(self.call("inbox")["count"], 1)
        self.assertTrue(self.call("close")["closed"])


if __name__ == "__main__":
    unittest.main()
