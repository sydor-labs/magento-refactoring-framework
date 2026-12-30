"""Finds the Magento Core file that a custom file was copied or adapted from."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from comment_scan import extension, file_format, scan_files
from common import RULES, STATE, FrameworkError, Run, inspect_php, is_inside, read_json, read_text, write_json

SETTINGS = RULES["provenance"]
CORE_HINT = re.compile(SETTINGS["core_hint_pattern"], re.I | re.M)
NOT_CODE = re.compile(r"^(\*|//|/\*|<!--|#|use |namespace |<\?|xsi:|\"use strict)")


def core_index(project):
    """File names of the installed Magento Core mapped to their paths."""
    installed = project / "vendor/composer/installed.json"
    stamp = str(installed.stat().st_mtime_ns) if installed.exists() else "none"
    cache = STATE / "core-index" / (hashlib.sha1(str(project).encode()).hexdigest()[:12] + ".json")
    data = read_json(cache)
    if data and data["stamp"] == stamp and stamp != "none":
        return data["files"]
    files = {}
    for root in SETTINGS["core_roots"]:
        for folder, dirs, names in os.walk(project / root):
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".git")]
            for name in names:
                if file_format(name) not in (None, "none"):
                    files.setdefault(name, []).append(os.path.join(folder, name))
    write_json(cache, {"stamp": stamp, "files": files})
    return files


def code_lines(path):
    lines = (line.strip() for line in read_text(path).split("\n"))
    return {line for line in lines if len(line) >= 12 and not NOT_CODE.match(line)}


def find_origin(path, project, content_path=None):
    """Returns (status, core path or None, share); status is core, none or unknown."""
    source = content_path or path
    own = code_lines(source)
    best = (0.0, None)
    for candidate in core_index(project).get(path.name, []):
        if candidate == str(path):
            continue
        original = code_lines(candidate)
        shared = len(own & original)
        ratio = shared / max(1, min(len(own), len(original)))
        if shared >= SETTINGS["minimum_shared_lines"] and ratio > best[0]:
            best = (ratio, Path(candidate))
    if best[0] >= SETTINGS["minimum_shared_ratio"]:
        return "core", best[1], best[0]
    return ("unknown" if CORE_HINT.search(read_text(source)) else "none"), None, best[0]


def core_comments(origin):
    return {comment["key"] for comment in scan_files([origin])[origin][1] if comment["key"]}


def package_version(origin):
    for folder in origin.parents:
        composer = read_json(folder / "composer.json")
        if composer:
            return f"{composer.get('name', folder.name)} {composer.get('version', '')}".strip()
    return ""


def describe(path, project):
    status, origin, share = find_origin(path, project)
    result = {"file": str(path), "status": status, "similarity": round(share, 2),
              "origin": str(origin) if origin else None}
    if not origin:
        return result
    result["origin_version"] = package_version(origin)
    if extension(path) in ("php", "phtml"):
        info = inspect_php([path, origin])

        def by_name(source):
            return {m["id"].split("::")[-1]: m for m in info[str(source)]["members"] if m["kind"] != "class"}

        own, original = by_name(path), by_name(origin)
        result["members"] = {
            name: "custom" if name not in original
            else "original" if (m["hash"], m["signature"]) == (original[name]["hash"], original[name]["signature"])
            else "modified" for name, m in own.items()}
        result["not_copied"] = sorted(original.keys() - own.keys())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module", required=True)
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_intermixed_args()
    run = Run.for_module(args.module, required=False)
    files = [f.resolve() for f in args.files] or run.current_files()
    supported = [f for f in files if is_inside(f, run.project) and file_format(f) not in (None, "none")]
    found = [describe(f, run.project) for f in supported]
    shown = found if args.files else [f for f in found if f["status"] != "none"]
    print(json.dumps(shown, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    try:
        main()
    except (FrameworkError, OSError) as error:
        sys.exit(f"provenance: {error}")
