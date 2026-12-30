"""Extraction of a new independent module from a read-only source module (--remove-coupling)."""

import json
import re
import subprocess
from pathlib import Path

from test_framework import SERVICE, SESSION, TOOLS, Fixture, plan_text, validation_text

import extraction
import quality_gate
from common import RULES, Run

SETTINGS = RULES["extraction"]
PLAN, VALIDATION = "05-refactoring-plan.md", "06-refactoring-validation.md"
SCOPE = """**Цільове призначення:** Рахує суму цін.

Звіти: .dev/Acme_Demo/01-business.md

| ID | Функціональність | Опис | Категорія | Обґрунтування | Поточні залежності | Цільова поведінка або причина виключення |
|---|---|---|---|---|---|---|
| F-01 | Сума | x | KEEP | x | немає | x |
| F-02 | Ставка | x | GENERALIZE | x | Acme_Crm | конфігурація |
| F-03 | Експорт у CRM | x | EXCLUDE | x | Acme_Crm | лише для проєкту |

**Ознаки F-03:** `crm_export`
**Ознаки проєкту:** `yellowshop`
"""
README = "# Totals\n\nVendor_Totals.\n\n" + "".join(f"## {s}\n\nText.\n\n" for s in SETTINGS["readme_sections"])
COMPOSER = {"name": "vendor/module-totals", "type": "magento2-module", "require": {"magento/framework": "*"},
            "autoload": {"files": ["registration.php"], "psr-4": {"Vendor\\Totals\\": ""}}}
TARGET = {
    "registration.php": "<?php\n\\Magento\\Framework\\Component\\ComponentRegistrar::register("
                        "'module', 'Vendor_Totals', __DIR__);\n",
    "etc/module.xml": '<?xml version="1.0"?>\n<config><module name="Vendor_Totals"/></config>\n',
    "composer.json": json.dumps(COMPOSER),
    "README.md": README,
    "Model/Total.php": SERVICE.replace("Acme\\Demo", "Vendor\\Totals").replace("class Service", "class Total"),
}


def extraction_plan(scope=SCOPE, features="F-01, F-02"):
    text = plan_text().replace("Acme_Demo", "Vendor_Totals")
    text = text.replace("## Мета та межі рефакторингу\n\nx", "## Мета та межі рефакторингу\n\n" + scope)
    return text.replace("**Проблема:** x", f"**Проблема:** {features}")


def extraction_validation(verdict="APPROVED", status="PASS", features="F-01 F-02 F-03", criteria=tuple(SETTINGS["criteria"])):
    rows = "\n".join(f"| {i} | x | {status} | x |" for i in criteria)
    text = validation_text(verdict, f"R-01 {features}").replace("Acme_Demo", "Vendor_Totals")
    return text.replace("## Сумісність та регресії\n\nx", "## Сумісність та регресії\n\n" + rows)


class ExtractionFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.target = self.project / "app/code/Vendor/Totals"
        self.write_project("app/code/Acme/Crm/etc/module.xml", '<config><module name="Acme_Crm"/></config>')
        self.write_project("app/code/Acme/Crm/composer.json", '{"name": "acme/module-crm"}')
        self.write_project("app/code/Acme/Crm/etc/db_schema.xml", '<schema><table name="acme_crm_client"/></schema>')
        self.write_project("app/design/frontend/Acme/yellow/theme.xml", "<theme/>")
        self.write_project("vendor/magento/module-stock/etc/module.xml", '<config><module name="Magento_Stock"/></config>')

    def start_extraction(self, mode="generalize", target="Totals", *arguments):
        self.start(mode, "--remove-coupling", *arguments)
        if target:
            result = self.manage("target", "--name", target, "--purpose", "Рахує суму")
            self.assertEqual(result.returncode, 0, result.stderr)
        return Run.for_module(self.module)

    def write_plan(self, run, text=None):
        (run.reports / PLAN).write_text(text or extraction_plan(), encoding="utf-8")

    def create_target(self, **changed):
        for name, content in {**TARGET, **changed}.items():
            self.write_project("app/code/Vendor/Totals/" + name, content)

    def found(self, run, rule=None):
        return [f["rule"] for f in extraction.independence(run)[0] if not rule or f["rule"] == rule]

    def guard(self, role, path=None, command=None):
        data = {"file_path": str(path)} if path else {"command": command}
        payload = {"session_id": SESSION, "tool_name": "Edit" if path else "Bash", "tool_input": data, "cwd": str(self.project)}
        result = self.tool("hook.py", "guard", "--role", role, input=json.dumps(payload))
        self.assertEqual(result.returncode, 0, result.stderr)
        return "deny" in result.stdout


class ExtractionRunTests(ExtractionFixture):
    def test_without_the_flag_nothing_changes(self):
        run = self.start("generalize")
        self.assertEqual((run.source, run.root, run.reports.name), (None, self.module, "Acme_Demo"))
        self.assertEqual(self.manage("target", "--name", "Totals", "--purpose", "x").returncode, 2)
        names = quality_gate.checks_of(run)
        self.assertFalse([n for n, rule in names.items() if rule.get("extraction_only")])
        self.assertFalse(self.guard("implementer", self.module / "Model/Service.php"))
        rows = "".join(f"| `{c}` | optional | x |\n" for c in names)
        (run.reports / PLAN).write_text(re.sub(r"(\| `\w+` \| optional \| x \|\n?)+", rows, plan_text()), encoding="utf-8")
        self.assertEqual(self.manage("check-report", "--report", PLAN).stdout.strip(), "OK")

    def test_options(self):
        for arguments in (["--mode", "refactor"], ["--mode", "validate"], ["--mode", "plan", "--allow", str(self.project / "x")],
                          ["--mode", "plan", "--base", "HEAD"], ["--mode", "plan", "--module", str(self.project / "app/code/Acme/Crm")]):
            with self.subTest(arguments):
                result = self.tool("refactoring_run.py", "start", "--module", self.module, "--remove-coupling", *arguments)
                self.assertEqual(result.returncode, 2, result.stdout)

    def test_pending_run_writes_only_analysis(self):
        run = self.start_extraction(target=None)
        self.assertTrue(run.is_pending)
        self.assertFalse(self.guard("analyzer", run.report_path("01-business.md")))
        for role in ("planner", "implementer", "validator"):
            for path in (run.reports / PLAN, self.target / "a.php", self.module / "a.php"):
                self.assertTrue(self.guard(role, path))
        for command in (["verdict"], ["finish"], ["check-report", "--report", PLAN]):
            self.assertEqual(self.manage(*command).returncode, 2)
        self.manage("stage-begin", "--role", "planner")
        self.assertEqual(self.manage("stage-end", "--role", "planner").returncode, 0)

    def test_target_names(self):
        self.start_extraction(target=None)
        for name in ("Other_Totals", "totals", "../Totals", "Vendor_", "To tals"):
            self.assertEqual(self.manage("target", "--name", name, "--purpose", "x").returncode, 2, name)
        self.assertEqual(self.manage("target", "--name", "Totals", "--purpose", " ").returncode, 2)
        self.assertEqual(self.manage("target", "--name", "Vendor_Totals", "--purpose", "x").returncode, 0)
        run = Run.for_module(self.module)
        self.assertEqual((run.data["module"], run.root, run.reports), ("Vendor_Totals", self.target, self.project / ".dev/Vendor_Totals"))
        self.assertFalse(self.target.exists())
        self.assertEqual(Run.for_module(self.target / "Model").folder, run.folder)
        self.assertEqual(self.manage("target", "--name", "Else", "--purpose", "x").returncode, 2)

    def test_existing_target_is_not_overwritten(self):
        self.create_target()
        self.start_extraction(target=None)
        result = self.manage("target", "--name", "Totals", "--purpose", "x")
        self.assertEqual(result.returncode, 2)
        self.assertIn("вже існує: файлів 5", result.stderr)
        self.assertTrue(Run.for_module(self.module).is_pending)
        self.assertEqual(self.manage("target", "--name", "Totals", "--purpose", "x", "--continue").returncode, 0)
        run = Run.for_module(self.module)
        self.assertEqual((self.target / "README.md").read_text(), README)
        self.assertTrue((run.folder / "target-before/README.md").exists())
        self.assertEqual(set(run.changes().values()), {"added"})

    def test_resume_needs_the_same_flag(self):
        self.start_extraction()
        start = ["refactoring_run.py", "start", "--module", self.module, "--mode", "generalize", "--resume"]
        self.assertEqual(self.tool(*start).returncode, 2)
        self.assertEqual(self.tool(*start, "--remove-coupling").returncode, 0)

    def test_untracked_files_are_seen_and_source_changes_are_caught(self):
        git = ["git", "-C", str(self.project), "-c", "user.name=t", "-c", "user.email=t@t"]
        self.write_project(".gitignore", "app/code/Acme/Demo\n")
        for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
            subprocess.run(git + command, check=True)
        run = self.start_extraction()
        self.manage("stage-begin", "--role", "implementer")
        self.create_target()
        self.assertEqual(self.manage("stage-end", "--role", "implementer").returncode, 0)
        self.assertEqual(len(self.manage("diff", "--names").stdout.splitlines()), 5)
        self.assertEqual(quality_gate.run_gate(run, "current", ["scope"])["checks"]["scope"]["status"], "PASS")
        self.manage("stage-begin", "--role", "implementer")
        self.write("Model/Service.php", SERVICE + "\n")
        self.write("Model/New.php", "<?php\n")
        result = self.manage("stage-end", "--role", "implementer")
        self.assertEqual((result.returncode, result.stdout.count("змінено модуль-донор")), (1, 2))
        check = quality_gate.run_gate(run, "current", ["source_unchanged"])["checks"]["source_unchanged"]
        self.assertTrue(quality_gate.is_blocking(check))
        self.assertEqual(len(run.source_changes()), 2)


class ExtractionGuardTests(ExtractionFixture):
    def test_only_the_target_is_writable(self):
        run = self.start_extraction()
        source_reports = self.project / ".dev/Acme_Demo"
        allowed = {("implementer", self.target / "Model/A.php"), ("planner", run.reports / PLAN),
                   ("validator", run.reports / VALIDATION), ("analyzer", source_reports / "02-technical.md")}
        paths = [self.target / "Model/A.php", self.module / "Model/Service.php", self.project / "app/code/Acme/Crm/a.php",
                 self.project / "vendor/magento/module-stock/a.php", run.reports / PLAN, run.reports / VALIDATION,
                 source_reports / PLAN, source_reports / "02-technical.md", run.reports / "02-technical.md"]
        for role in ("implementer", "planner", "validator", "analyzer", "comments-validator"):
            for path in paths:
                with self.subTest(role=role, path=str(path.relative_to(self.project))):
                    self.assertEqual(not self.guard(role, path), (role, path) in allowed)
        for path in (self.target / "a.php", self.module / "a.php", source_reports / PLAN):
            self.assertTrue(self.guard("orchestrator", path))

    def test_shell_cannot_change_the_source(self):
        self.start_extraction()
        for command in ("rm app/code/Acme/Demo/Model/Service.php", "sed -i s/a/b/ app/code/Acme/Demo/x.php",
                        f"cd {self.module} && touch a", "cp -r app/code/Acme/Demo app/code/Vendor/Totals"):
            self.assertTrue(self.guard("implementer", command=command), command)
        for command in ("cat app/code/Acme/Demo/x.php", "rm app/code/Vendor/Totals/old.php", "mkdir -p app/code/Vendor/Totals/Model"):
            self.assertFalse(self.guard("implementer", command=command), command)

    def test_plan_mode_creates_no_code(self):
        run = self.start_extraction("plan")
        self.assertTrue(self.guard("implementer", self.target / "a.php"))
        self.assertTrue(self.guard("implementer", command="touch app/code/Vendor/a"))
        self.write_plan(run)
        self.assertEqual(self.manage("check-report", "--report", PLAN).stdout.strip(), "OK")
        self.assertEqual(self.manage("finish").returncode, 0)
        self.assertFalse(self.target.exists())

    def test_post_edit_reports_excluded_functionality(self):
        run = self.start_extraction()
        self.write_plan(run)
        self.create_target()
        path = self.target / "Model/Export.php"
        payload = json.dumps({"session_id": SESSION, "tool_input": {"file_path": str(path)}})
        path.write_text("<?php\nnamespace Vendor\\Totals\\Model;\nclass Export { private $path = 'CRM_Export/url'; }\n")
        self.assertIn("F-03", self.tool("hook.py", "post-edit", input=payload).stdout)
        self.assertIn("F-03", self.tool("hook.py", "final", input=payload).stdout)
        path.unlink()
        self.assertEqual(self.tool("hook.py", "final", input=payload).stdout, "")


class ExtractionPlanTests(ExtractionFixture):
    def problems(self, text):
        run = Run.for_module(self.module)
        self.write_plan(run, text)
        return self.manage("check-report", "--report", PLAN).stdout

    def test_classification(self):
        self.start_extraction()
        self.assertEqual(self.problems(extraction_plan()).strip(), "OK")
        cases = {
            "EXCLUDE згадано у кроці": extraction_plan(features="F-01, F-02, F-03"),
            "F-02: жоден крок": extraction_plan(features="F-01"),
            "категорія має бути": extraction_plan(SCOPE.replace("KEEP", "MAYBE")),
            "немає рядка **Цільове призначення:**": extraction_plan(SCOPE.replace("**Цільове призначення:**", "Мета:")),
            "немає рядка **Ознаки F-03:**": extraction_plan(SCOPE.replace("**Ознаки F-03:**", "F-03:")),
            "немає рядка **Ознаки проєкту:**": extraction_plan(SCOPE.replace("**Ознаки проєкту:**", "x")),
            "немає посилання на звіти донора": extraction_plan(SCOPE.replace(".dev/Acme_Demo", "x")),
            "F-01: потрібні непорожні колонки": extraction_plan(SCOPE.replace("| F-01 | Сума | x |", "| F-01 | Сума | |")),
            "повторюються: F-01": extraction_plan(SCOPE.replace("| F-02", "| F-01")),
            "немає рядків перевірок: independence": extraction_plan().replace("| `independence` |", "| x |"),
        }
        for message, text in cases.items():
            with self.subTest(message):
                self.assertIn(message, self.problems(text))


class IndependenceTests(ExtractionFixture):
    def setUp(self):
        super().setUp()
        self.run_state = self.start_extraction()
        self.write_plan(self.run_state)
        self.create_target()

    def test_independent_module_is_clean(self):
        self.assertEqual(extraction.independence(self.run_state)[0], [])
        self.assertEqual(self.found(self.run_state), [])

    def test_ties_to_the_project(self):
        cases = {
            "use Acme\\Demo\\Model\\Service;": "source-module",
            "// See Acme_Demo": "source-module",
            "$a = \\Acme\\Crm\\Model\\Client::class;": "project-module",
            "$t = 'acme_crm_client';": "project-table",
            "$t = 'frontend/Acme/yellow';": "project-theme",
            "$u = 'https://YellowShop.example';": "excluded",
            "$k = ['private_key' => 'sandbox7Fq29ZkLm3PpQw81'];": "secret",
        }
        for code, rule in cases.items():
            with self.subTest(code):
                path = self.write_project("app/code/Vendor/Totals/Model/Tie.php", f"<?php\n{code}\n")
                self.assertEqual(self.found(self.run_state), [rule])
                path.unlink()

    def test_justified_external_dependencies_stay(self):
        self.write_project("app/code/Vendor/Totals/Model/Client.php",
                           "<?php\nuse Magento\\Stock\\Model\\Calculator;\nuse GuzzleHttp\\Client;\n$u = 'https://api.pay.example/v3';\n")
        self.assertEqual(self.found(self.run_state), ["undeclared-dependency"])
        self.create_target(**{"composer.json": json.dumps({**COMPOSER, "require": {
            "magento/framework": "*", "magento/module-stock": "*", "guzzlehttp/guzzle": "*"}})})
        self.assertEqual(self.found(self.run_state), [])

    def test_approved_dependency(self):
        self.write_project("app/code/Vendor/Totals/Model/Tie.php", "<?php\nuse Acme\\Crm\\A;\n")
        self.assertEqual(self.found(self.run_state), ["project-module"])
        self.manage("approve", "--id", "dependency:Acme_Crm", "--note", "x")
        self.assertEqual(self.found(Run.for_module(self.module)), [])

    def test_structure(self):
        self.create_target(**{"Model/Total.php": SERVICE, "composer.json": '{"name": "acme/x", "require": {"acme/module-crm": "*"}}'})
        found = self.found(self.run_state)
        self.assertEqual([found.count(r) for r in ("namespace", "source-module", "composer", "project-package")], [1, 1, 2, 1])
        (self.target / "composer.json").unlink()
        self.assertIn("structure", self.found(self.run_state))

    def test_copies_and_shared_configuration_are_notes(self):
        self.write("Model/Calculation.php", "<?php\n" + "".join(f"$value{i} = $this->calculate({i});\n" for i in range(9)))
        self.write("etc/config.xml", "<config><default><acme><general><rate>1</rate></general></acme></default></config>")
        for name in ("Model/Calculation.php", "etc/config.xml"):
            self.write_project("app/code/Vendor/Totals/" + name, (self.module / name).read_text())
        found, notes = extraction.independence(self.run_state)
        self.assertEqual((found, len(notes)), ([], 2))
        self.assertEqual(extraction.copies(self.run_state)[0]["source"], "app/code/Acme/Demo/Model/Calculation.php")
        self.assertIn("acme/general/rate", notes[1])

    def test_readme(self):
        self.assertEqual(extraction.readme(self.run_state), [])
        cases = {"## Usage": README.replace("## Usage", "## Use"), "англійською": README + "Опис\n",
                 "License": README + "## License\n\nMIT\n", "порожній розділ «Features»": README.replace("## Features\n\nText.", "## Features"),
                 "немає назви": README.replace("Vendor_Totals", "x"), "довший": README + "x\n" * 200}
        for message, text in cases.items():
            with self.subTest(message):
                (self.target / "README.md").write_text(text)
                self.assertIn(message, extraction.readme(self.run_state)[0]["message"])
        (self.target / "README.md").unlink()
        self.assertIn("відсутній", extraction.readme(self.run_state)[0]["message"])

    def test_isolated_compile_without_magento_is_not_a_success(self):
        self.write_plan(self.run_state, extraction_plan().replace("`isolated_compile` | optional", "`isolated_compile` | required"))
        result = quality_gate.run_gate(self.run_state, "current", ["isolated_compile"])["checks"]["isolated_compile"]
        self.assertEqual((result["status"], quality_gate.is_blocking(result)), ("NOT_RUN", True))

    def test_verdict(self):
        run, report = self.run_state, self.run_state.reports / VALIDATION
        report.write_text(extraction_validation(criteria=("I-01",), features="F-01"), encoding="utf-8")
        output = self.manage("verdict").stdout
        self.assertIn("F-02, F-03", output)
        self.assertIn("I-02", output)

        def verdict(text):
            self.tool("quality_gate.py", "run", "--module", self.module)
            self.tool("quality_gate.py", "record", "--check", "scenarios", "--status", "PASS", "--evidence", "x", "--module", self.module)
            report.write_text(text, encoding="utf-8")
            return self.manage("verdict").stdout
        self.assertEqual(verdict(extraction_validation()).strip(), "APPROVED")
        self.assertIn("I-04 не підтверджено: FAIL", verdict(extraction_validation(status="FAIL")))
        self.assertIn("I-10 не підтверджено: NOT_RUN", verdict(extraction_validation(status="NOT_RUN")))
        self.assertTrue(verdict(extraction_validation("BLOCKED")).startswith("BLOCKED"))
        self.write_project("app/code/Vendor/Totals/Model/Tie.php", "<?php\nuse Acme\\Crm\\A;\n")
        self.assertIn("independence", verdict(extraction_validation()))
        (self.target / "Model/Tie.php").unlink()
        self.assertEqual(verdict(extraction_validation()).strip(), "APPROVED")
        self.write("Model/Service.php", SERVICE + "\n")
        self.assertIn("змінено модуль-донор", self.manage("verdict").stdout)
        self.write("Model/Service.php", SERVICE)
        self.assertEqual(self.manage("finish").returncode, 0)


class ExtractionDefinitionTests(ExtractionFixture):
    def test_the_flag_activates_the_skill(self):
        root = TOOLS.parent.parent
        orchestrator = (root / "skills/magento-refactoring-orchestrator/SKILL.md").read_text()
        workflow = (root / "skills/magento-refactoring-orchestrator/remove-coupling.md").read_text()
        self.assertIn("--remove-coupling", orchestrator)
        self.assertIn("remove-coupling.md", orchestrator)
        self.assertIn("magento-cross-project-extraction/SKILL.md", workflow)
        for agent in ("refactoring-planner", "refactoring-implementer", "refactoring-validator"):
            text = (root / f"agents/{agent}.md").read_text()
            self.assertIn("**With `--remove-coupling`**", text)
            self.assertIn("magento-cross-project-extraction/SKILL.md", text)

    def test_models_and_effort_are_unchanged(self):
        expected = {"magento-module-analyzer": ("claude-opus-5-6", "high"), "refactoring-planner": ("claude-opus-5-6", "high"),
                    "refactoring-implementer": ("claude-sonnet-5-6", "medium"), "comments-validator": ("claude-sonnet-5-6", "high"),
                    "refactoring-validator": ("claude-opus-5-6", "high")}
        for agent, (model, effort) in expected.items():
            text = (Path(TOOLS).parent.parent / f"agents/{agent}.md").read_text()
            self.assertIn(f"\nmodel: {model}\neffort: {effort}\n", text)
