"""Run with: python3 -m unittest discover -s .claude/hooks/magento-refactoring/tests"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
WORK = tempfile.TemporaryDirectory(prefix="mrf-tests-")
os.environ["MAGENTO_REFACTORING_STATE"] = WORK.name + "/state"
sys.path.insert(0, str(TOOLS))

import comment_check  # noqa: E402
import hook  # noqa: E402
import quality_gate  # noqa: E402
import refactoring_run  # noqa: E402
from comment_scan import scan_files  # noqa: E402
from common import RULES, Run, inspect_php  # noqa: E402
from provenance import describe  # noqa: E402

LICENSE = "/**\n * Copyright © Acme, Inc. All rights reserved.\n * See LICENSE.txt\n * for\n * license\n * details.\n */\n"
CORE = """<?php
/**
 * Copyright © Magento, Inc. All rights reserved.
 * See COPYING.txt for license details.
 */
namespace Magento\\Stock\\Model;

class Calculator
{
    /**
     * Original core explanation line one
     * line two of the original explanation
     * line three of the original explanation
     * line four of the original explanation
     */
    public function calculate($quantity)
    {
        $reserved = $this->reservation->getReserved($quantity);
        $threshold = $this->config->getThreshold($quantity);
        return $quantity - $reserved - $threshold;
    }

    public function isAvailable($quantity)
    {
        $available = $this->calculate($quantity);
        return $available > self::MINIMAL_QUANTITY;
    }
}
"""
SERVICE = """<?php
namespace Acme\\Demo\\Model;

/**
 * Sums prices.
 */
class Service
{
    public function total(array $prices): float
    {
        return (float)array_sum($prices);
    }
}
"""
SESSION = "session-1"


def lines(count, word="Explains"):
    return "".join(f" * {word} part number {i} of the rule\n" for i in range(count))


class Fixture(unittest.TestCase):
    counter = 0

    def setUp(self):
        Fixture.counter += 1
        self.project = Path(WORK.name).resolve() / f"project{Fixture.counter}"
        self.module = self.project / "app/code/Acme/Demo"
        self.write("registration.php", "<?php\n\\Magento\\Framework\\Component\\ComponentRegistrar::register("
                                       "'module', 'Acme_Demo', __DIR__);\n")
        self.write("etc/module.xml", '<?xml version="1.0"?>\n<config><module name="Acme_Demo"/></config>\n')
        self.write("Model/Service.php", SERVICE)
        self.write_project("app/etc/config.php", "<?php return [];\n")
        self.write_project("app/code/Acme/Other/Model/User.php", "<?php\nuse Acme\\Demo\\Model\\Service;\n")
        self.write_project("vendor/magento/module-stock/Model/Calculator.php", CORE)
        self.write_project("vendor/magento/module-stock/composer.json", '{"name": "magento/module-stock", "version": "1.0"}')

    def write_project(self, name, content):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def write(self, name, content):
        return self.write_project("app/code/Acme/Demo/" + name, content)

    def tool(self, script, *arguments, **options):
        return subprocess.run([sys.executable, str(TOOLS / script), *map(str, arguments)],
                              capture_output=True, text=True, **options)

    def start(self, mode="refactor", *arguments):
        result = self.tool("refactoring_run.py", "start", "--module", self.module, "--mode", mode,
                           "--session", SESSION, *arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        return Run.for_module(self.module)

    def manage(self, command, *arguments):
        return self.tool("refactoring_run.py", command, "--module", self.module, *arguments)

    def rules(self, run=None, paths=None, severity="error"):
        found = comment_check.check(run or Run.for_module(self.module, required=False),
                                    paths or Run.for_module(self.module, required=False).current_files())
        return [f["rule"] for f in found if f["severity"] == severity]


class CommentTests(Fixture):
    def check(self, name, content):
        return self.rules(paths=[self.write(name, content)])

    def test_three_lines_are_allowed_and_four_are_not(self):
        self.assertEqual(self.check("A.php", "<?php\n/**\n" + lines(3) + " */\nclass A {}\n"), [])
        self.assertEqual(self.check("B.php", "<?php\n/**\n" + lines(4) + " */\nclass B {}\n"), ["max-lines"])

    def test_consecutive_line_comments_are_one_comment(self):
        text = "<?php\n" + "".join(f"// Reason number {i}\n" for i in range(4)) + "$a = 1;\n"
        self.assertEqual(self.check("A.php", text), ["max-lines"])

    def test_splitting_a_long_comment_is_found(self):
        text = "<?php\n/*\n" + lines(2) + " */\n\n/*\n" + lines(2, "Continues") + " */\n$a = 1;\n"
        self.assertEqual(self.check("A.php", text), ["split-comment"])

    def test_one_very_long_line_is_counted_as_several(self):
        self.assertEqual(self.check("A.php", "<?php\n// " + "word " * 100 + "\n$a = 1;\n"), ["max-lines"])

    def test_license_is_exempt(self):
        self.assertEqual(self.check("A.php", "<?php\n" + LICENSE + "class A {}\n"), [])

    def test_word_license_does_not_exempt_a_method_comment(self):
        text = "<?php\nclass A\n{\n    /**\n" + lines(4, "License") + "     */\n    public function b() {}\n}\n"
        self.assertEqual(self.check("A.php", text), ["max-lines"])

    def test_annotations_are_not_counted(self):
        tags = "".join(f" * @param string $p{i} value\n *     continued\n" for i in range(6))
        text = "<?php\nclass A\n{\n/**\n * Purpose.\n *\n" + tags + " * @return array<string, int>\n */\n" \
               "public function b() {}\n}\n"
        self.assertEqual(self.check("A.php", text), [])

    def test_directive_does_not_hide_the_following_text(self):
        text = "<?php\n// phpcs:ignore Magento2.Security\n" + "".join(f"// Reason {i}\n" for i in range(4)) + "$a = 1;\n"
        self.assertEqual(self.check("A.php", text), ["max-lines"])

    def test_public_api_gets_a_warning(self):
        path = self.write("Api/A.php", "<?php\n/**\n" + lines(5) + " * @api\n */\ninterface A {}\n")
        self.assertEqual(self.rules(paths=[path]), [])
        self.assertEqual(self.rules(paths=[path], severity="warning"), ["max-lines"])

    def test_text_inside_strings_is_not_a_comment(self):
        php = "<?php\n$a = 'http://a.b/c';\n$b = \"/* no */ // no # no\";\n$c = <<<X\n" + "// no\n" * 5 + "X;\n"
        js = "var a = 'http://a.b', b = `/* no ${ '//' + `// ${1}` } */`, c = /[/*'\"]\\/\\/ no/g;\nvar d = 4 / 2; // yes\n"
        less = ".a { background: url(http://a.b/c.png); content: '/* no */'; } // yes\n"
        xml = "<config><a><![CDATA[<!-- no -->]]></a><b>http://a.b</b><!-- yes --></config>"
        graphql = 'type A { b: String @doc(description: "# no") # yes\n}\n'
        expected = {self.write("a.php", php): [], self.write("a.js", js): ["yes"], self.write("a.less", less): ["yes"],
                    self.write("a.xml", xml): ["yes"], self.write("a.graphqls", graphql): ["yes"]}
        found = {path: [c["key"] for c in comments] for path, (_, comments, _) in scan_files(list(expected)).items()}
        self.assertEqual(found, expected)

    def test_phtml_mixes_php_html_js_and_css(self):
        text = ("<?php /** @var $block \\Acme\\Block */ ?>\n<!-- ko if: isVisible -->\n<p title=\"it's\">it's // text</p>\n"
                "<!-- /ko -->\n<!-- markup -->\n<script>\nvar u = '<?= $block->getUrl('http://x') ?>'; // script\n</script>\n"
                "<script type=\"text/x-magento-init\">{\"*\": \"// json\"}</script>\n<style>a { } /* style */</style>\n"
                "<?php // code ?><b>// text</b>\n")
        path = self.write("a.phtml", text)
        keys = [c["key"] for c in scan_files([path])[path][1]]
        self.assertEqual(keys, ["@var $block \\Acme\\Block", "ko if: isVisible", "/ko", "markup", "script", "style", "code"])

    def test_long_comment_in_every_format(self):
        body = lines(4)
        samples = {"a.js": f"/*\n{body} */\n", "a.ts": f"/*\n{body} */\n", "a.css": f"/*\n{body} */\n",
                   "a.less": f"/*\n{body} */\n", "a.xml": f"<config>\n<!--\n{body}-->\n</config>",
                   "a.html": f"<div>\n<!--\n{body}-->\n</div>", "a.phtml": f"<div>\n<!--\n{body}-->\n</div>",
                   "a.graphqls": "".join(f"# Reason {i}\n" for i in range(4))}
        for name, text in samples.items():
            with self.subTest(name):
                self.assertEqual(self.check(name, text), ["max-lines"])

    def test_language_and_unsupported_format(self):
        self.assertEqual(self.check("A.php", "<?php\n// Пояснення правила\n$a = 1;\n"), ["language"])
        path = self.write("run.sh", "# text\n")
        self.assertEqual(self.rules(paths=[path], severity="warning"), ["unsupported-format"])

    def test_json_output_has_place_and_rule(self):
        path = self.write("B.php", "<?php\n\n/**\n" + lines(4) + " */\nclass B {}\n")
        result = self.tool("comment_check.py", "check", "--module", self.module, "--format", "json", path)
        report = json.loads(result.stdout)
        self.assertEqual((result.returncode, report["errors"]), (1, 1))
        self.assertEqual((report["findings"][0]["file"], report["findings"][0]["line"]), ("app/code/Acme/Demo/B.php", 3))


class CoreCommentTests(Fixture):
    def copied(self, content):
        return self.write("Model/Calculator.php", content.replace("namespace Magento\\Stock", "namespace Acme\\Demo"))

    def test_original_core_comment_is_exempt_and_new_one_is_not(self):
        path = self.copied(CORE)
        self.assertEqual(self.rules(paths=[path]), [])
        custom = "    /**\n" + lines(4) + "     */\n    public function custom()\n    {\n    }\n\n    public function isAvailable"
        self.copied(CORE.replace("    public function isAvailable", custom))
        self.assertEqual(self.rules(paths=[path]), ["max-lines"])

    def test_changed_core_comment_and_removed_copyright_are_errors(self):
        path = self.copied(CORE)
        run = self.start()
        self.copied(CORE.replace("line two of the original", "line two of the altered"))
        self.assertEqual(self.rules(run, [path]), ["max-lines", "protected-comment"])
        self.copied(CORE.replace(" * See COPYING.txt for license details.\n", ""))
        self.assertEqual(self.rules(run, [path]), ["protected-comment"])

    def test_comment_of_a_modified_method_may_stay(self):
        path = self.copied(CORE)
        run = self.start()
        self.copied(CORE.replace("- $threshold;", "- 2 * $threshold;"))
        self.assertEqual(self.rules(run, [path]), [])

    def test_provenance_reports_members(self):
        path = self.copied(CORE.replace("- $threshold;", "- 2 * $threshold;").replace(
            "    public function isAvailable", "    public function custom()\n    {\n    }\n\n    public function isAvailable"))
        found = describe(path, self.project)
        self.assertEqual((found["status"], found["origin_version"]), ("core", "magento/module-stock 1.0"))
        self.assertEqual(found["members"], {"calculate()": "modified", "custom()": "custom", "isAvailable()": "original"})

    def test_copyright_alone_does_not_prove_origin(self):
        path = self.write("Model/Own.php", CORE.split("namespace")[0] + "class Own {}\n")
        self.assertEqual(describe(path, self.project)["status"], "unknown")

    def test_removed_api_annotation_is_an_error(self):
        path = self.write("Api/A.php", "<?php\n/**\n * Purpose.\n * @api\n */\ninterface A {}\n")
        run = self.start()
        path.write_text("<?php\n/**\n * Purpose.\n */\ninterface A {}\n")
        self.assertEqual(self.rules(run, [path]), ["annotation-removed"])

    def test_earlier_violation_is_a_warning(self):
        path = self.write("Model/Old.php", "<?php\n/**\n" + lines(5) + " */\nclass Old {}\n")
        run = self.start()
        self.assertEqual(self.rules(run, [path]), [])
        self.assertEqual(self.rules(run, [path], "warning"), ["max-lines"])


class FixTests(Fixture):
    def test_fix_tidies_only_comments_and_is_idempotent(self):
        text = "<?php\n" + LICENSE + "/**\n *\n * Purpose.   \n *\n *\n * @api\n *\n */\nclass A\n{\n    public $a = '/**\n *\n */';  \n}\n"
        path = self.write("A.php", text)
        self.tool("comment_check.py", "fix", "--module", self.module, path)
        fixed = path.read_text()
        self.assertEqual(fixed, text.replace("/**\n *\n * Purpose.   \n *\n *\n * @api\n *\n */", "/**\n * Purpose.\n *\n * @api\n */"))
        self.tool("comment_check.py", "fix", "--module", self.module, path)
        self.assertEqual(path.read_text(), fixed)

    def test_fix_keeps_crlf_and_long_comments(self):
        text = "<?php\r\n/**\r\n" + lines(5).replace("\n", "\r\n") + " */\r\nclass A {}\r\n"
        path = self.write("A.php", "")
        path.write_bytes(text.encode())
        self.tool("comment_check.py", "fix", "--module", self.module, path)
        self.assertEqual(path.read_bytes().decode(), text)

    def test_files_outside_the_scope_are_refused(self):
        outside = self.project / "app/code/Acme/Other/Model/User.php"
        self.assertEqual(self.tool("comment_check.py", "fix", "--module", self.module, outside).returncode, 2)


class PhpInspectTests(Fixture):
    def test_features_after_74(self):
        source = """<?php
namespace A;
#[Attr]
final class B
{
    public function __construct(private int $a, int|string $b, ?array $c = null) {}
    public function d(array &$x, string ...$y): static { return $this?->e(match(true) { default => 1 }); }
    public function f(): ?string { return \\str_contains('a', 'b') ? $this->str_contains() : B::match(); }
    private readonly int $g;
}
enum C: string { case D = 'd'; }
"""
        path = self.write("New.php", source)
        features = {i["feature"] for i in inspect_php([path])[str(path)]["issues"]}
        self.assertEqual(features, {"attribute", "constructor property promotion", "union parameter type",
                                    "static return type", "nullsafe operator", "match expression",
                                    "function str_contains()", "readonly", "enum"})

    def test_valid_74_code_has_no_issues(self):
        source = """<?php
class B
{
    public const MATCH = 1, OTHER = 2;
    private ?int $a = null;
    public static function match(array &$x, $y = self::MATCH | 2, ?B $z = null): ?array
    {
        try { $f = fn(int $i): int => $i & 1; } catch (\\A | \\B $e) { throw $e; }
        if ($x) throw new \\Exception("{$x['a']} ${y}");
        return array_map(static function ($i) use (&$x) { return $i | 1; }, $x) ?: null;
    }
}
"""
        path = self.write("Old.php", source)
        info = inspect_php([path])[str(path)]
        self.assertEqual(info["issues"], [])
        self.assertEqual([m["id"] for m in info["members"]], ["B", "B::MATCH", "B::$a", "B::match()"])


class HookTests(Fixture):
    def call(self, event, role, tool="Edit", session=SESSION, **data):
        payload = {"session_id": session, "tool_name": tool, "tool_input": data, "cwd": str(self.project)}
        payload.update(data.pop("extra", {}))
        result = self.tool("hook.py", event, "--role", role, input=json.dumps(payload))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_roles_write_only_what_they_own(self):
        run = self.start()
        code, other = self.module / "Model/Service.php", self.project / "app/code/Acme/Other/Model/User.php"
        plan, result = run.reports / "05-refactoring-plan.md", run.reports / "06-refactoring-validation.md"
        allowed = {("implementer", code), ("planner", plan), ("validator", result), ("orchestrator", other)}
        for role in ("implementer", "planner", "validator", "comments-validator", "orchestrator"):
            for path in (code, other, plan, result, TOOLS / "hook.py"):
                if role == "orchestrator" and path == TOOLS / "hook.py":
                    continue
                with self.subTest(role=role, path=path.name):
                    denied = "deny" in self.call("guard", role, file_path=str(path))
                    self.assertEqual(denied, (role, path) not in allowed)

    def test_bash_rules(self):
        self.start()
        denied = {"implementer": ["git add . && git commit -m x", "git -C /x reset --hard", "composer require a/b",
                                  "bin/magento setup:upgrade", "vendor/bin/phpcbf a.php"],
                  "validator": ["rm -rf Model", "sed -i s/a/b/ x.php", "echo x > Model/A.php", "git stash"]}
        allowed = {"implementer": ["git diff", "git mv a b", "rm Model/Old.php", "bin/magento --version"],
                   "validator": ["git log --oneline", "grep -rn 'git commit' . 2>/dev/null", "php -r 'echo $a->b > 1;'",
                                 "git show HEAD:a.php", "grep commit x | sort > /tmp/out"]}
        for expected, group in ((True, denied), (False, allowed)):
            for role, commands in group.items():
                for command in commands:
                    with self.subTest(command):
                        self.assertEqual("deny" in self.call("guard", role, "Bash", command=command), expected)

    def test_orchestrator_bash_protects_only_the_module(self):
        self.start()
        self.assertIn("deny", self.call("guard", "orchestrator", "Bash", command="rm app/code/Acme/Demo/a.php"))
        self.assertIn("deny", self.call("guard", "orchestrator", "Bash", command="git push"))
        self.assertEqual(self.call("guard", "orchestrator", "Bash", command="rm app/code/Acme/Other/a.php"), "")

    def test_other_sessions_and_subagents_are_not_affected(self):
        self.start()
        code = str(self.module / "Model/Service.php")
        self.assertEqual(self.call("guard", "orchestrator", session="other", file_path=code), "")
        self.assertEqual(self.call("guard", "orchestrator", file_path=code, extra={"agent_id": "a1"}), "")
        self.assertEqual(self.call("post-edit", "implementer", session="other", file_path=code), "")

    def test_post_edit_and_final_find_violations(self):
        self.start()
        path = self.write("Model/Bad.php", "<?php\n/**\n" + lines(5) + " */\nclass Bad {}\n")
        self.assertIn("max-lines", self.call("post-edit", "implementer", file_path=str(path)))
        self.assertIn("Model/Bad.php:2", self.call("final", "implementer", tool=""))
        self.assertEqual(self.call("final", "implementer", tool="", extra={"stop_hook_active": True}), "")
        path.write_text("<?php\nclass Bad {}\n")
        self.assertEqual(self.call("final", "implementer", tool=""), "")

    def test_failure_is_visible(self):
        result = self.tool("hook.py", "guard", "--role", "planner", input="not json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("hook failed", result.stderr)


def plan_text(step="R-01"):
    rule = RULES["reports"]["05-refactoring-plan.md"]
    bodies = {"План реалізації": "\n\n".join(f"**{f}:** {step if f == 'Ідентифікатор' else 'x'}" for f in rule["step_fields"]),
              "План тестування": "\n".join(f"| `{c}` | optional | x |" for c in RULES["gate"]["checks"])}
    return f"# Acme_Demo — {rule['title']}\n\n" + "\n\n".join(f"## {s}\n\n{bodies.get(s, 'x')}" for s in rule["sections"]) + "\n"


def validation_text(verdict, step="R-01"):
    rule = RULES["reports"]["06-refactoring-validation.md"]
    bodies = {"Виконання плану рефакторингу": step, "Фінальний вердикт": f"**Вердикт:** {verdict}"}
    return f"# Acme_Demo — {rule['title']}\n\n" + "\n\n".join(f"## {s}\n\n{bodies.get(s, 'x')}" for s in rule["sections"]) + "\n"


class StandaloneAnalyzerTests(unittest.TestCase):
    """Without a run the analyzer may read, write its four reports and use the temporary folder."""

    @staticmethod
    def is_denied(tool, **data):
        payload = {"session_id": "none", "tool_name": tool, "tool_input": data, "cwd": "/srv/project"}
        return hook.guard(payload, "analyzer") is not None

    def test_files(self):
        for path in ("app/code/Acme/Demo/Model/Service.php", "composer.json", ".dev/Acme_Demo/05-refactoring-plan.md"):
            self.assertTrue(self.is_denied("Write", file_path=path), path)
        for path in (".dev/Acme_Demo/01-business.md", tempfile.gettempdir() + "/baseline.txt"):
            self.assertFalse(self.is_denied("Write", file_path=path), path)

    def test_commands(self):
        for command in ("rm -rf app", "git push", "bin/magento setup:upgrade", "echo a > app/x", 'echo a > "app/x"'):
            self.assertTrue(self.is_denied("Bash", command=command), command)
        for command in ("git log -3", 'sha256sum a > "$BASE"', "grep -rn 'rm -rf > x' . 2>/dev/null", "mkdir -p .dev/Acme_Demo",
                        r'''echo "$(grep -E "<block [^>]*name=\"$n\"" a.xml)"'''):
            self.assertFalse(self.is_denied("Bash", command=command), command)


class RunTests(Fixture):
    def report(self, run, name, text):
        (run.reports / name).write_text(text, encoding="utf-8")

    def test_stage_finds_changes_of_a_readonly_role(self):
        run = self.start()
        self.manage("stage-begin", "--role", "planner")
        self.report(run, "05-refactoring-plan.md", plan_text())
        self.assertEqual(self.manage("stage-end", "--role", "planner").stdout.strip(), "stage planner OK")
        self.manage("stage-begin", "--role", "planner")
        self.write("Model/Service.php", SERVICE + "\n")
        self.report(run, "notes.md", "x")
        self.write_project("app/code/Acme/Other/Model/User.php", "<?php\n")
        result = self.manage("stage-end", "--role", "planner")
        self.assertEqual((result.returncode, len(result.stdout.splitlines())), (1, 3))

    def test_plan_structure(self):
        run = self.start()
        self.report(run, "05-refactoring-plan.md", plan_text().replace("**Рішення:**", "**Інше:**").replace("| `phpcs` |", "| x |"))
        output = self.manage("check-report", "--report", "05-refactoring-plan.md").stdout
        self.assertIn("немає полів Рішення", output)
        self.assertIn("немає рядків перевірок: phpcs", output)
        self.report(run, "05-refactoring-plan.md", plan_text().replace("## Поточні проблеми", "## Проблеми"))
        self.assertEqual(self.manage("check-report", "--report", "05-refactoring-plan.md").returncode, 1)

    def test_iteration_limit(self):
        self.start("refactor", "--max-iterations", "2")
        self.assertEqual([self.manage("iterate").returncode for _ in range(3)], [0, 0, 1])

    def test_resume_keeps_the_baseline(self):
        self.start()
        self.write("Model/Service.php", SERVICE + "\n")
        again = self.tool("refactoring_run.py", "start", "--module", self.module, "--mode", "refactor", "--session", "s2")
        self.assertEqual(again.returncode, 2)
        self.start("refactor", "--resume")
        self.assertIn("modified app/code/Acme/Demo/Model/Service.php", self.manage("diff", "--names").stdout)

    def test_module_in_vendor_has_a_baseline(self):
        for name in ("registration.php", "etc/module.xml"):
            self.write_project("vendor/acme/demo/" + name, (self.module / name).read_text())
        self.module = self.project / "vendor/acme/demo"
        self.assertEqual(self.start().changes(), {})

    def test_base_revision(self):
        git = ["git", "-C", str(self.project), "-c", "user.name=t", "-c", "user.email=t@t"]
        for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
            subprocess.run(git + command, check=True)
        self.write("Model/Service.php", SERVICE.replace("total", "sum"))
        self.start("validate", "--base", "HEAD")
        self.assertIn("-    public function total", self.manage("diff").stdout)

    def gate(self, *arguments):
        return self.tool("quality_gate.py", *arguments, "--module", self.module)

    def test_verdict_needs_agreeing_evidence(self):
        run = self.start()
        self.report(run, "05-refactoring-plan.md", plan_text())
        self.report(run, "06-refactoring-validation.md", validation_text("APPROVED"))
        self.assertIn("Quality Gate не запускався", self.manage("verdict").stdout)
        self.gate("run")
        self.assertIn("scenarios", self.manage("verdict").stdout)
        self.gate("record", "--check", "scenarios", "--status", "PASS", "--evidence", "x")
        self.report(run, "06-refactoring-validation.md", validation_text("APPROVED"))
        self.assertEqual(self.manage("verdict").stdout.strip(), "APPROVED")
        self.report(run, "06-refactoring-validation.md", validation_text("BLOCKED"))
        self.assertEqual(self.manage("verdict").returncode, 1)
        self.assertEqual(self.manage("finish").returncode, 1)
        self.report(run, "06-refactoring-validation.md", validation_text("APPROVED"))
        self.write("Model/Service.php", SERVICE + "\n")
        self.assertIn("код змінився", self.manage("verdict").stdout)
        self.write("Model/Service.php", SERVICE)
        self.assertEqual(self.manage("finish").returncode, 0)


class GateTests(Fixture):
    def check(self, run, name):
        return quality_gate.run_gate(run, "current", [name])["checks"][name]

    def test_syntax_regression_and_earlier_problem(self):
        self.write("Model/Broken.php", "<?php class {\n")
        run = self.start()
        quality_gate.run_gate(run, "baseline", ["php_syntax"])
        result = self.check(run, "php_syntax")
        self.assertEqual((result["status"], result["regressions"]), ("FAIL", 0))
        self.write("Model/Service.php", "<?php class {\n")
        self.assertEqual(self.check(run, "php_syntax")["regressions"], 1)

    def test_missing_tool_is_not_a_success(self):
        run = self.start()
        result = self.check(run, "phpcs")
        self.assertEqual(result["status"], "NOT_RUN")
        self.assertTrue(quality_gate.is_blocking(result))
        self.assertEqual(self.check(run, "unit_tests")["status"], "NOT_APPLICABLE")
        self.assertEqual(self.check(run, "di_compile")["status"], "NOT_RUN")

    def test_phpunit_runs_plainly_in_its_own_folder(self):
        self.write("Test/Unit/ATest.php", "<?php\n")
        self.write_project("dev/tests/unit/phpunit.xml.dist", "<phpunit colors=\"true\"/>")
        self.write_project("vendor/bin/phpunit", "<?php echo getcwd() === realpath(dirname(__DIR__, 2) . '/dev/tests/unit')"
                                                 " && in_array('--colors=never', $argv) ? 'OK (1 test)' : 'bad';\n")
        self.assertEqual(self.check(self.start(), "unit_tests")["status"], "PASS")

    def test_exit_code_covers_only_the_selected_checks(self):
        self.start()
        codes = [self.tool("quality_gate.py", "run", "--module", self.module, "--only", name).returncode
                 for name in ("php_syntax", "phpcs")]
        self.assertEqual(codes, [0, 1])

    def test_config_files(self):
        self.write("etc/di.xml", "<config><type></config>")
        self.assertEqual(self.check(self.start(), "config_files")["status"], "FAIL")

    def test_contracts(self):
        self.write("etc/webapi.xml", '<routes><route url="/V1/a" method="GET"/></routes>')
        run = self.start()
        self.write("etc/webapi.xml", "<routes/>")
        self.write("Model/Service.php", SERVICE.replace("total", "sum"))
        result = self.check(run, "backward_compatibility")
        self.assertEqual([f["approval"] for f in result["findings"]], ["bc:webapi.xml:route GET//V1/a"])
        self.assertIn("Service::total()", result["detail"])
        self.manage("approve", "--id", "bc:webapi.xml:route GET//V1/a", "--note", "test")
        self.assertEqual(self.check(Run.for_module(self.module), "backward_compatibility")["status"], "PASS")

    def test_removed_class_used_by_another_module(self):
        run = self.start()
        (self.module / "Model/Service.php").unlink()
        self.assertIn("Acme/Other/Model/User.php", self.check(run, "backward_compatibility")["findings"][0]["message"])

    def test_scope(self):
        run = self.start()
        self.assertEqual(self.check(run, "scope")["status"], "PASS")
        self.write_project("app/code/Acme/Other/Model/User.php", "<?php\n")
        result = self.check(run, "scope")
        self.assertEqual((result["status"], quality_gate.is_blocking(result)), ("FAIL", True))


if __name__ == "__main__":
    unittest.main()
