"""Runs the technical checks of a module and separates regressions from earlier problems."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from collections import Counter
from pathlib import Path

import comment_check
import extraction
from comment_scan import extension
from common import FRAMEWORK, RULES, FrameworkError, Run, finding, inspect_php, is_inside, read_json, read_text, write_json

GATE = RULES["gate"]
CHECKS = GATE["checks"]
XML_IDENTITY = {
    "webapi.xml": {"route": ("method", "url")},
    "db_schema.xml": {"table": ("name",), "column": ("name",), "constraint": ("referenceId",)},
    "system.xml": {"section": ("id",), "group": ("id",), "field": ("id",)},
    "acl.xml": {"resource": ("id",)},
    "events.xml": {"observer": ("name",)},
    "crontab.xml": {"job": ("name",)},
    "di.xml": {"virtualType": ("name",), "plugin": ("name",), "preference": ("for",)},
    "communication.xml": {"topic": ("name",)},
}
COMPARED_WITH_START = ("comments", "backward_compatibility", "scope", "scenarios", "source_unchanged",
                       "independence", "readme", "isolated_compile")
CONTRACT_XML = ("webapi.xml", "db_schema.xml", "system.xml", "acl.xml", "communication.xml")


def checks_of(run):
    return {name: rule for name, rule in CHECKS.items() if run.source or not rule.get("extraction_only")}


def outcome(status, method, detail="", findings=()):
    return {"status": status, "method": method, "detail": detail, "findings": list(findings)}


def not_run(reason, method=""):
    return outcome("NOT_RUN", method, reason)


def by_findings(method, findings, detail=""):
    return outcome("FAIL" if findings else "PASS", method, detail or f"{len(findings)} problems", findings)


class Environment:
    """Where PHP tools of the project run: configured prefix, its running container, or the host."""

    def __init__(self, run):
        self.project = run.project
        self.config = read_json(run.project / ".claude/magento-refactoring.json", {})
        self.prefix = self.config.get("exec")
        self.container_root = self.config.get("container_root", str(run.project))
        if self.prefix is None:
            self.prefix = self.detect_container()
        self.tools = Path(self.config.get("tools_root", run.project)).expanduser()

    def detect_container(self):
        listed = self.execute(["docker", "ps", "--format", "{{.Names}}"])
        names = [n for n in listed.stdout.split() if "php" in n and "debug" not in n] if listed else []
        for name in names:
            mounts = self.execute(["docker", "inspect", name, "--format", "{{json .Mounts}}"])
            for mount in json.loads(mounts.stdout or "[]") if mounts else []:
                if mount.get("Source") == str(self.project):
                    self.container_root = mount["Destination"]
                    return ["docker", "exec", "-i", "-w", self.container_root, name]
        return []

    @staticmethod
    def execute(command, **options):
        try:
            return subprocess.run(command, capture_output=True, text=True, errors="replace",
                                  timeout=GATE["timeout_seconds"], **options)
        except (OSError, subprocess.TimeoutExpired):
            return None

    def inner(self, path):
        path = str(path)
        return path.replace(str(self.project), self.container_root, 1) if self.prefix else path

    def host(self, path):
        return path.replace(self.container_root, str(self.project), 1) if self.prefix else path

    def tool(self, name):
        path = self.tools / "vendor/bin" / name
        return path if path.exists() else None

    def php(self, *arguments, folder=None):
        """Runs PHP for the project, in the given folder of it; tools from another folder run on the host."""
        uses_project = self.tools == self.project or not str(arguments[0]).startswith(str(self.tools))
        php = self.config.get("php", "php")
        flags = ["-d", "memory_limit=-1", "-d", "display_errors=0"]
        folder = folder or self.project
        if uses_project:
            inside = ["sh", "-c", 'cd "$1" && shift && exec "$@"', "sh", self.inner(folder)] if self.prefix else []
            command = [*self.prefix, *inside, php, *flags, *(self.inner(a) for a in arguments)]
        else:
            command = [os.environ.get("MAGENTO_REFACTORING_PHP", "php"), *flags, *map(str, arguments)]
        return self.execute(command, cwd=folder)

    def describe(self):
        return " ".join(self.prefix) or "host"

    def minimum_php_image(self):
        """A local Docker image with the minimum PHP version; never pulls one."""
        if "minimum_php_image" in self.config:
            return self.config["minimum_php_image"]
        version = re.escape(RULES["minimum_php"])
        listed = self.execute(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"])
        names = listed.stdout.split() if listed else []
        return next((n for n in sorted(names, key=len) if re.search(rf"php[^:]*:{version}\b", n)), None)

    def is_production(self):
        env = self.project / "app/etc/env.php"
        return env.exists() and bool(re.search(r"MAGE_MODE'\s*=>\s*'production'", read_text(env)))


class Gate:
    def __init__(self, run):
        self.run = run
        self.env = Environment(run)
        self.files = run.current_files()
        self.php_files = [f for f in self.files if extension(f) in ("php", "phtml")]

    def phpcs(self):
        standard = next((n for n in ("phpcs.xml", "phpcs.xml.dist", ".phpcs.xml", ".phpcs.xml.dist")
                         if (self.run.project / n).exists()), None)
        return self.run_phpcs(str(self.run.project / standard) if standard else "Magento2")

    def run_phpcs(self, standard, *options):
        tool = self.env.tool("phpcs")
        if not self.php_files:
            return outcome("NOT_APPLICABLE", "phpcs", "немає PHP-файлів")
        if not tool:
            return not_run("phpcs не встановлено у проєкті; вкажіть tools_root у .claude/magento-refactoring.json")
        method = f"phpcs --standard={standard} {' '.join(options)}".strip()
        if "/" not in standard:
            installed = self.env.php(tool, "-i")
            if not installed or not re.search(rf"\b{standard}\b", installed.stdout):
                return not_run(f"стандарт {standard} не встановлено", method)
        result = self.env.php(tool, "-q", "--report=json", f"--standard={standard}", "--extensions=php,phtml",
                              *options, *self.php_files)
        report = self.parse_json(result)
        if report is None:
            return not_run(f"phpcs не повернув звіт: {self.tail(result)}", method)
        found, warnings = [], 0
        for file, data in report["files"].items():
            for message in data["messages"]:
                if message["type"] == "ERROR":
                    found.append(finding(self.name(file), message["source"], message["message"], message["line"]))
                else:
                    warnings += 1
        return by_findings(method, found, f"{len(found)} errors, {warnings} warnings")

    def php_syntax(self):
        if not self.php_files:
            return outcome("NOT_APPLICABLE", "php -l", "немає PHP-файлів")
        script = 'for f; do php -d display_errors=1 -l "$f" 2>&1 | grep -v "^No syntax errors" | grep . ; done; true'
        paths = [self.env.inner(f) for f in self.php_files]
        result = self.env.execute([*self.env.prefix, "sh", "-c", script, "sh", *paths])
        method = f"php -l ({self.env.describe()})"
        if not result or result.returncode != 0:
            return not_run(f"php -l не виконано: {self.tail(result)}", method)
        return by_findings(method, self.lint_findings(result.stdout))

    def lint_findings(self, output):
        found = []
        for line in output.splitlines():
            match = re.search(r"(?:error|Deprecated|Warning)\b.*? in (\S+) on line (\d+)", line)
            if match and "Errors parsing" not in line:
                message = line.split(" in ")[0].removeprefix("PHP ").strip()
                found.append(finding(self.name(match.group(1)), "php -l", message, int(match.group(2))))
        return list({(f["file"], f["line"]): f for f in found}.values())

    def php_compatibility(self):
        if not self.php_files:
            return outcome("NOT_APPLICABLE", "PHPCompatibility", "немає PHP-файлів")
        version = RULES["minimum_php"]
        checked = self.run_phpcs("PHPCompatibility", "--runtime-set", "testVersion", f"{version}-")
        builtin = [finding(self.name(file), "php-inspect", f"{i['feature']} недоступно в PHP {version}", i["line"])
                   for file, info in inspect_php(self.php_files).items() for i in info["issues"]]
        if checked["status"] in ("PASS", "FAIL"):
            return by_findings(checked["method"] + " + php_inspect.php", checked["findings"] + builtin)
        lint = self.minimum_php_lint()
        method = f"php_inspect.php + php -l у PHP {version} (PHPCompatibility недоступний)"
        if lint is None and not builtin:
            return not_run(f"немає PHPCompatibility та локального образу PHP {version}; вбудована перевірка чиста", method)
        return by_findings(method, builtin + (lint or []))

    def minimum_php_lint(self):
        """Problems found by the real minimum PHP version, or None when it is unavailable."""
        image = self.env.minimum_php_image()
        if not image:
            return None
        script = 'for f; do php -d display_errors=1 -l "$f" 2>&1 | grep -v "^No syntax errors" | grep . ; done; php -v'
        result = self.env.execute(["docker", "run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "sh",
                                   "-v", f"{self.run.project}:{self.run.project}:ro", image, "-c", script, "sh",
                                   *map(str, self.php_files)])
        if not result or f"PHP {RULES['minimum_php']}" not in result.stdout:
            return None
        return self.lint_findings(result.stdout)

    def static_analysis(self):
        tool = self.env.tool("phpstan")
        if not self.php_files:
            return outcome("NOT_APPLICABLE", "phpstan", "немає PHP-файлів")
        if not tool:
            return not_run("phpstan не встановлено у проєкті")
        config = next((n for n in ("phpstan.neon", "phpstan.neon.dist") if (self.run.project / n).exists()), None)
        options = ["-c", self.run.project / config] if config else ["--level=1"]
        result = self.env.php(tool, "analyse", "--error-format=json", "--no-progress", *options, self.run.root)
        report = self.parse_json(result)
        if report is None:
            return not_run(f"phpstan не повернув звіт: {self.tail(result)}", "phpstan analyse")
        found = [finding(self.name(file), "phpstan", m["message"], m["line"] or 0)
                 for file, data in dict(report["files"] or {}).items() for m in data["messages"]]
        found += [finding("", "phpstan", message) for message in report.get("errors", [])]
        return by_findings(f"phpstan analyse ({config or 'level 1'})", found)

    def unit_tests(self):
        return self.phpunit("unit", "Test/Unit")

    def integration_tests(self):
        if not (self.run.root / "Test/Integration").is_dir():
            return outcome("NOT_APPLICABLE", "phpunit", "модуль не має Test/Integration")
        if not (self.run.project / "dev/tests/integration/etc/install-config-mysql.php").exists():
            return not_run("тестову базу не налаштовано (install-config-mysql.php)")
        return self.phpunit("integration", "Test/Integration")

    def phpunit(self, suite, folder):
        tests = self.run.root / folder
        if not tests.is_dir():
            return outcome("NOT_APPLICABLE", "phpunit", f"модуль не має {folder}")
        tool = self.env.tool("phpunit")
        base = self.run.project / "dev/tests" / suite
        config = next((base / n for n in ("phpunit.xml", "phpunit.xml.dist") if (base / n).exists()), None)
        if not tool or not config:
            return not_run("phpunit або його конфігурацію не знайдено")
        if self.env.is_production():
            return not_run("середовище у production mode")
        method = f"phpunit -c {self.run.relative(config)} {folder}"
        result = self.env.php(tool, "--do-not-cache-result", "--colors=never", "-c", config, tests, folder=base)
        output = result.stdout if result else ""
        if result and result.returncode == 0 and re.search(r"^OK\b", output, re.M):
            return outcome("PASS", method, re.search(r"^OK\b.*", output, re.M).group(0))
        failed = [finding("", "phpunit", name) for name in re.findall(r"^\d+\) (\S+::.+)$", output, re.M)]
        if failed:
            return outcome("FAIL", method, self.tail(result), failed)
        return not_run(f"phpunit не дав результату: {self.tail(result)}", method)

    def di_compile(self):
        if self.env.is_production():
            return not_run("середовище у production mode")
        if not (self.run.project / "bin/magento").exists():
            return not_run("bin/magento не знайдено")
        result = self.env.php(self.run.project / "bin/magento", "setup:di:compile")
        method = "bin/magento setup:di:compile"
        if result and result.returncode == 0:
            return outcome("PASS", method, "compiled")
        return outcome("FAIL", method, "", [finding("", "di", self.tail(result))]) if result else not_run("тайм-аут", method)

    def source_unchanged(self):
        found = [finding(self.run.relative_or_full(p), "source", "модуль-донор змінено") for p in self.run.source_changes()]
        return by_findings("порівняння модуля-донора з початковим станом", found)

    def independence(self):
        found, notes = extraction.independence(self.run)
        return by_findings("extraction.py check", found, "; ".join([f"{len(found)} problems", *notes]))

    def readme(self):
        return by_findings("extraction.py check", extraction.readme(self.run))

    def isolated_compile(self):
        """Compiles the module in a temporary Magento that has no other custom modules and no database."""
        method = f"setup:di:compile в ізольованому Magento ({self.env.describe()})"
        packages = extraction.required_packages(self.run)
        script = (FRAMEWORK / "isolated_compile.sh").read_text(encoding="utf-8")
        vendor_and_module = "/".join(self.run.root.parts[-2:])
        result = self.env.execute([*self.env.prefix, "sh", "-c", script, "sh", self.env.container_root
                                   if self.env.prefix else str(self.run.project), self.env.inner(self.run.root),
                                   vendor_and_module, self.env.config.get("php", "php"), *packages])
        if not result or result.returncode not in (0, 1):
            return not_run(f"ізольований Magento не зібрано: {self.tail(result)}", method)
        if result.returncode == 0:
            return outcome("PASS", method, result.stdout.strip().splitlines()[0])
        return outcome("FAIL", method, "", [finding("", "isolated", self.tail(result))])

    def config_files(self):
        xml_files = [f for f in self.files if extension(f) == "xml"]
        schemas = [f for f in self.files if extension(f) == "graphqls"]
        found, notes = [], []
        well_formed = []
        for file in xml_files:
            try:
                ElementTree.parse(file)
                well_formed.append(file)
            except ElementTree.ParseError as error:
                found.append(finding(self.name(file), "xml", str(error), error.position[0]))
        found += self.validate_xsd(well_formed, notes)
        if schemas:
            script = ("require 'vendor/autoload.php'; foreach (array_slice($argv, 1) as $f) { try {"
                      " GraphQL\\Language\\Parser::parse(file_get_contents($f)); } catch (GraphQL\\Error\\SyntaxError $e) {"
                      " echo json_encode([$f, $e->getMessage()]), \"\\n\"; } } echo 'done';")
            result = self.env.php("-r", script, "--", *schemas)
            if result and result.stdout.endswith("done"):
                rows = [json.loads(line) for line in result.stdout.splitlines()[:-1]]
                found += [finding(self.name(self.env.host(f)), "graphql", m) for f, m in rows]
            else:
                notes.append(f"GraphQL не перевірено: {self.tail(result)}")
        if not xml_files and not schemas:
            return outcome("NOT_APPLICABLE", "xml, graphql", "немає файлів")
        method = "XML parser + xmllint --schema + webonyx parser"
        if notes and not found:
            return not_run("; ".join(notes), method)
        return by_findings(method, found, "; ".join([f"{len(found)} problems", *notes]))

    def validate_xsd(self, files, notes):
        framework = next((p for p in (self.run.project / "vendor/magento/framework",
                                      self.run.project / "lib/internal/Magento/Framework") if p.is_dir()), None)
        urns = {file: re.search(r"noNamespaceSchemaLocation\s*=\s*[\"'](urn:[^\"']+)", read_text(file)) for file in files}
        urns = {file: match.group(1) for file, match in urns.items() if match}
        if not urns:
            return []
        if not framework or not self.env.execute(["xmllint", "--version"]):
            notes.append("XSD не перевірено: немає Magento Framework або xmllint")
            return []
        entries = [f'<rewriteURI uriStartString="urn:magento:framework:" rewritePrefix="{framework.as_uri()}/"/>']
        entries += [f'<rewriteURI uriStartString="urn:magento:module:{name}:" rewritePrefix="{folder.as_uri()}/"/>'
                    for name, folder in self.module_folders()]
        found = []
        with tempfile.NamedTemporaryFile("w", suffix=".xml") as catalog:
            catalog.write('<catalog xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog">' + "".join(entries) + "</catalog>")
            catalog.flush()
            for file, schema in urns.items():
                result = self.env.execute(["xmllint", "--nonet", "--noout", "--schema", schema, str(file)],
                                          env={**os.environ, "XML_CATALOG_FILES": catalog.name})
                if result and result.returncode in (3, 4):
                    for line in result.stderr.splitlines():
                        match = re.match(rf"{re.escape(str(file))}:(\d+): (.+)", line)
                        if match:
                            found.append(finding(self.name(file), "xsd", match.group(2), int(match.group(1))))
                elif not result or result.returncode != 0:
                    notes.append(f"{self.name(file)}: XSD не завантажено ({self.tail(result)[:120]})")
        return found

    def module_folders(self):
        """Names and folders of the modules whose XSD may be referenced."""
        patterns = ("vendor/*/*/etc/module.xml", "vendor/*/*/src/etc/module.xml", "app/code/*/*/etc/module.xml")
        for pattern in patterns:
            for file in self.run.project.glob(pattern):
                match = re.search(r"<module\b[^>]*\bname\s*=\s*[\"'](\w+)", read_text(file))
                if match:
                    yield match.group(1), file.parent.parent

    def comments(self):
        findings = comment_check.check(self.run) if self.run.has_baseline else comment_check.check(self.run, self.files)
        errors = [finding(f["file"], f["rule"], f["message"] + f" «{f['snippet']}»", f["line"])
                  for f in findings if f["severity"] == "error"]
        return by_findings("comment_check.py check", errors, f"{len(errors)} errors, {len(findings) - len(errors)} warnings")

    def backward_compatibility(self):
        if self.run.source:
            return outcome("NOT_APPLICABLE", "", "новий модуль не має попередніх контрактів")
        if not self.run.has_baseline:
            return not_run("немає початкового стану модуля")
        found, notes = self.compare_php()
        xml_found, xml_notes = self.compare_xml()
        found = [f for f in found + xml_found if f["approval"] not in self.run.approvals]
        detail = f"{len(found)} порушень контрактів; інші зміни: " + ("; ".join(notes + xml_notes) or "немає")
        return outcome("FAIL" if found else "PASS", "порівняння сигнатур і XML-ідентифікаторів", detail, found)

    def compare_php(self):
        changed = [p for p in self.run.changes() if extension(p) == "php" and "/Test/" not in str(p)]
        before = inspect_php([self.run.baseline_of(p) for p in changed if self.run.baseline_of(p).exists()])
        after = inspect_php([p for p in changed if p.exists()])
        old, new = ({m["id"]: (m, file) for file, info in group.items() for m in info["members"]
                     if m["visibility"] != "private"} for group in (before, after))
        found, notes = [], []
        for member_id, (member, file) in old.items():
            current = new.get(member_id, (None,))[0]
            if current and current["signature"] == member["signature"]:
                continue
            if member["kind"] != "class" and member["class"] not in new and not current:
                continue
            change = "змінено" if current else "видалено"
            text = f"{change} {member_id}: {member['signature'][:120]}"
            is_api = "/Api/" in file or "@api" in read_text(file)
            users = self.users_of(member["class"]) if member["kind"] == "class" and not current else []
            if is_api or users:
                where = f"; використовується у {', '.join(users[:5])}" if users else ""
                found.append(self.contract(file, text + where, f"bc:{member_id}"))
            else:
                notes.append(text)
        return found, notes

    def contract(self, file, text, approval):
        base = self.run.folder / "baseline"
        name = str(Path(file).relative_to(base)) if is_inside(Path(file), base) else self.name(file)
        return {**finding(name, "contract", f"{text} (погодження: {approval})"), "approval": approval}

    def users_of(self, class_name):
        folders = [str(self.run.project / d) for d in ("app/code", "app/design") if (self.run.project / d).is_dir()]
        if not folders:
            return []
        result = self.env.execute(["grep", "-rlF", "--include=*.php", "--include=*.xml", "--include=*.phtml",
                                   "--include=*.graphqls", class_name, *folders])
        paths = [Path(p) for p in result.stdout.splitlines()] if result else []
        pattern = re.compile(re.escape(class_name) + r"(?![\w\\])")
        return [self.name(p) for p in paths if not self.run.in_scope(p) and pattern.search(read_text(p))]

    def compare_xml(self):
        found, notes = [], []
        for path in self.run.changes():
            rules = XML_IDENTITY.get(path.name)
            copy = self.run.baseline_of(path)
            if not rules or not copy.exists():
                continue
            missing = self.identities(copy, rules) - (self.identities(path, rules) if path.exists() else set())
            for identity in sorted(missing):
                text = f"видалено {path.name} {identity}"
                if path.name in CONTRACT_XML:
                    found.append(self.contract(path, text, f"bc:{path.name}:{identity}"))
                else:
                    notes.append(text)
        return found, notes

    @staticmethod
    def identities(path, rules):
        result = set()

        def visit(node, parents):
            keys = rules.get(node.tag)
            parts = parents + ["/".join(node.get(k, "") for k in keys)] if keys else parents
            if keys:
                result.add(f"{node.tag} {'/'.join(parts)}")
            for child in node:
                visit(child, parts)
        try:
            visit(ElementTree.parse(path).getroot(), [])
        except ElementTree.ParseError:
            pass
        return result

    def scope(self):
        before = read_json(self.run.folder / "outside.json")
        if before is None:
            return not_run("немає початкового стану проєкту")
        found = [finding(self.run.relative_or_full(p), "scope", "змінено поза межами рефакторингу")
                 for p in self.run.outside_changes(before)]
        return by_findings("порівняння з початковим станом", found)

    def name(self, path):
        path = Path(self.env.host(str(path)))
        return self.run.relative(path) if is_inside(path, self.run.project) else str(path)

    @staticmethod
    def parse_json(result):
        start = result.stdout.find("{") if result else -1
        try:
            return json.loads(result.stdout[start:]) if start >= 0 else None
        except ValueError:
            return None

    @staticmethod
    def tail(result):
        if not result:
            return "команду не знайдено або перевищено час"
        return " ".join((result.stdout + result.stderr).split())[-300:]


def required_checks(run):
    """Checks marked `required` in the plan, plus those that are always required."""
    plan = run.reports / "05-refactoring-plan.md"
    declared = {}
    if plan.exists():
        rows = re.findall(r"^\|\s*`?(\w+)`?\s*\|\s*`?(required|optional)`?\s*\|", read_text(plan), re.M)
        declared = {name: value == "required" for name, value in rows}
    return {name for name, rule in checks_of(run).items()
            if rule.get("always_required") or declared.get(name, rule.get("required_by_default", False))}


def split_regressions(run, result, baseline, only_new=False):
    """Marks findings that existed before the refactoring."""
    earlier = Counter()
    if baseline:
        earlier.update((f["file"], f["rule"], f["message"]) for f in baseline["findings"])
    changed = {run.relative(p) for p in run.changes()} if run.has_baseline else set()
    for item in result["findings"]:
        key = (item["file"], item["rule"], item["message"])
        if only_new:
            item["existing"] = False
        elif baseline and baseline["status"] in ("PASS", "FAIL"):
            item["existing"] = earlier[key] > 0
            earlier[key] -= item["existing"]
        else:
            item["existing"] = run.has_baseline and bool(item["file"]) and item["file"] not in changed
    result["regressions"] = sum(not f["existing"] for f in result["findings"])


def run_gate(run, stage, only):
    gate, required = Gate(run), required_checks(run)
    earlier = (read_json(run.folder / "gate-baseline.json") or {}).get("checks", {}) if stage == "current" else {}
    checks = {}
    for name, rule in checks_of(run).items():
        if only and name not in only:
            continue
        if stage == "baseline" and name in COMPARED_WITH_START:
            continue
        if rule.get("manual"):
            result = not_run("виконує refactoring-validator і записує через quality_gate.py record")
        elif rule.get("needs_approval") and f"gate:{name}" not in run.approvals:
            result = not_run(f"змінює середовище; потрібне погодження gate:{name}")
        else:
            result = getattr(gate, name)()
        split_regressions(run, result, earlier.get(name), name in COMPARED_WITH_START)
        result["required"] = name in required
        checks[name] = result
    report = {"stage": stage, "environment": gate.env.describe(), "code_hash": run.code_hash(), "checks": checks,
              "expected": list(checks_of(run))}
    path = run.folder / f"gate-{stage}.json"
    previous = read_json(path)
    if only and previous and previous["code_hash"] == report["code_hash"]:
        report["checks"] = {**previous["checks"], **checks}
    if run.folder.exists():
        write_json(path, report)
    return report


def is_blocking(check):
    if not check["required"] or check["status"] in ("PASS", "NOT_APPLICABLE"):
        return False
    return check["status"] == "NOT_RUN" or check["regressions"] > 0


def blocking(report):
    names = [name for name, check in report["checks"].items() if is_blocking(check)]
    return names + [name for name in report["expected"] if CHECKS[name].get("always_required") and name not in report["checks"]]


def as_text(report):
    rows = [f"stage: {report['stage']}, environment: {report['environment']}"]
    for name, check in report["checks"].items():
        mark = "BLOCKING " if report["stage"] == "current" and is_blocking(check) else ""
        need = "required" if check["required"] else "optional"
        rows.append(f"{mark}{name}: {check['status']} ({need}, new: {check['regressions']}, "
                    f"existing: {len(check['findings']) - check['regressions']}) {check['method']} — {check['detail']}")
        new = [f for f in check["findings"] if not f["existing"]]
        rows += [f"    {f['file']}:{f['line']} [{f['rule']}] {f['message']}" for f in new[:30]]
        if len(new) > 30:
            rows.append(f"    … ще {len(new) - 30}, повний перелік у --format json")
    return "\n".join(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("run")
    start.add_argument("--stage", choices=["baseline", "current"], default="current")
    start.add_argument("--only", nargs="+", choices=list(CHECKS))
    record = commands.add_parser("record", help="result of a manual check")
    record.add_argument("--check", choices=[n for n, r in CHECKS.items() if r.get("manual")], required=True)
    record.add_argument("--status", choices=GATE["statuses"], required=True)
    record.add_argument("--evidence", required=True)
    show = commands.add_parser("show")
    show.add_argument("--stage", choices=["baseline", "current"], default="current")
    for command in (start, record, show):
        command.add_argument("--module", required=True)
        command.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args()
    run = Run.for_module(args.module, required=args.command != "run")
    if run.is_pending:
        raise FrameworkError("цільовий модуль ще не визначено")
    if run.source and getattr(args, "stage", "") == "baseline":
        raise FrameworkError("новий модуль не має початкового стану")
    if args.command == "run":
        report = run_gate(run, args.stage, args.only)
    else:
        report = read_json(run.folder / f"gate-{getattr(args, 'stage', 'current')}.json")
        if not report:
            raise FrameworkError("Quality Gate ще не запускався")
    if args.command == "record":
        if report["code_hash"] != run.code_hash():
            raise FrameworkError("код змінився після Quality Gate, запустіть його знову")
        result = outcome(args.status, "refactoring-validator", args.evidence)
        report["checks"][args.check] = {**result, "regressions": int(args.status == "FAIL"), "required": True}
        write_json(run.folder / "gate-current.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=1) if args.format == "json" else as_text(report))
    if report["stage"] != "current":
        return 0
    failed = blocking(report)
    return 1 if set(failed) & set(getattr(args, "only", None) or failed) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (FrameworkError, OSError) as error:
        print(f"quality_gate: {error}", file=sys.stderr)
        sys.exit(2)
