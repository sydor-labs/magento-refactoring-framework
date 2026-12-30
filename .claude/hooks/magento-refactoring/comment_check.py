"""Checks comments of a module against the comment policy; `fix` only tidies their blank lines."""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from comment_scan import file_format, scan_files
from common import RULES, FrameworkError, Run
from provenance import core_comments, find_origin

POLICY = RULES["comments"]
LICENSE = re.compile(POLICY["license_pattern"], re.I)
DIRECTIVE = re.compile(POLICY["directive_pattern"], re.I)
NON_ENGLISH = re.compile(POLICY["non_english_pattern"])
IGNORED = re.compile(POLICY["ignored_files"])
HEADER_LINES = 30


def is_license(comment):
    return (comment["line"] <= HEADER_LINES and "::" not in comment["member"]
            and bool(LICENSE.search(comment["key"])))


def is_directive(comment):
    lines = [line for line in comment["lines"] if line]
    return bool(lines) and all(DIRECTIVE.match(line) for line in lines)


def description(comment):
    """Text lines of a comment without annotations and their continuation lines."""
    text, in_annotation = [], False
    for line in comment["lines"]:
        if DIRECTIVE.match(line):
            continue
        if line.startswith("@"):
            in_annotation = True
        elif not line:
            in_annotation = False
        elif not in_annotation:
            text.append(line)
    return text


def size(text):
    return sum(1 + (len(line) - 1) // POLICY["wrap_width"] for line in text)


class Checker:
    def __init__(self, run):
        self.run = run
        self.findings = []
        self.known_comments = None

    def report(self, path, comment, rule, severity, message, member=""):
        member = member or (comment["member"].split("::")[-1] if comment else "")
        approval = f"comment:{self.run.relative(path)}:{member or 'file'}"
        if approval in self.run.approvals:
            return
        self.findings.append({
            "approval": approval,
            "file": self.run.relative(path), "line": comment["line"] if comment else 1,
            "end_line": comment["end_line"] if comment else 1, "rule": rule, "severity": severity,
            "message": message, "snippet": comment["key"][:80] if comment else "",
        })

    def check(self, paths):
        paths = [p for p in dict.fromkeys(paths) if not IGNORED.search(p.name)]
        for path in paths:
            if path.exists() and file_format(path) is None:
                self.report(path, None, "unsupported-format", "warning", "формат не підтримується, коментарі не перевірено")
        supported = [p for p in paths if file_format(p) not in (None, "none")]
        current = scan_files([p for p in supported if p.exists()])
        copies = {p: self.run.baseline_of(p) for p in supported if self.run.baseline_of(p).exists()}
        baseline = scan_files(list(copies.values()))
        for path, (text, comments, info) in current.items():
            before = baseline.get(copies.get(path))
            self.check_file(path, text, comments, info, before)
            if before:
                self.check_preserved(path, copies[path], comments, info, before[1])
        return self.findings

    def check_file(self, path, text, comments, info, before):
        unseen = Counter(c["key"] for c in before[1]) if before else Counter()
        origin_status, origin = None, None
        previous = None
        is_api = "/Api/" in str(path) or any(
            "@api" in c["key"] and c["member"] and "::" not in c["member"] for c in comments)
        for comment in comments:
            if not comment["key"] or is_license(comment) or is_directive(comment):
                continue
            is_known = unseen[comment["key"]] > 0
            unseen[comment["key"]] -= is_known
            comment["text"] = description(comment)
            problems = self.problems(text, comment, is_api or "@api" in comment["key"], previous)
            previous = comment
            if not problems:
                continue
            if origin_status is None:
                origin_status, origin, _ = find_origin(path, self.run.project)
                protected = core_comments(origin) if origin else set()
            if comment["key"] in protected:
                continue
            is_known = is_known or self.is_known(comment["key"])
            for rule, severity, message in problems:
                if origin_status == "unknown" and not self.run.has_baseline:
                    severity, message = "warning", message + "; походження з Magento Core не визначено"
                elif is_known:
                    severity, message = "warning", message + "; коментар був до рефакторингу"
                self.report(path, comment, rule, severity, message)

    @staticmethod
    def problems(text, comment, is_api, previous):
        found = []
        limit = POLICY["max_text_lines"]
        lines = size(comment["text"])
        if lines > limit:
            if is_api:
                found.append(("max-lines", "warning", f"{lines} рядків опису в публічному API: перевірити потребу"))
            else:
                found.append(("max-lines", "error", f"{lines} рядків опису, дозволено не більше {limit}"))
        elif previous and lines and size(previous["text"]) and not text[previous["end"]:comment["start"]].strip():
            total = size(previous["text"]) + lines
            if total > limit and size(previous["text"]) <= limit:
                found.append(("split-comment", "error", f"коментар розділено на блоки, разом {total} рядків опису"))
        if NON_ENGLISH.search(comment["key"]):
            found.append(("language", "error", "коментарі в коді пишуться англійською"))
        return found

    def is_known(self, key):
        if self.known_comments is None:
            copies = [self.run.baseline_of(p) for p in self.run.baseline_files()
                      if file_format(p) not in (None, "none") and not IGNORED.search(p.name)]
            self.known_comments = {c["key"] for _, comments, _ in scan_files(copies).values() for c in comments}
        return key in self.known_comments

    def check_preserved(self, path, copy, comments, info, before):
        keys = Counter(c["key"] for c in comments)
        missing = [c for c in before if c["key"] and not keys[c["key"]]]
        if missing:
            self.check_missing(path, copy, comments, info, missing)
        for annotation, severity in POLICY["guarded_annotations"].items():
            def total(group):
                return sum(len(re.findall(re.escape(annotation) + r"\b", c["key"])) for c in group)
            if total(comments) < total(before):
                self.report(path, None, "annotation-removed", severity, f"зникла анотація {annotation}")

    def check_missing(self, path, copy, comments, info, missing):
        _, origin, _ = find_origin(path, self.run.project, copy)
        protected = core_comments(origin) if origin else set()
        members = {m["id"].split("::")[-1] for m in info["members"]} if info else set()
        for comment in missing:
            member = comment["member"].split("::")[-1]
            is_core = comment["key"] in protected and (not member or member in members)
            if is_license(comment) or is_core:
                kind = "ліцензію або copyright" if is_license(comment) else f"оригінальний коментар Magento Core ({origin})"
                self.report(path, None, "protected-comment", "error",
                            f"змінено або видалено {kind}: «{comment['key'][:80]}»; відновіть", member)


def check(run, paths=None):
    paths = [p for p, change in run.changes().items() if change != "deleted"] if paths is None else paths
    return Checker(run).check(paths)


def tidy(raw):
    eol = "\r\n" if "\r\n" in raw else "\n"
    lines = [line.rstrip() for line in raw.split("\n")]
    if len(lines) < 3 or not raw.startswith("/*"):
        return eol.join(lines)
    body = []
    for line in lines[1:-1]:
        is_empty = line.strip() in ("", "*")
        if not is_empty or (body and body[-1].strip() not in ("", "*")):
            body.append(line)
    while body and body[-1].strip() in ("", "*"):
        body.pop()
    return eol.join([lines[0], *body, lines[-1]])


def fix(run, paths):
    """Tidies unprotected comments of the given files and returns the changed files."""
    changed = []
    supported = [p for p in paths if file_format(p) not in (None, "none") and not IGNORED.search(p.name)]
    for path, (text, comments, _) in scan_files(supported).items():
        status, origin, _ = find_origin(path, run.project)
        if status == "unknown":
            continue
        protected = core_comments(origin) if origin else set()
        result = text
        for comment in reversed(comments):
            if is_license(comment) or is_directive(comment) or comment["key"] in protected:
                continue
            start, end = comment["start"], comment["end"]
            result = result[:start] + tidy(text[start:end]) + result[end:]
        if result != text:
            path.write_bytes(result.encode("latin-1"))
            changed.append(path)
    return changed


def as_text(findings):
    return "\n".join(f"{f['file']}:{f['line']}: {f['severity']} [{f['rule']}] {f['message']}"
                     + (f" — «{f['snippet']}»" if f["snippet"] else "") for f in findings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["check", "fix"])
    parser.add_argument("--module", required=True)
    parser.add_argument("--all", action="store_true", help="every file of the scope, not only the changed ones")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_intermixed_args()
    run = Run.for_module(args.module, required=False)
    if run.is_pending:
        raise FrameworkError("цільовий модуль ще не визначено")
    files = [f.resolve() for f in args.files]
    outside = [str(f) for f in files if not run.in_scope(f)]
    if outside:
        raise FrameworkError(f"outside the scope of the run: {', '.join(outside)}")
    if not files:
        files = run.current_files() if args.all else [p for p, c in run.changes().items() if c != "deleted"]
    if args.mode == "fix":
        changed = [run.relative(p) for p in fix(run, files)]
        print(json.dumps({"changed": changed}) if args.format == "json" else "\n".join(changed) or "nothing to fix")
        return 0
    findings = check(run, files)
    errors = sum(f["severity"] == "error" for f in findings)
    if args.format == "json":
        print(json.dumps({"files": len(files), "errors": errors, "findings": findings}, ensure_ascii=False, indent=1))
    else:
        print(as_text(findings) or "OK", f"\nfiles: {len(files)}, errors: {errors}", sep="")
    return 1 if errors else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (FrameworkError, OSError) as error:
        print(f"comment_check: {error}", file=sys.stderr)
        sys.exit(2)
