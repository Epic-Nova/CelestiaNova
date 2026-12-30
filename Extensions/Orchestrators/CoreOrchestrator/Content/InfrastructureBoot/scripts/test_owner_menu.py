"""Owner editor tests. No network access, user workspace, secrets or deployment."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import owner_menu as menu


class PlanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        self.path = self.workspace/"owner.infraboot"
        subprocess.run(["node", menu.HERE/"control.mjs", self.workspace, "create", self.path, "owner"],
                       check=True, stdout=subprocess.DEVNULL)
        self.plan = menu.Plan(self.workspace, self.path)

    def test_validate_only_and_blank_draft(self):
        self.assertIn("portfolio-api", self.plan.dependencies("portfolio-web"))
        src = self.plan.apps["portfolio-api"]
        before = self.path.read_bytes()
        src.update(domain="api.example.test", port="8080", repository="git@github.com:example/project.git",
                   env_file="env/private/service.env")
        self.plan.check()
        self.assertEqual(self.path.read_bytes(), before)
        self.plan.check(save=True)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        loaded = json.loads(self.path.read_bytes())
        self.assertEqual(menu.sources(loaded)["portfolio-api"], src)
        self.assertIn(("portfolio-api", "ref"), self.plan.missing())
        self.assertEqual(loaded["edges"], json.loads(before)["edges"])
        self.assertEqual(list(self.workspace.iterdir()), [self.path])

    def test_dependency_disablement(self):
        self.plan.apps["portfolio-api"]["enabled"] = False
        with self.assertRaises(menu.Invalid):
            self.plan.check(save=True)
        self.plan.apps["portfolio-web"]["enabled"] = False
        self.plan.check(save=True)
        self.assertNotIn(("portfolio-api", "repository"), self.plan.missing())
        self.assertFalse(menu.sources(json.loads(self.path.read_text()))["portfolio-api"]["enabled"])

    def test_unsafe_input_does_not_reach_plan(self):
        before = self.path.read_bytes()
        for key, unsafe in (("repository", "https://x:demo@github.com/example/lab.git"),
                            ("context", "../"), ("port", "65536"), ("ref", "refs/heads/main"),
                            ("domain", "bad/name"), ("dockerfile", "/etc/passwd"),
                            ("env_file", "env/../../another/file.env"), ("env_file", "APP_KEY=test")):
            with self.subTest(key=key), patch.dict(self.plan.apps["portfolio-api"], {key: unsafe}):
                with self.assertRaises(menu.Invalid) as err:
                    self.plan.check(save=True)
                self.assertNotIn(unsafe, str(err.exception))
        self.assertEqual(self.path.read_bytes(), before)

    def test_catalog_declines_wrong_recipe_before_replace(self):
        self.plan.apps["portfolio-web"]["dockerfile"] = "@celestia/auth"
        with self.assertRaises(menu.Invalid):
            self.plan.check(save=True)
        self.assertEqual(self.path.read_bytes(), self.plan.original)
        self.assertEqual(list(self.workspace.iterdir()), [self.path])

    def test_external_edits_and_links_refused(self):
        other = menu.Plan(self.workspace, self.path)
        self.plan.apps["portfolio-web"]["dockerfile"] = "Dockerfile"
        other.apps["portfolio-web"]["dockerfile"] = "Dockerfile"
        self.plan.apps["portfolio-web"]["port"] = "9000"
        self.plan.check(save=True)
        other.apps["portfolio-web"]["port"] = "7000"
        with self.assertRaises(menu.Invalid):
            other.check(save=True)
        self.assertEqual(self.path.read_bytes(), self.plan.original)
        self.path.chmod(0o644)
        with self.assertRaises(menu.Invalid):
            menu.Plan(self.workspace, self.path)
        self.path.chmod(0o600)
        copy = self.path.with_name("original")
        self.path.replace(copy)
        self.path.symlink_to(copy)
        with self.assertRaises((menu.Invalid, OSError)):
            other.check(save=True)
        self.assertEqual(copy.read_bytes(), self.plan.original)

    def test_missing_tk_hint(self):
        with patch.object(menu, "tk", None), patch.object(sys, "argv", ["owner_menu.py", "workspace", "plan"]):
            with self.assertRaisesRegex(SystemExit, "brew install python-tk@"):
                menu.main()


@unittest.skipUnless(menu.tk and (os.environ.get("DISPLAY") or sys.platform == "darwin"), "Tk session required")
class EditorTests(unittest.TestCase):
    def setUp(self):
        PlanTests.setUp(self)
        self.root = menu.tk.Tk()
        self.addCleanup(self.root.destroy)
        self.editor = menu.Editor(self.root, self.plan)
        self.root.update()

    def wait(self):
        deadline = time.monotonic()+3
        while self.editor.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.025)
        self.assertFalse(self.editor.busy)

    def test_switch_save_and_resolve(self):
        e = self.editor
        self.root.geometry("890x600")
        self.root.update()
        self.assertTrue(e.head.winfo_viewable())
        self.assertGreaterEqual(e.notice.winfo_height(), e.notice.winfo_reqheight())
        e.tree.selection_set("portfolio-api")
        self.root.update()
        self.assertEqual(e.current, "portfolio-api")
        e.values["repository"].set("https://github.com/example/project.git")
        with patch.object(menu.owner_sources, "head", return_value="b"*40) as lookup:
            e.head.invoke()
            self.wait()
            lookup.assert_called_once_with("https://github.com/example/project.git")
        self.assertEqual(e.values["ref"].get(), "b"*40)
        e.tree.selection_set("portfolio-web")
        self.root.update()
        e.values["dockerfile"].set("Dockerfile")
        e.values["port"].set("1234")
        self.assertTrue(e.check(True))
        saved = menu.sources(json.loads(self.path.read_bytes()))
        self.assertEqual(saved["portfolio-web"]["port"], "1234")
        self.assertEqual(saved["portfolio-api"]["ref"], "b"*40)
        self.assertEqual(self.plan.saved, self.plan.apps)

    def test_async_result_does_not_overwrite_new_work(self):
        e = self.editor
        allow = threading.Event()
        with patch.object(menu.owner_sources, "head", side_effect=lambda _: allow.wait(2) and "f"*40):
            e.head.invoke()
            self.assertTrue(e.busy)
            e.values["ref"].set("e"*40)
            allow.set()
            self.wait()
        self.assertEqual(e.values["ref"].get(), "e"*40)
        e.values["repository"].set("https://mock@github.com/example/project.git")
        with patch.object(menu.owner_sources, "head") as lookup:
            e.head.invoke()
            lookup.assert_not_called()

    def test_tree_link_resolves_named_branch_and_folder(self):
        e=self.editor
        e.tree.selection_set("portfolio-web")
        self.root.update()
        e.values["repository"].set("https://github.com/Epgenix/Portfolio/tree/master/Frontend")
        e.values["context"].set(".")
        with patch.object(menu.owner_sources,"head",return_value="f"*40) as lookup:
            e.head.invoke()
            self.wait()
            lookup.assert_called_once_with("https://github.com/Epgenix/Portfolio.git","master")
        self.assertEqual(e.values["ref"].get(),"f"*40)
        self.assertEqual(e.values["context"].get(),"Frontend")
        self.assertTrue(e.check(True))


if __name__ == "__main__":
    unittest.main()
