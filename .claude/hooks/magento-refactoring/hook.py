"""Claude Code hooks of the refactoring framework: role guard, post-edit and final comment checks."""

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

import comment_check
import extraction
from common import RULES, Run, is_inside

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def strip_quoted(command):
    """Leaves only the shell syntax: drops heredoc bodies and quoted strings, except redirect targets."""
    command = re.sub(r"<<-?\s*(['\"]?)(\w+)\1(.*?)\n.*?^\s*\2\s*$", r"\3", command, flags=re.S | re.M)
    command = re.sub(r"(>\s*)\"([^\"\n]*)\"", r"\1\2", command)
    return re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", " QUOTED ", command)


def may_write_code(run):
    return not run.source or not (run.is_pending or run.data["mode"] == "plan")


def bash_problem(command, role, run=None):
    rules = RULES["bash_deny"]
    is_reader = role != "implementer"
    sources = [Path(run.source["root"]), Path(run.source["reports"])] if run and run.source else []
    if role == "orchestrator" and run:
        is_reader = mentions(command, run, [run.root, *run.report_folders, *sources])
    elif role == "implementer" and sources:
        is_reader = not may_write_code(run) or mentions(command, run, sources)
    shell = strip_quoted(command)
    for pattern, reason in rules["all_roles"].items():
        if re.search(pattern, shell):
            return reason
    if not is_reader:
        return None
    for pattern, reason in rules["readonly_roles"].items():
        if re.search(pattern, shell):
            return reason
    for target in re.findall(r"(?<![-=<>])>{1,2}\s*([^\]\s&|;)>][^\s&|;)>]*)", shell):
        if not target.startswith(("/dev/", "/tmp/", "$")):
            return f"роль має доступ лише на читання (запис у {target})"
    return None


def mentions(command, run, places):
    return any(place in command for path in places for place in (str(path), run.relative(path)))


def edit_problem(path, role, run):
    is_source = bool(run.source) and is_inside(path, Path(run.source["root"]))
    if role == "orchestrator":
        if is_source or run.is_own(path):
            return "оркестратор не змінює код модуля та звіти, це робить відповідний агент"
        return None
    rules = RULES["roles"][role]
    if run.is_pending and role != "analyzer":
        return "цільовий модуль ще не визначено, записувати нічого"
    if path.name in rules["writes"] and path == run.report_path(path.name):
        return None
    if role == "analyzer":
        in_project = is_inside(path, run.project)
        return "аналізатор пише лише звіти 01–04" if in_project else None
    if is_source:
        return "модуль-донор доступний лише для читання"
    if rules["code"]:
        if not may_write_code(run):
            return "режим plan не створює код"
        if run.in_scope(path) and not is_inside(path, run.reports):
            return None
        return f"{path} поза межами рефакторингу: {', '.join(map(str, run.scope))}"
    allowed = ", ".join(rules["writes"]) or "нічого"
    return f"роль {role} може записувати лише: {allowed} у {run.reports}"


def guard(payload, role):
    if role == "orchestrator" and payload.get("agent_id"):
        return None
    run = Run.for_session(payload.get("session_id"))
    tool, data = payload.get("tool_name"), payload.get("tool_input") or {}
    if tool == "Bash":
        problem = bash_problem(data.get("command", ""), role, run) if run or role != "orchestrator" else None
    elif tool in EDIT_TOOLS:
        path = Path(data.get("file_path") or data.get("notebook_path") or "")
        path = (Path(payload.get("cwd", ".")) / path).resolve()
        if run:
            problem = edit_problem(path, role, run)
        elif role == "orchestrator" or is_inside(path, Path(tempfile.gettempdir()).resolve()):
            problem = None
        elif role == "analyzer":
            problem = None if path.name in RULES["roles"][role]["writes"] else "аналізатор пише лише звіти 01–04"
        else:
            problem = "немає активного запуску; почніть зі скіла magento-refactoring-orchestrator"
    else:
        problem = None
    if not problem:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": f"[{role}] {problem}"}}


def errors_of(run, paths=None):
    errors = [f for f in comment_check.check(run, paths) if f["severity"] == "error"]
    if run.source:
        found = extraction.independence(run, paths)[0] + ([] if paths else extraction.readme(run))
        errors += [{**f, "severity": "error", "snippet": ""} for f in found]
    return errors


def post_edit(payload, role):
    run = Run.for_session(payload.get("session_id"))
    path = Path((payload.get("tool_input") or {}).get("file_path") or "").resolve()
    if not run or not run.in_scope(path) or not path.is_file():
        return None
    errors = errors_of(run, [path])
    if not errors:
        return None
    broken = "політику коментарів" + (" або незалежність модуля" if run.source else "")
    return {"decision": "block", "reason": f"Порушено {broken}, виправте:\n" + comment_check.as_text(errors)}


def final(payload, role):
    """Blocks the end of the implementation once; the orchestrator repeats the check explicitly."""
    run = Run.for_session(payload.get("session_id"))
    if not run or payload.get("stop_hook_active"):
        return None
    errors = errors_of(run)
    if not errors:
        return None
    return {"decision": "block", "reason": "Фінальна перевірка змін не пройдена. Виправте або поясніть "
                                           "у відповіді, чому це неможливо:\n" + comment_check.as_text(errors[:40])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", choices=["guard", "post-edit", "final"])
    parser.add_argument("--role", choices=[*RULES["roles"], "orchestrator"], default="implementer")
    args = parser.parse_args()
    payload = json.load(sys.stdin)
    result = {"guard": guard, "post-edit": post_edit, "final": final}[args.event](payload, args.role)
    if result:
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001
        print(f"magento-refactoring hook failed: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(2)
