"""Manages one refactoring run: baseline, stages, iterations, approvals, reports and verdict."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import extraction
from common import (RULES, STATE, FrameworkError, Run, fingerprint, framework_files, is_inside, iter_files,
                    module_name, module_root, project_root, read_json, read_text, sections, write_json)
from quality_gate import blocking, checks_of

REPORTS = RULES["reports"]
PLAN, VALIDATION = "05-refactoring-plan.md", "06-refactoring-validation.md"
MODES = ("plan", "refactor", "generalize", "validate")
WITHOUT_TARGET = ("status", "stage-begin", "stage-end", "target", "approve", "finish")


def start(args):
    if len(args.module) > 1:
        raise FrameworkError("підтримується лише один модуль за запуск; для кількох модулів потрібні окремі запуски")
    if args.remove_coupling:
        extraction.check_options(args)
    active = Run.extraction_to(args.module[0])
    if active:
        raise FrameworkError(f"{active.data['module']} створюється активним запуском із {active.source['module']}")
    root = module_root(args.module[0])
    name, is_registered = module_name(root)
    project = project_root(root)
    folder = Run.folder_for(project, name)
    existing = Run(folder) if (folder / "run.json").exists() else None
    if existing and existing.data["status"] == "active" and not args.discard:
        if not args.resume:
            raise FrameworkError(f"для {name} вже є незавершений запуск ({existing.data['mode']}, "
                                 f"{existing.data['created']}): --resume продовжує його, --discard забуває його стан")
        if bool(existing.source) != args.remove_coupling:
            raise FrameworkError("незавершений запуск має інше значення --remove-coupling: продовжте його так, "
                                 "як почали, або забудьте через --discard")
        existing.data["session"] = args.session
        return bind(existing)
    if args.resume:
        raise FrameworkError(f"немає незавершеного запуску для {name}")
    if folder.exists():
        shutil.rmtree(folder)
    data = Run.describe(root, project, name)
    scope = [Path(p).expanduser().resolve() for p in args.allow]
    if any(not is_inside(p, project) or p == project for p in scope):
        raise FrameworkError("--allow приймає лише шляхи всередині проєкту")
    data.update(mode=args.mode, session=args.session, status="active", extra_scope=[str(p) for p in scope],
                max_iterations=args.max_iterations, created=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if args.remove_coupling:
        data["source"] = {"module": name, "root": str(root), "reports": data["reports"]}
    write_json(folder / "run.json", data)
    run = Run(folder)
    if args.remove_coupling:
        copy_files(root, folder / "source")
    else:
        copy_baseline(run, args.base)
    write_json(folder / "outside.json", run.outside_fingerprints())
    if not is_registered:
        print("УВАГА: назва в registration.php відрізняється від module.xml")
    bind(run)


def copy_files(root, destination):
    destination.mkdir(parents=True)
    for path in iter_files(root):
        copy = destination / path.relative_to(root)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, copy)


def set_target(run, args):
    """Names the module that the extraction creates. Its baseline is empty: every file of it is new."""
    if not run.source:
        raise FrameworkError("цільовий модуль задається лише для запуску з --remove-coupling")
    if not run.is_pending:
        raise FrameworkError(f"цільовий модуль уже визначено: {run.data['module']}")
    name, root = extraction.target_of(run, args.name)
    if not args.purpose.strip():
        raise FrameworkError("--purpose не може бути порожнім")
    other = Run.folder_for(run.project, name) / "run.json"
    if (read_json(other) or {}).get("status") == "active":
        raise FrameworkError(f"для {name} є інший незавершений запуск")
    reports = run.project / ".dev" / name
    if root.exists() and any(root.iterdir()):
        if not args.continue_existing:
            raise FrameworkError(extraction.describe_existing(run, name, root, reports))
        copy_files(root, run.folder / "target-before")
    (run.folder / "baseline").mkdir()
    run.data.update(module=name, root=str(root), reports=str(reports), purpose=args.purpose.strip())
    bind(run)


def copy_baseline(run, reference):
    base = run.folder / "baseline"
    base.mkdir(parents=True)
    if not reference:
        for path in run.current_files():
            copy = run.baseline_of(path)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, copy)
        return
    for root in run.scope:
        folder = root if root.is_dir() else root.parent
        with tempfile.TemporaryFile() as archive, tempfile.TemporaryDirectory() as unpacked:
            command = ["git", "-C", str(folder), "archive", "--format=tar", reference]
            result = subprocess.run(command, stdout=archive, stderr=subprocess.PIPE, text=True)
            if result.returncode != 0:
                raise FrameworkError(f"git archive {reference}: {result.stderr.strip()}")
            archive.seek(0)
            with tarfile.open(fileobj=archive) as tar:
                tar.extractall(unpacked, filter="data")
            for path in iter_files(unpacked):
                target = folder / path.relative_to(unpacked)
                if is_inside(target, root):
                    copy = run.baseline_of(target)
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, copy)


def bind(run):
    run.save()
    if run.data["session"]:
        write_json(STATE / "sessions" / f"{run.data['session']}.json", {"run": str(run.folder)})
    run.reports.mkdir(parents=True, exist_ok=True)
    show_status(run)


def show_status(run):
    data = run.data
    status = subprocess.run(["git", "-C", str(run.root), "status", "--short", "--", "."],
                            capture_output=True, text=True).stdout.strip()
    print(json.dumps({**data, "state": str(run.folder), "changed_files": len(run.changes()),
                      "uncommitted_in_module": status.splitlines()}, ensure_ascii=False, indent=1))


def snapshot(run):
    return {"code": {str(p): fingerprint(p) for p in run.current_files()},
            "source": run.source_changes(),
            "reports": {str(p): fingerprint(p) for d in run.report_folders if d.exists() for p in iter_files(d)},
            "outside": run.outside_fingerprints(),
            "framework": {str(p): fingerprint(p) for p in framework_files()}}


def difference(before, after):
    return sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))


def stage_begin(run, args):
    write_json(run.folder / "stage.json", {"role": args.role, **snapshot(run)})
    print(f"stage {args.role} started")


def stage_end(run, args):
    """Proves that the role changed only what it owns and that its reports have the fixed structure."""
    before = read_json(run.folder / "stage.json")
    if not before or before["role"] != args.role:
        raise FrameworkError(f"етап {args.role} не розпочато")
    after, rules = snapshot(run), RULES["roles"][args.role]
    writes = [] if run.is_pending and args.role != "analyzer" else rules["writes"]
    own = {str(run.report_path(name)) for name in writes}
    problems = [] if rules["code"] else [f"роль змінила код: {p}" for p in difference(before["code"], after["code"])]
    problems += [f"роль змінила чужий звіт або створила зайвий файл: {p}"
                 for p in difference(before["reports"], after["reports"]) if p not in own]
    problems += [f"змінено поза межами модуля: {p}" for p in run.outside_changes(before["outside"])]
    problems += [f"змінено модуль-донор: {p}" for p in after["source"]]
    problems += [f"змінено файл системи рефакторингу: {p}" for p in difference(before["framework"], after["framework"])]
    for name in writes:
        problems += [f"{name}: {p}" for p in check_report(run, name)]
    finish_with(problems, f"stage {args.role} OK")
    (run.folder / "stage.json").unlink()


def finish_with(problems, success):
    if problems:
        print("\n".join(problems))
        sys.exit(1)
    print(success)


def template(run, name):
    rule = REPORTS[name]
    return [f"# {run.data['module']} — {rule['title']}", *(f"## {s}" for s in rule["sections"])]


def check_report(run, name):
    path = run.report_path(name)
    if not path.is_file():
        return ["файл відсутній"]
    if name not in REPORTS:
        return [] if path.stat().st_size else ["файл порожній"]
    headings, body = sections(read_text(path))
    if headings != template(run, name):
        return ["заголовки не відповідають шаблону: " + "; ".join(template(run, name))]
    problems = [f"порожній розділ «{h[3:]}»" for h in headings[1:] if not body.get(h)]
    return problems + (check_plan(run, body) if name == PLAN else check_validation(run, body))


def check_plan(run, body):
    rule, problems = REPORTS[PLAN], []
    steps = re.split(r"(?=^\*\*Ідентифікатор:\*\*)", body.get("## План реалізації", ""), flags=re.M)[1:]
    ids = [match.group(1) for s in steps for match in [re.match(rule["step_id_pattern"], s, re.M)] if match]
    if len(ids) != len(steps) or len(set(ids)) != len(ids):
        problems.append("кожен крок повинен мати унікальний ідентифікатор R-01, R-02, …")
    if not steps and "Не застосовується" not in body.get("## План реалізації", ""):
        problems.append("план не містить кроків")
    for step in steps:
        absent = [f for f in rule["step_fields"] if f"**{f}:**" not in step]
        if absent:
            problems.append(f"{step.splitlines()[0]}: немає полів {', '.join(absent)}")
    rows = re.findall(r"^\|\s*`?(\w+)`?\s*\|\s*`?(?:required|optional)`?\s*\|", body.get("## План тестування", ""), re.M)
    absent = [name for name in checks_of(run) if name not in rows]
    if run.source:
        problems += extraction.check_plan(run, body, steps)
    return problems + ([f"у «План тестування» немає рядків перевірок: {', '.join(absent)}"] if absent else [])


def plan_steps(run):
    plan = run.reports / PLAN
    pattern = re.compile(REPORTS[PLAN]["step_id_pattern"], re.M)
    return pattern.findall(read_text(plan)) if plan.exists() else []


def check_validation(run, body):
    verdicts = re.findall(REPORTS[VALIDATION]["verdict_pattern"], body.get("## Фінальний вердикт", ""), re.M)
    problems = [] if len(verdicts) == 1 else ["потрібен рівно один рядок **Вердикт:** APPROVED або BLOCKED"]
    results = body.get("## Виконання плану рефакторингу", "")
    absent = [step for step in plan_steps(run) if step not in results]
    if run.source:
        problems += extraction.check_validation(run, body)
    return problems + ([f"немає результату для кроків {', '.join(absent)}"] if absent else [])


def verdict(run):
    """The verdict of the validator, accepted as APPROVED only when the evidence agrees with it."""
    problems = check_report(run, VALIDATION)
    if problems:
        return "BLOCKED", problems
    _, body = sections(read_text(run.reports / VALIDATION))
    value = re.search(REPORTS[VALIDATION]["verdict_pattern"], body["## Фінальний вердикт"], re.M).group(1)
    if value == "BLOCKED":
        return value, ["валідатор повернув BLOCKED, див. розділ «Необхідні виправлення»"]
    if run.source:
        problems += [f"змінено модуль-донор: {p}" for p in run.source_changes()] + extraction.unmet_criteria(body)
    gate = read_json(run.folder / "gate-current.json")
    if not gate:
        problems.append("Quality Gate не запускався")
    elif gate["code_hash"] != run.code_hash():
        problems.append("код змінився після Quality Gate")
    else:
        problems += [f"обов'язкова перевірка не пройдена: {name}" for name in blocking(gate)]
        if (run.reports / VALIDATION).stat().st_mtime < (run.folder / "gate-current.json").stat().st_mtime:
            problems.append("звіт валідатора старіший за Quality Gate")
    return ("BLOCKED" if problems else "APPROVED"), problems


def show_verdict(run, args):
    value, problems = verdict(run)
    print("\n".join([value, *problems]))
    sys.exit(0 if value == "APPROVED" else 1)


def iterate(run, args):
    if run.data["iteration"] >= run.data["max_iterations"]:
        print(f"LIMIT: використано всі ітерації виправлення ({run.data['max_iterations']})")
        sys.exit(1)
    run.data["iteration"] += 1
    run.save()
    print(f"iteration {run.data['iteration']} of {run.data['max_iterations']}")


def approve(run, args):
    run.data["approvals"].append({"id": args.id, "note": args.note})
    run.save()
    print(f"approved {args.id}")


def show_diff(run, args):
    if args.names:
        print("\n".join(f"{change} {run.relative(p)}" for p, change in run.changes().items()) or "no changes")
        return
    for path in run.changes():
        copy = run.baseline_of(path)
        pair = [str(p) if p.exists() else "/dev/null" for p in (copy, path)]
        result = subprocess.run(["git", "diff", "--no-index", "--no-color", "--", *pair], capture_output=True)
        print(result.stdout.decode("utf-8", "replace").replace(str(run.folder / "baseline"), ""), end="")


def finish(run, args):
    if run.is_pending and not args.stop:
        raise FrameworkError("цільовий модуль не визначено; без нього запуск можна лише зупинити (--stop)")
    if not args.stop and run.data["mode"] != "plan":
        value, problems = verdict(run)
        if value != "APPROVED":
            finish_with(["завершити можна лише після APPROVED (або --stop)", *problems], "")
    run.data["status"] = "stopped" if args.stop else "finished"
    run.save()
    print(f"run {run.data['status']}; baseline: {run.folder / 'baseline'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, action):
        item = commands.add_parser(name)
        item.add_argument("--module", required=True)
        item.set_defaults(action=action)
        return item

    begin = commands.add_parser("start")
    begin.add_argument("--module", required=True, action="append")
    begin.add_argument("--remove-coupling", action="store_true",
                       help="create a new independent module, the given one stays read-only")
    begin.add_argument("--mode", choices=MODES, required=True)
    begin.add_argument("--session", default="")
    begin.add_argument("--base", help="Git revision to compare with instead of the current files")
    begin.add_argument("--allow", action="append", default=[], help="extra path the implementer may change")
    begin.add_argument("--max-iterations", type=int, default=RULES["max_iterations"])
    begin.add_argument("--resume", action="store_true")
    begin.add_argument("--discard", action="store_true")
    target = command("target", set_target)
    target.add_argument("--name", required=True)
    target.add_argument("--purpose", required=True)
    target.add_argument("--continue", dest="continue_existing", action="store_true",
                        help="the user confirmed that the existing folder is an unfinished result of this extraction")
    command("status", lambda run, args: show_status(run))
    for name, action in (("stage-begin", stage_begin), ("stage-end", stage_end)):
        command(name, action).add_argument("--role", choices=list(RULES["roles"]), required=True)
    for name, action in (("template", lambda run, args: print("\n\n".join(template(run, args.report)))),
                         ("check-report", lambda run, args: finish_with(check_report(run, args.report), "OK"))):
        command(name, action).add_argument("--report", choices=list(REPORTS), required=True)
    command("diff", show_diff).add_argument("--names", action="store_true")
    command("iterate", iterate)
    approval = command("approve", approve)
    approval.add_argument("--id", required=True)
    approval.add_argument("--note", required=True)
    command("verdict", show_verdict)
    command("finish", finish).add_argument("--stop", action="store_true", help="stop without approval")
    args = parser.parse_args()
    if args.command == "start":
        start(args)
    else:
        run = Run.for_module(args.module)
        if run.is_pending and args.command not in WITHOUT_TARGET:
            raise FrameworkError("спершу визначте цільовий модуль командою target")
        args.action(run, args)


if __name__ == "__main__":
    try:
        main()
    except (FrameworkError, OSError) as error:
        print(f"refactoring_run: {error}", file=sys.stderr)
        sys.exit(2)
