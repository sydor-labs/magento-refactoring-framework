"""Safe update of the refactoring framework: prepare a copy, verify it, apply it with the hooks last, roll back.

Uses only the standard library, so that a broken framework cannot break its own repair.
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

HOOKS = "hooks/magento-refactoring"
COMPONENTS = [
    "policies/magento-refactoring",
    "skills/magento-refactoring-orchestrator",
    "skills/magento-cross-project-extraction",
    "skills/magento-xml-style",
    "agents/magento-module-analyzer.md",
    "agents/refactoring-planner.md",
    "agents/refactoring-implementer.md",
    "agents/comments-validator.md",
    "agents/refactoring-validator.md",
    HOOKS,
]
ENTRY_POINT = f"{HOOKS}/hook.py"
UPDATER = f"{HOOKS}/framework_update.py"
STATE = Path(os.environ.get("MAGENTO_REFACTORING_STATE")
             or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "magento-refactoring")
LIVE = Path(__file__).resolve().parents[2]
WORKERS = 4


class UpdateError(Exception):
    pass


def files_of(tree):
    """Relative paths of all framework files, dependencies first and the active hook last."""
    found = []
    for component in COMPONENTS:
        path = Path(tree) / component
        inside = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        found += [str(p.relative_to(tree)) for p in inside if "__pycache__" not in p.parts]
    return sorted(found, key=lambda name: (name == ENTRY_POINT, name.startswith(HOOKS)))


def copy_tree(source, destination):
    for name in files_of(source):
        target = Path(destination) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(source) / name, target)


def run(command, **options):
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **options.pop("env", {})}
    return subprocess.run(command, capture_output=True, text=True, env=environment, **options)


def tail(result):
    return (result.stdout + result.stderr).strip()[-1500:]


def check_syntax(tree):
    problems = []
    for name in files_of(tree):
        path = Path(tree) / name
        text = path.read_text(encoding="utf-8")
        try:
            if path.suffix == ".py":
                compile(text, name, "exec")
            elif path.suffix == ".json":
                json.loads(text)
        except (SyntaxError, ValueError) as error:
            problems.append(f"{name}: {error}")
        checker = {".php": ["php", "-l"], ".sh": ["sh", "-n"]}.get(path.suffix)
        if checker:
            result = run([*checker, str(path)])
            problems += [f"{name}: {tail(result)}"] if result.returncode else []
        if path.suffix == ".md" and name.startswith(("agents/", "skills/")) and (
                name.startswith("agents/") or path.name == "SKILL.md"):
            problems += check_definition(tree, name, text)
    return problems


def check_definition(tree, name, text):
    """An agent or a skill has its frontmatter and refers only to files that exist in this tree."""
    header = re.match(r"---\n(.*?)\n---\n", text, re.S)
    expected = Path(name).stem if name.startswith("agents/") else Path(name).parent.name
    if not header or not re.search(rf"^name: {re.escape(expected)}$", header.group(1), re.M):
        return [f"{name}: немає frontmatter з name: {expected}"]
    problems = []
    if "hook.py" in header.group(1) and "onFailure: block" not in header.group(1):
        problems.append(f"{name}: захисний хук має зупиняти дію при збої (onFailure: block)")
    components = tuple(c for c in COMPONENTS)
    for path in set(re.findall(r"\.claude/([\w./-]+\.(?:py|md|json|sh|php))", text)):
        if path.startswith(components) and not (Path(tree) / path).is_file():
            problems.append(f"{name}: посилання на відсутній файл {path}")
    return problems


def check_imports(tree):
    folder, problems = Path(tree) / HOOKS, []
    for path in sorted(folder.glob("*.py")):
        result = run([sys.executable, "-c", f"import {path.stem}"], cwd=folder)
        if result.returncode:
            problems.append(f"import {path.stem}: {tail(result)}")
    return problems


def check_hook(tree):
    """The active hook answers every role, denies a forbidden action and fails closed on bad input."""
    script, problems = Path(tree) / ENTRY_POINT, []
    with tempfile.TemporaryDirectory(prefix="mrf-hook-") as state:
        def call(event, role, payload):
            return run([sys.executable, str(script), event, "--role", role], input=payload,
                       env={"MAGENTO_REFACTORING_STATE": state})
        harmless = json.dumps({"session_id": "check", "tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": state})
        roles = ("analyzer", "planner", "implementer", "comments-validator", "validator", "orchestrator")
        cases = [(event, role) for role in roles for event in ("guard", "post-edit", "final")]
        with ThreadPoolExecutor(WORKERS) as pool:
            for (event, role), result in zip(cases, pool.map(lambda case: call(*case, harmless), cases)):
                if result.returncode or result.stdout:
                    problems.append(f"hook {event} {role}: {tail(result) or result.returncode}")
        payload = {"session_id": "check", "tool_name": "Bash", "tool_input": {"command": "git push"}, "cwd": state}
        if '"deny"' not in call("guard", "implementer", json.dumps(payload)).stdout:
            problems.append("hook guard не заборонив git push")
        if call("guard", "implementer", "not json").returncode != 2:
            problems.append("hook guard не завершується помилкою на некоректних даних")
    return problems


def check_tests(tree):
    """Runs the test classes in parallel; each process has its own state folder."""
    folder = Path(tree) / HOOKS / "tests"
    names = [f"{path.stem}.{name}" for path in sorted(folder.glob("test_*.py"))
             for name in re.findall(r"^class (\w*Tests)\(", path.read_text(encoding="utf-8"), re.M)]
    if not names:
        return ["тестів не знайдено"]
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda name: run([sys.executable, "-m", "unittest", name], cwd=folder), names))
    return [f"{name}:\n{tail(result)}" for name, result in zip(names, results)
            if result.returncode or not re.search(r"^Ran [1-9]", result.stderr, re.M)]


def verify(tree, with_tests=True):
    """Stops at the first stage that fails, because the later ones depend on it."""
    if not (Path(tree) / ENTRY_POINT).is_file():
        return [f"немає {ENTRY_POINT}"]
    checks = [check_syntax, check_imports, check_hook, *([check_tests] if with_tests else [])]
    for check in checks:
        problems = check(tree)
        if problems:
            return problems
    return []


def install(source, live):
    """Copies the files one by one with an atomic replacement, then removes the obsolete ones."""
    names = files_of(source)
    for name in names:
        target = Path(live) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and target.read_bytes() == (Path(source) / name).read_bytes():
            continue
        temporary = target.with_name(f".{target.name}.update")
        shutil.copy2(Path(source) / name, temporary)
        os.replace(temporary, target)
    for name in set(files_of(live)) - set(names):
        if name != UPDATER:
            (Path(live) / name).unlink()


def versions(folder):
    found = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(folder).glob("*/version.json"))]
    return sorted(found, key=lambda v: v["id"])


def same(first, second):
    names = files_of(first)
    return names == files_of(second) and all((Path(first) / n).read_bytes() == (Path(second) / n).read_bytes() for n in names)


def save(tree, folder, note, is_verified=False):
    """Keeps a copy of a tree and whether it worked; an identical working version is reused, not tested again."""
    known = next((v for v in versions(folder) if v["working"] and same(Path(folder) / v["id"] / "tree", tree)), None)
    if known:
        return known, []
    identifier = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    destination = Path(folder) / identifier
    copy_tree(tree, destination / "tree")
    problems = [] if is_verified else verify(destination / "tree")
    data = {"id": identifier, "working": not problems, "note": note}
    (destination / "version.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data, problems


def restore(folder, live, identifier=None):
    candidates = [v for v in versions(folder) if (v["id"] == identifier if identifier else v["working"]
                  and not same(Path(folder) / v["id"] / "tree", live))]
    if not candidates:
        raise UpdateError("немає збереженої працездатної версії, відмінної від поточної" if not identifier else f"немає версії {identifier}")
    chosen = candidates[-1]
    if not chosen["working"]:
        raise UpdateError(f"версія {identifier} не пройшла перевірок під час збереження")
    install(Path(folder) / chosen["id"] / "tree", live)
    problems = verify(live, with_tests=False)
    if problems:
        raise UpdateError(f"версію {chosen['id']} відновлено, але перевірка не пройдена: " + "; ".join(problems))
    return chosen


def active_runs():
    found = [json.loads(p.read_text(encoding="utf-8")) for p in (STATE / "runs").glob("*/*/run.json")]
    return [r["module"] for r in found if r.get("status") == "active"]


def apply(staged, live, folder):
    staged, live = Path(staged).resolve(), Path(live)
    if staged == live:
        raise UpdateError("підготовлена копія не може бути робочою текою")
    busy = active_runs()
    if busy:
        raise UpdateError(f"є активні запуски рефакторингу: {', '.join(busy)}; завершіть або зупиніть їх")
    problems = verify(staged)
    if problems:
        raise UpdateError("копія не пройшла перевірок, робочі файли не змінено:\n" + "\n".join(problems))
    current, broken = save(live, folder, "before update")
    if broken and not any(v["working"] for v in versions(folder)):
        raise UpdateError("робоча версія несправна, а збереженої працездатної немає; спершу збережіть її командою save")
    try:
        install(staged, live)
        problems = verify(live, with_tests=False)
        if not problems and not same(staged, live):
            problems = ["робочі файли відрізняються від підготовлених"]
    except OSError as error:
        problems = [str(error)]
    if problems:
        restored = restore(folder, live)
        raise UpdateError(f"оновлення скасовано, відновлено версію {restored['id']}:\n" + "\n".join(problems))
    installed, _ = save(live, folder, "after update", is_verified=True)
    return current, installed


@contextmanager
def locked(folder):
    Path(folder).mkdir(parents=True, exist_ok=True)
    with open(Path(folder) / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpdateError("інше оновлення ще триває") from None
        yield


def report(problems):
    print("\n".join(problems) or "OK")
    return 1 if problems else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", type=Path, default=LIVE, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare", help="copy the live framework for editing").add_argument("staged", type=Path)
    commands.add_parser("verify", help="check a copy").add_argument("staged", type=Path)
    commands.add_parser("apply", help="verify a copy and make it live").add_argument("staged", type=Path)
    commands.add_parser("save", help="keep a working version for a rollback").add_argument(
        "tree", type=Path, nargs="?", help="the live framework by default")
    commands.add_parser("rollback", help="restore the last working version").add_argument("--to")
    commands.add_parser("versions")
    args = parser.parse_args()
    folder = STATE / "versions"
    if args.command == "verify":
        return report(verify(args.staged.resolve()))
    if args.command == "versions":
        return report([f"{v['id']} {'working' if v['working'] else 'BROKEN'} {v['note']}" for v in versions(folder)]) * 0
    if args.command == "prepare":
        if args.staged.exists() and any(args.staged.iterdir()):
            raise UpdateError(f"{args.staged} не порожня")
        copy_tree(args.live, args.staged)
        print(args.staged)
        return 0
    with locked(folder):
        if args.command == "save":
            data, problems = save(args.tree or args.live, folder, "saved")
            print(data["id"])
            return report(problems)
        if args.command == "rollback":
            print(f"відновлено версію {restore(folder, args.live, args.to)['id']}")
            return 0
        before, after = apply(args.staged, args.live, folder)
        print(f"оновлено; попередня версія {before['id']}{'' if before['working'] else ' (несправна)'}, нова {after['id']}")
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (UpdateError, OSError) as error:
        print(f"framework_update: {error}", file=sys.stderr)
        sys.exit(2)
