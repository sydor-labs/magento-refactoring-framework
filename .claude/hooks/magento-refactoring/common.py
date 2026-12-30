"""Shared rules, paths, run state and PHP inspection of the refactoring framework."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from framework_update import files_of

FRAMEWORK = Path(__file__).resolve().parent
CLAUDE_DIR = FRAMEWORK.parent.parent
POLICIES = CLAUDE_DIR / "policies" / "magento-refactoring"
RULES = json.loads((POLICIES / "rules.json").read_text(encoding="utf-8"))
STATE = Path(os.environ.get("MAGENTO_REFACTORING_STATE")
             or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "magento-refactoring")
LARGE_FILE = 1_000_000


class FrameworkError(Exception):
    pass


def read_text(path):
    return Path(path).read_bytes().decode("utf-8", errors="surrogateescape")


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)


def is_inside(path, parent):
    return path == parent or parent in path.parents


def iter_files(root):
    root = Path(root)
    if root.is_file():
        return [root]
    files = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in RULES["excluded_dirs"])
        files += [Path(folder, n) for n in sorted(names) if not Path(folder, n).is_symlink()]
    return files


def fingerprint(path):
    try:
        info = os.stat(path)
        if info.st_size > LARGE_FILE:
            return f"{info.st_size}:{info.st_mtime_ns}"
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return "missing"


def sections(text):
    """Titles and bodies of the sections of a Markdown text, ignoring fenced code."""
    headings, body, fenced = [], {}, False
    for line in text.split("\n"):
        if re.match(r"\s*(```|~~~)", line):
            fenced = not fenced
        if not fenced and re.match(r"#+ ", line):
            headings.append(line.strip())
        elif headings:
            body.setdefault(headings[-1], []).append(line)
    return headings, {h: "\n".join(lines).strip() for h, lines in body.items()}


def finding(file, rule, message, line=0):
    return {"file": file, "line": line, "rule": rule, "message": message.strip()[:400]}


def module_root(path):
    path = Path(path).expanduser().resolve()
    for folder in [path, *path.parents]:
        if (folder / "registration.php").is_file() and (folder / "etc/module.xml").is_file():
            return folder
    raise FrameworkError(f"{path} is not inside a Magento 2 module (registration.php and etc/module.xml)")


def module_name(root):
    text = re.sub(r"<!--.*?-->", "", read_text(root / "etc/module.xml"), flags=re.S)
    declared = re.search(r"<module\b[^>]*\bname\s*=\s*[\"']([A-Za-z0-9]+_[A-Za-z0-9_]+)[\"']", text)
    if not declared:
        raise FrameworkError(f"{root}/etc/module.xml does not declare a module name")
    registered = re.findall(r"[\"']([A-Za-z0-9]+_[A-Za-z0-9_]+)[\"']", read_text(root / "registration.php"))
    return declared.group(1), declared.group(1) in registered


def project_root(root):
    for folder in root.parents:
        if (folder / "app/etc").is_dir() or (folder / "vendor/magento").is_dir():
            return folder
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                            capture_output=True, text=True)
    return Path(result.stdout.strip()) if result.returncode == 0 else root


class Run:
    """State of one refactoring run, kept outside the project.

    An extraction run has a read-only source module and creates a separate target module; until the
    target is named the run is pending and nothing but the reports of the source may be written.
    """

    def __init__(self, folder, data=None):
        self.folder = Path(folder)
        self.data = data or read_json(self.folder / "run.json")
        if self.data is None:
            raise FrameworkError(f"No run in {folder}")

    @staticmethod
    def folder_for(project, module):
        return STATE / "runs" / hashlib.sha1(str(project).encode()).hexdigest()[:12] / module

    @classmethod
    def for_module(cls, path, required=True):
        """Without a run, `required=False` gives a temporary one that has no baseline."""
        extraction = cls.extraction_to(path)
        if extraction:
            return extraction
        root = module_root(path)
        project, name = project_root(root), module_name(root)[0]
        folder = cls.folder_for(project, name)
        if not required and not (folder / "run.json").exists():
            return cls(folder, cls.describe(root, project, name))
        return cls(folder)

    @classmethod
    def extraction_to(cls, path):
        """The active run that creates the module at this path, if any."""
        path = Path(path).expanduser().resolve()
        for file in sorted((STATE / "runs").glob("*/*/run.json")):
            run = cls(file.parent)
            if run.source and run.data["status"] == "active" and not run.is_pending and is_inside(path, run.root):
                return run
        return None

    @staticmethod
    def describe(root, project, name):
        return {"module": name, "root": str(root), "project": str(project), "reports": str(project / ".dev" / name),
                "extra_scope": [], "approvals": [], "status": "none", "session": "", "iteration": 0}

    @classmethod
    def for_session(cls, session):
        link = read_json(STATE / "sessions" / f"{session}.json") if session else None
        if not link:
            return None
        run = cls(link["run"])
        return run if run.data["status"] == "active" and run.data["session"] == session else None

    def save(self):
        write_json(self.folder / "run.json", self.data)

    @property
    def root(self):
        return Path(self.data["root"])

    @property
    def project(self):
        return Path(self.data["project"])

    @property
    def reports(self):
        return Path(self.data["reports"])

    @property
    def source(self):
        """Name, root and reports of the read-only source module of an extraction run."""
        return self.data.get("source")

    @property
    def is_pending(self):
        return bool(self.source) and not self.data.get("purpose")

    @property
    def report_folders(self):
        return [self.reports, *([Path(self.source["reports"])] if self.source else [])]

    def report_path(self, name):
        is_analysis = name in RULES["roles"]["analyzer"]["writes"]
        return (self.report_folders[-1] if is_analysis else self.reports) / name

    def source_changes(self):
        """Files of the source module that differ from their state at the start."""
        if not self.source:
            return []
        root, copy = Path(self.source["root"]), self.folder / "source"
        names = {p.relative_to(root) for p in iter_files(root)} | {p.relative_to(copy) for p in copy.rglob("*")
                                                                   if p.is_file()}
        return [str(root / n) for n in sorted(names) if fingerprint(root / n) != fingerprint(copy / n)]

    @property
    def scope(self):
        if self.is_pending:
            return []
        return [self.root, *map(Path, self.data["extra_scope"])]

    @property
    def approvals(self):
        return {a["id"] for a in self.data["approvals"]}

    @property
    def has_baseline(self):
        return (self.folder / "baseline").exists()

    def in_scope(self, path):
        return any(is_inside(Path(path), s) for s in self.scope)

    def relative(self, path):
        return str(Path(path).relative_to(self.project))

    def baseline_of(self, path):
        return self.folder / "baseline" / self.relative(path)

    def current_files(self):
        return [f for s in self.scope if s.exists() for f in iter_files(s)]

    def baseline_files(self):
        base = self.folder / "baseline"
        return [self.project / f.relative_to(base) for f in base.rglob("*") if f.is_file()]

    def changes(self):
        """Paths of the scope mapped to added, modified or deleted."""
        current, before = set(self.current_files()), set(self.baseline_files())
        result = {p: "added" for p in current - before}
        result.update({p: "deleted" for p in before - current})
        result.update({p: "modified" for p in current & before
                       if p.read_bytes() != self.baseline_of(p).read_bytes()})
        return dict(sorted(result.items()))

    def code_hash(self):
        digest = hashlib.sha256()
        for path in sorted(self.current_files()):
            digest.update(f"{path}:{fingerprint(path)}\n".encode())
        return digest.hexdigest()

    def outside_fingerprints(self):
        """State of project files that differ from Git, or of the code folders without Git."""
        result = subprocess.run(["git", "-C", str(self.project), "status", "--porcelain=v1", "-z", "-uall",
                                 "--no-renames"], capture_output=True)
        if result.returncode == 0:
            top = Path(subprocess.run(["git", "-C", str(self.project), "rev-parse", "--show-toplevel"],
                                      capture_output=True, text=True).stdout.strip())
            entries = result.stdout.decode("utf-8", "surrogateescape").split("\0")
            paths = [top / entry[3:] for entry in entries if entry]
        else:
            paths = [f for d in ("app/code", "app/design", "app/etc") for f in iter_files(self.project / d)]
        return {str(p): fingerprint(p) for p in paths if not self.is_own(p)}

    def is_own(self, path):
        return self.in_scope(path) or any(is_inside(path, folder) for folder in self.report_folders)

    def outside_changes(self, before):
        after = self.outside_fingerprints()
        return sorted(p for p in before.keys() | after.keys()
                      if before.get(p) != after.get(p) and not self.is_own(Path(p))
                      and f"scope:{self.relative_or_full(p)}" not in self.approvals)

    def relative_or_full(self, path):
        return self.relative(path) if is_inside(Path(path), self.project) else str(path)


def framework_files():
    return [CLAUDE_DIR / name for name in files_of(CLAUDE_DIR)] + [CLAUDE_DIR / "settings.json"]


def inspect_php(paths):
    """Comments, class members and post-7.4 features of PHP files, by path."""
    paths = [str(p) for p in paths]
    if not paths:
        return {}
    php = os.environ.get("MAGENTO_REFACTORING_PHP") or shutil.which("php")
    if not php:
        raise FrameworkError("PHP CLI is required to read PHP files; set MAGENTO_REFACTORING_PHP")
    newer = RULES["gate"]["php_after_minimum"]
    request = {"files": paths, "functions": newer["functions"], "classes": newer["classes"]}
    result = subprocess.run([php, "-d", "display_errors=stderr", str(FRAMEWORK / "php_inspect.php")],
                            input=json.dumps(request), capture_output=True, text=True)
    if result.returncode != 0:
        raise FrameworkError(f"php_inspect.php failed: {result.stderr.strip()[:500]}")
    return json.loads(result.stdout)
