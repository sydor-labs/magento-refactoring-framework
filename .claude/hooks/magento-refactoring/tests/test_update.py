"""Safe update of the framework itself; works on copies in a temporary folder."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

import framework_update as update  # noqa: E402

HOOKS = update.HOOKS


class UpdateFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="mrf-update-")
        self.addCleanup(folder.cleanup)
        self.live, self.staged, self.versions = (Path(folder.name) / n for n in ("live", "staged", "state/versions"))
        for tree in (self.live, self.staged):
            update.copy_tree(TOOLS.parent.parent, tree)
            shutil.rmtree(tree / HOOKS / "tests")
            self.edit(tree, "tests/test_small.py", "import sys\nimport unittest\n\nsys.path.insert(0, '..')\n\n\n"
                                                   "class SmallTests(unittest.TestCase):\n"
                                                   "    def test_one(self):\n        import hook\n")
        (self.live / "settings.json").write_text("{}")
        patcher = mock.patch.object(update, "STATE", self.versions.parent)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def edit(tree, name, text):
        path = tree / HOOKS / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def append(self, tree, name, text):
        self.edit(tree, name, (tree / HOOKS / name).read_text(encoding="utf-8") + text)

    def content(self, tree):
        return {n: (tree / n).read_bytes() for n in update.files_of(tree)}

    def refused(self, message):
        before = self.content(self.live)
        with self.assertRaisesRegex(update.UpdateError, message):
            update.apply(self.staged, self.live, self.versions)
        self.assertEqual(self.content(self.live), before)


class UpdateTests(UpdateFixture):
    def test_good_update_and_rollback(self):
        before = self.content(self.live)
        self.append(self.staged, "common.py", "\nADDED = 1\n")
        self.edit(self.staged, "extra.py", "import common\n")
        (self.staged / HOOKS / "isolated_compile.sh").unlink()
        saved, installed = update.apply(self.staged, self.live, self.versions)
        self.assertEqual(self.content(self.live), self.content(self.staged))
        self.assertEqual((self.live / "settings.json").read_text(), "{}")
        self.assertTrue(saved["working"] and installed["working"])
        self.assertEqual(update.restore(self.versions, self.live)["id"], saved["id"])
        self.assertEqual(self.content(self.live), before)

    def test_broken_copies_never_reach_the_live_folder(self):
        hook = (self.staged / HOOKS / "hook.py").read_text(encoding="utf-8")
        small = (self.staged / HOOKS / "tests/test_small.py").read_text(encoding="utf-8")
        cases = {
            "No module named 'missing_module'": ("hook.py", "import missing_module\n" + hook),
            "hook.py: ": ("hook.py", hook + "\ndef broken(:\n"),
            "не заборонив git push": ("hook.py", hook.replace('"permissionDecision": "deny"', '"permissionDecision": "allow"')),
            "не завершується помилкою": ("hook.py", hook.replace("sys.exit(2)", "sys.exit(0)")),
            "SmallTests": ("tests/test_small.py", small + "        self.fail()\n"),
        }
        for message, (name, text) in cases.items():
            with self.subTest(message):
                original = (self.staged / HOOKS / name).read_text(encoding="utf-8")
                self.edit(self.staged, name, text)
                self.refused(message)
                self.edit(self.staged, name, original)
        self.assertEqual(update.versions(self.versions), [])

    def test_an_identical_version_is_kept_once(self):
        first, _ = update.save(self.live, self.versions, "first")
        with mock.patch.object(update, "verify", side_effect=AssertionError("tested again")):
            self.assertEqual(update.save(self.live, self.versions, "second")[0]["id"], first["id"])
        self.append(self.live, "common.py", "\n")
        self.assertNotEqual(update.save(self.live, self.versions, "third")[0]["id"], first["id"])

    def test_definitions(self):
        agent = self.staged / "agents/refactoring-planner.md"
        text = agent.read_text(encoding="utf-8")
        for message, changed in (("onFailure", text.replace("onFailure: block", "onFailure: allow")),
                                 ("відсутній файл", text + "\n.claude/policies/magento-refactoring/none.md\n"),
                                 ("frontmatter", text.replace("name: refactoring-planner", "name: other"))):
            with self.subTest(message):
                agent.write_text(changed, encoding="utf-8")
                self.refused(message)


class UpdateFailureTests(UpdateFixture):
    def test_failure_during_installation_is_rolled_back(self):
        before = self.content(self.live)
        self.append(self.staged, "common.py", "\nADDED = 1\n")
        self.append(self.staged, "hook.py", "\n# changed\n")
        real, replaced = os.replace, []

        def failing(source, target):
            if Path(target).name == "hook.py" and not replaced:
                replaced.append(target)
                raise OSError("disk full")
            real(source, target)
        with mock.patch.object(update.os, "replace", failing):
            self.refused("disk full")
        self.assertEqual(self.content(self.live), before)
        self.assertFalse(update.check_hook(self.live))

    def test_the_active_hook_is_replaced_last(self):
        order, real = [], os.replace
        for name in update.files_of(self.staged):
            path = self.staged / name
            if path.suffix == ".py":
                path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        (self.staged / "policies/magento-refactoring/comments-policy.md").write_text("x")
        with mock.patch.object(update.os, "replace", lambda a, b: (order.append(Path(b).name), real(a, b))):
            update.apply(self.staged, self.live, self.versions)
        self.assertEqual((order[0], order[-1]), ("comments-policy.md", "hook.py"))

    def test_rollback_skips_broken_versions(self):
        good, _ = update.save(self.live, self.versions, "good")
        self.edit(self.live, "hook.py", "import missing_module\n")
        broken, problems = update.save(self.live, self.versions, "broken")
        self.assertTrue(problems and not broken["working"])
        with self.assertRaises(update.UpdateError):
            update.restore(self.versions, self.live, broken["id"])
        self.assertEqual(update.restore(self.versions, self.live)["id"], good["id"])
        self.assertEqual(update.verify(self.live), [])

    def test_repair_works_when_the_framework_is_broken(self):
        update.save(self.live, self.versions, "good")
        for name in ("hook.py", "common.py"):
            self.edit(self.live, name, "import missing_module\n")
        command = [sys.executable, str(self.live / HOOKS / "framework_update.py"), "rollback"]
        result = subprocess.run(command, capture_output=True, text=True,
                                env={**os.environ, "MAGENTO_REFACTORING_STATE": str(self.versions.parent)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(update.check_hook(self.live), [])

    def test_active_run_and_parallel_update_are_refused(self):
        run = self.versions.parent / "runs/p/m/run.json"
        run.parent.mkdir(parents=True)
        run.write_text('{"status": "active", "module": "Acme_Demo"}')
        self.refused("Acme_Demo")
        with update.locked(self.versions), self.assertRaises(update.UpdateError):
            with update.locked(self.versions):
                pass


if __name__ == "__main__":
    unittest.main()
