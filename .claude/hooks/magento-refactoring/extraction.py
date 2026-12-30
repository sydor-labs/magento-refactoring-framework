"""Rules of a cross-project extraction: a new independent module created from a read-only source module."""

import argparse
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from collections import Counter
from pathlib import Path

from comment_scan import extension, file_format
from common import (LARGE_FILE, RULES, FrameworkError, Run, finding, is_inside, iter_files, module_name, read_json,
                    read_text, sections)
from provenance import code_lines

SETTINGS = RULES["extraction"]
PLAN = "05-refactoring-plan.md"
SCOPE_SECTION = "## Мета та межі рефакторингу"
FEATURE_ROW = re.compile(r"^\|\s*`?(F-\d{2,})`?\s*\|.*$", re.M)
MODULE_TOKEN = re.compile(r"(?=(?<![A-Za-z0-9])([A-Z][A-Za-z0-9]*)(_|\\{1,2}|/)([A-Z][A-Za-z0-9]*))")
MODULE_NODE = re.compile(r"<module\b[^>]*\bname\s*=\s*[\"'](\w+)")
QUOTED = re.compile(r"[\"']([a-z][a-z0-9]*(?:_[a-z0-9]+)+)[\"']")


def check_options(args):
    if args.mode not in SETTINGS["modes"]:
        raise FrameworkError(f"--remove-coupling працює лише в режимах {', '.join(SETTINGS['modes'])}")
    if args.allow or args.base:
        raise FrameworkError("--allow та --base несумісні з --remove-coupling: змінюється лише новий модуль")


def target_of(run, name):
    vendor = SETTINGS["vendor"]
    short = name[len(vendor) + 1:] if name.startswith(vendor + "_") else name
    if not re.match(SETTINGS["module_name_pattern"], short):
        raise FrameworkError(f"назва має бути {vendor}_<ModuleName> або <ModuleName> у PascalCase, отримано «{name}»")
    root = (run.project / "app/code" / vendor / short).resolve()
    if not is_inside(root, run.project):
        raise FrameworkError(f"{root} поза межами проєкту")
    source = Path(run.source["root"])
    if f"{vendor}_{short}" == run.source["module"] or is_inside(root, source) or is_inside(source, root):
        raise FrameworkError("цільовий модуль збігається з модулем-донором")
    return f"{vendor}_{short}", root


def describe_existing(run, name, root, reports):
    plan = reports / PLAN
    is_ours = plan.exists() and f".dev/{run.source['module']}/" in read_text(plan)
    tracked = subprocess.run(["git", "-C", str(root), "ls-files", "--", "."], capture_output=True, text=True).stdout
    return (f"{root} вже існує: файлів {len(iter_files(root))}, у Git {len(tracked.splitlines())}; "
            f"план цього перенесення для {name}: {'є' if is_ours else 'немає'}. Нічого не змінено. "
            "Користувач має вирішити: --continue, якщо це незавершений результат цього ж перенесення, або інша назва")


def features(scope):
    """Rows of the classification table: identifier, category and all cells."""
    found = []
    for row in FEATURE_ROW.finditer(scope):
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", row.group(0).strip()[1:].removesuffix("|"))]
        category = cells[3].strip("`* ") if len(cells) > 3 else ""
        found.append({"id": row.group(1), "category": category, "cells": cells})
    return found


def traces(text):
    """Strings that must not occur in the new module, by excluded feature or for the project."""
    pattern = rf"^\*\*{SETTINGS['traces_label']} (F-\d{{2,}}|{SETTINGS['project_traces']}):\*\*(.*)$"
    return {owner: re.findall(r"`([^`]+)`", line) for owner, line in re.findall(pattern, text, re.M)}


def check_plan(run, body, steps):
    scope, problems = body.get(SCOPE_SECTION, ""), []
    if not re.search(rf"^\*\*{SETTINGS['purpose_label']}:\*\* *\S", scope, re.M):
        problems.append(f"у «Мета та межі рефакторингу» немає рядка **{SETTINGS['purpose_label']}:**")
    if f".dev/{run.source['module']}/" not in scope:
        problems.append(f"немає посилання на звіти донора .dev/{run.source['module']}/")
    found = features(scope)
    for item in found:
        if item["category"] not in SETTINGS["categories"]:
            problems.append(f"{item['id']}: категорія має бути {', '.join(SETTINGS['categories'])}")
        if len(item["cells"]) != len(SETTINGS["feature_columns"]) or not all(item["cells"]):
            problems.append(f"{item['id']}: потрібні непорожні колонки {', '.join(SETTINGS['feature_columns'])}")
    repeated = [i for i, count in Counter(f["id"] for f in found).items() if count > 1]
    if repeated:
        problems.append(f"ідентифікатори повторюються: {', '.join(repeated)}")
    kept = [f["id"] for f in found if f["category"] in ("KEEP", "GENERALIZE")]
    excluded = [f["id"] for f in found if f["category"] == "EXCLUDE"]
    if not kept:
        problems.append("таблиця класифікації не містить функціональності KEEP або GENERALIZE")
    planned = set(re.findall(r"F-\d{2,}", "\n".join(steps)))
    problems += [f"{i}: жоден крок плану не реалізує цю функціональність" for i in kept if i not in planned]
    problems += [f"{i}: функціональність EXCLUDE згадано у кроці плану" for i in excluded if i in planned]
    declared = traces(scope)
    problems += [f"немає рядка **{SETTINGS['traces_label']} {owner}:** (перелік у `…` або «немає»)"
                 for owner in [*excluded, SETTINGS["project_traces"]] if owner not in declared]
    problems += [f"ознака `{t}` закоротка" for group in declared.values() for t in group
                 if len(t) < SETTINGS["minimum_trace_length"]]
    return problems


def plan_scope(run):
    plan = run.report_path(PLAN)
    return sections(read_text(plan))[1].get(SCOPE_SECTION, "") if plan.exists() else ""


def criteria(body):
    """Statuses of the independence criteria by identifier."""
    found = {}
    for identifier, row in re.findall(r"^\|\s*`?(I-\d{2})`?\s*\|(.*)$", "\n".join(body.values()), re.M):
        status = next((c for c in (cell.strip("` *") for cell in row.split("|")) if c in RULES["gate"]["statuses"]), None)
        if status:
            found[identifier] = status
    return found


def check_validation(run, body):
    results = body.get("## Виконання плану рефакторингу", "")
    absent = [f["id"] for f in features(plan_scope(run)) if f["id"] not in results]
    problems = [f"немає результату для функціональності {', '.join(absent)}"] if absent else []
    absent = [i for i in SETTINGS["criteria"] if i not in criteria(body)]
    return problems + ([f"немає рядків критеріїв незалежності зі статусом: {', '.join(absent)}"] if absent else [])


def unmet_criteria(body):
    return [f"критерій {i} не підтверджено: {status}" for i, status in criteria(body).items()
            if status not in ("PASS", "NOT_APPLICABLE")]


class Project:
    """What the source project adds to Magento: custom modules, their packages and tables, and themes."""

    def __init__(self, run):
        self.source = run.source["module"]
        self.modules, self.packages, self.tables = set(), set(), set()
        folders = [f.parent.parent for f in run.project.glob("app/code/*/*/etc/module.xml")]
        for folder in dict.fromkeys([*folders, Path(run.source["root"])]):
            match = MODULE_NODE.search(read_text(folder / "etc/module.xml"))
            if not match or match.group(1).startswith("Magento_") or is_inside(folder.resolve(), run.root):
                continue
            self.modules.add(match.group(1))
            self.packages.add(composer_of(folder).get("name", ""))
            self.tables |= tables_of(folder)
        if self.tables:
            for schema in run.project.glob("vendor/magento/*/etc/db_schema.xml"):
                self.tables -= tables_of(schema.parent.parent)
        self.themes = {"/".join(p.parts[-2:]) for p in run.project.glob("app/design/*/*/*")
                       if p.is_dir() and p.parent.name != "Magento"}


def composer_of(folder):
    try:
        data = read_json(folder / "composer.json", {})
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def tables_of(folder):
    schema = folder / "etc/db_schema.xml"
    return set(re.findall(r"<table\b[^>]*\bname=[\"'](\w+)[\"']", read_text(schema))) if schema.exists() else set()


def required_packages(run):
    return sorted(p for p in composer_of(run.root).get("require", {}) if re.match(r"^[a-z0-9_.-]+/[a-z0-9_.-]+$", p))


def text_files(paths):
    for path in paths:
        if path.is_file() and path.stat().st_size <= LARGE_FILE and b"\0" not in path.read_bytes()[:8000]:
            yield path, read_text(path)


def independence(run, paths=None):
    """Findings and notes about ties to the source project; without `paths` also about the module as a whole."""
    project, approved = Project(run), run.approvals
    markers = [(owner, t.lower()) for owner, group in traces(plan_scope(run)).items() for t in group]
    names = "|".join(map(re.escape, sorted(project.themes)))
    theme_pattern = re.compile(rf"(?<![A-Za-z0-9_])({names})(?![\w-])") if names else None
    found, used = [], {}
    for path, text in text_files(paths or run.current_files()):
        name = run.relative(path)
        is_code = "/Test/" not in name and path.suffix != ".md" and path.name != "composer.json"
        for number, line in enumerate([str(path.relative_to(run.root)), *text.split("\n")]):
            for vendor, separator, module in MODULE_TOKEN.findall(line):
                token = f"{vendor}_{module}"
                if token == project.source:
                    found.append(finding(name, "source-module", f"посилання на модуль-донор {token}", number))
                elif token in project.modules and f"dependency:{token}" not in approved:
                    found.append(finding(name, "project-module", f"залежність від модуля вихідного проєкту {token} "
                                                                 f"(погодження: dependency:{token})", number))
                elif is_code and separator != "/":
                    used.setdefault(token, name)
            for table in QUOTED.findall(line):
                if table in project.tables and f"dependency:{table}" not in approved:
                    found.append(finding(name, "project-table", f"таблиця вихідного проєкту {table} "
                                                                f"(погодження: dependency:{table})", number))
            for theme in theme_pattern.findall(line) if theme_pattern else []:
                found.append(finding(name, "project-theme", f"тема вихідного проєкту {theme}", number))
            for owner, trace in markers:
                if trace in line.lower():
                    found.append(finding(name, "excluded", f"ознака `{trace}` ({owner}), якої не має бути в модулі", number))
            if re.search(SETTINGS["secret_pattern"], line, re.I):
                found.append(finding(name, "secret", "схоже на секрет або облікові дані", number))
    if paths:
        return found, []
    copied = copies(run)
    notes = [f"схожих на донор файлів: {len(copied)}"] if copied else []
    shared = sorted(config_paths(run.root) & config_paths(Path(run.source["root"])))
    if shared:
        notes.append(f"спільні з донором шляхи конфігурації: {', '.join(shared[:10])}")
    return found + structure(run, project, used), notes


def structure(run, project, used):
    """The module is complete, has its own name and namespace, and declares what it uses."""
    found = [finding(run.relative(run.root / name), "structure", "обов'язковий файл відсутній")
             for name in ("registration.php", "etc/module.xml", "composer.json") if not (run.root / name).is_file()]
    if found:
        return found
    expected, namespace = run.data["module"], run.data["module"].replace("_", "\\")
    if module_name(run.root) != (expected, True):
        found.append(finding(run.relative(run.root), "structure",
                             f"module.xml і registration.php мають оголошувати {expected}"))
    for path in run.current_files():
        declared = re.search(r"^\s*namespace\s+([\w\\]+)", read_text(path), re.M) if extension(path) == "php" else None
        if declared and not (declared.group(1) + "\\").startswith(namespace + "\\"):
            found.append(finding(run.relative(path), "namespace", f"namespace має починатися з {namespace}"))
    return found + declarations(run, project, used, namespace)


def declarations(run, project, used, namespace):
    file, composer = run.relative(run.root / "composer.json"), composer_of(run.root)
    if not composer:
        return [finding(file, "composer", "файл не є коректним JSON-об'єктом")]
    found, vendor = [], SETTINGS["vendor"].lower()
    if not composer.get("name", "").startswith(vendor + "/") or composer.get("type") != "magento2-module":
        found.append(finding(file, "composer", f"потрібні name {vendor}/… і type magento2-module"))
    autoload = composer.get("autoload", {})
    if namespace + "\\" not in autoload.get("psr-4", {}) or "registration.php" not in autoload.get("files", []):
        found.append(finding(file, "composer", f"autoload має містити psr-4 {namespace}\\ і files registration.php"))
    required = composer.get("require", {})
    found += [finding(file, "project-package", f"пакет вихідного проєкту {p}") for p in required if p in project.packages]
    installed = {"Magento_Framework": "magento/framework"}
    for pattern in ("vendor/*/*/etc/module.xml", "vendor/*/*/src/etc/module.xml"):
        for module in run.project.glob(pattern):
            match = MODULE_NODE.search(read_text(module))
            if match:
                installed[match.group(1)] = "/".join(module.relative_to(run.project / "vendor").parts[:2])
    return found + [finding(file, "undeclared-dependency", f"{token} використано у {place}, але "
                                                           f"{installed[token]} немає в require")
                    for token, place in sorted(used.items()) if token in installed and installed[token] not in required]


def config_paths(root):
    """Paths section/group/field that a module declares or gives a default."""
    paths = set()
    system, defaults = root / "etc/adminhtml/system.xml", root / "etc/config.xml"
    try:
        if system.exists():
            for section in ElementTree.parse(system).iter("section"):
                paths |= {f"{section.get('id')}/{group.get('id')}/{field.get('id')}"
                          for group in section.iter("group") for field in group.findall("field")}
        if defaults.exists():
            paths |= {f"{section.tag}/{group.tag}/{field.tag}" for default in ElementTree.parse(defaults).iter("default")
                      for section in default for group in section for field in group}
    except ElementTree.ParseError:
        pass
    return paths


def copies(run):
    """Files of the new module whose code largely repeats a file of the source module."""
    limits, source = RULES["provenance"], Path(run.source["root"])

    def code_of(root):
        files = [p for p in iter_files(root) if file_format(p) not in (None, "none") and p.name != "registration.php"]
        return {p: lines for p in files for lines in [code_lines(p)] if len(lines) >= limits["minimum_shared_lines"]}
    originals, found = code_of(source), []
    for path, lines in code_of(run.root).items():
        ratio, origin = max(((len(lines & other) / len(lines), p) for p, other in originals.items()), default=(0, None))
        if origin and ratio >= limits["minimum_shared_ratio"]:
            found.append({"file": run.relative(path), "source": run.relative(origin), "shared": round(ratio, 2)})
    return found


def readme(run):
    path = run.root / "README.md"
    name = run.relative(path)
    if not path.is_file():
        return [finding(name, "readme", "файл відсутній")]
    text = read_text(path)
    headings, body = sections(text)
    top = [h for h in headings if re.match(r"##? ", h)]
    expected = [f"## {s}" for s in SETTINGS["readme_sections"]]
    license_heading, problems = f"## {SETTINGS['readme_optional_section']}", []
    if license_heading in top and "license" not in composer_of(run.root) and not any(run.root.glob("LICENSE*")):
        problems.append("розділ License без ліцензії у composer.json або файлі LICENSE")
    if not top or not top[0].startswith("# ") or [h for h in top[1:] if h != license_heading] != expected:
        problems.append("потрібні заголовки: # назва модуля; " + "; ".join(expected))
    for heading, following in zip(headings, [*headings[1:], ""]):
        if heading in expected and not body.get(heading) and not following.startswith("###"):
            problems.append(f"порожній розділ «{heading[3:]}»")
    if re.search(RULES["comments"]["non_english_pattern"], text):
        problems.append("README пишеться англійською")
    if run.data["module"] not in text:
        problems.append(f"немає назви {run.data['module']}")
    if len(text.splitlines()) > SETTINGS["readme_max_lines"]:
        problems.append(f"README довший за {SETTINGS['readme_max_lines']} рядків")
    return [finding(name, "readme", p) for p in problems]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "copies"])
    parser.add_argument("--module", required=True)
    args = parser.parse_args()
    run = Run.for_module(args.module)
    if not run.source or run.is_pending:
        raise FrameworkError("потрібен запуск із --remove-coupling і визначеним цільовим модулем")
    if args.command == "copies":
        print(json.dumps(copies(run), ensure_ascii=False, indent=1))
        return 0
    found, notes = independence(run)
    found += readme(run)
    print("\n".join([*(f"{f['file']}:{f['line']}: [{f['rule']}] {f['message']}" for f in found), *notes,
                     f"problems: {len(found)}"]))
    return 1 if found else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (FrameworkError, OSError) as error:
        print(f"extraction: {error}", file=sys.stderr)
        sys.exit(2)
