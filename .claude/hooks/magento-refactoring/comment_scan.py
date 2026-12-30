"""Finds the actual comments of a source file, by its format."""

import re

from common import RULES, inspect_php

FORMATS = RULES["comments"]["formats"]
REGEX_PREFIX = re.compile(r"(^|[(,=:\[!&|?{};+\-*%~^<>]|\b(return|typeof|case|in|of|delete|void|throw|new|else|do))$")


def extension(path):
    name = str(path).rsplit("/", 1)[-1].lower()
    return name.rsplit(".", 1)[-1] if "." in name else ""


def file_format(path):
    """Returns the scanner name, 'none' for formats without comments, or None when unsupported."""
    ext = extension(path)
    return FORMATS.get(ext) or ("none" if ext in RULES["comments"]["formats_without_comments"] else None)


def skip_quoted(text, i, multiline=False):
    quote, i = text[i], i + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == quote:
            return i + 1
        elif text[i] == "\n" and not multiline:
            return i
        else:
            i += 1
    return len(text)


def skip_regex(text, i):
    in_class, i = False, i + 1
    while i < len(text) and text[i] != "\n":
        if text[i] == "\\":
            i += 1
        elif text[i] == "[":
            in_class = True
        elif text[i] == "]":
            in_class = False
        elif text[i] == "/" and not in_class:
            return i + 1
        i += 1
    return i


def end_of(text, closer, i):
    found = text.find(closer, i)
    return len(text) if found < 0 else found + len(closer)


def end_of_line(text, i):
    found = text.find("\n", i)
    return len(text) if found < 0 else found


def scan_js(text, start=0, stop=None):
    spans, i, stop = [], start, len(text) if stop is None else stop
    templates, depth = [], 0
    before = ""
    while i < stop:
        ch = text[i]
        if text.startswith("//", i):
            end = min(end_of_line(text, i), stop)
            spans.append((i, end))
        elif text.startswith("/*", i):
            end = min(end_of(text, "*/", i + 2), stop)
            spans.append((i, end))
        elif ch in "'\"":
            end = skip_quoted(text, i)
            before = "'"
        elif ch == "`" or (ch == "}" and templates and templates[-1] == depth):
            if ch == "}":
                templates.pop()
            end = i + 1
            while end < stop and text[end] != "`" and not text.startswith("${", end):
                end += 2 if text[end] == "\\" else 1
            if text.startswith("${", end):
                templates.append(depth)
                end += 2
                before = "{"
            else:
                end += 1
                before = "'"
        elif ch == "/" and REGEX_PREFIX.search(before):
            end = skip_regex(text, i)
            before = "'"
        else:
            depth += (ch == "{") - (ch == "}")
            before = before if ch.isspace() else (before + ch)[-12:]
            end = i + 1
            if ch.isspace() and before[-1:].isalnum():
                before += " " if text[end:end + 1].isalnum() else ""
        i = end
    return spans


def scan_css(text, start=0, stop=None, line_comments=False):
    spans, i, stop = [], start, len(text) if stop is None else stop
    unquoted_url = re.compile(r"url\(\s*(?![\"'\s])[^)]*\)", re.I)
    while i < stop:
        url = unquoted_url.match(text, i)
        if url:
            end = url.end()
        elif text[i] in "'\"":
            end = skip_quoted(text, i)
        elif text.startswith("/*", i):
            end = min(end_of(text, "*/", i + 2), stop)
            spans.append((i, end))
        elif line_comments and text.startswith("//", i):
            end = min(end_of_line(text, i), stop)
            spans.append((i, end))
        else:
            end = i + 1
        i = end
    return spans


def scan_xml(text):
    pattern = re.compile(r"<!\[CDATA\[.*?(?:\]\]>|$)|(<!--.*?(?:-->|$(?!\n)))", re.S)
    return [m.span(1) for m in pattern.finditer(text) if m.group(1)]


def scan_html(text, start=0, stop=None):
    spans = []
    pattern = re.compile(r"(<!--.*?-->)|<(script|style)\b([^>]*)>(.*?)</\2\s*>", re.S | re.I)
    for match in pattern.finditer(text, start, len(text) if stop is None else stop):
        kind = re.search(r"\btype\s*=\s*[\"']?([^\"'\s>]+)", match.group(3) or "", re.I)
        kind = kind.group(1).lower() if kind else ""
        if match.group(1):
            spans.append(match.span(1))
        elif match.group(2).lower() == "style":
            spans += scan_css(text, *match.span(4), line_comments="less" in kind)
        elif "template" in kind or "html" in kind:
            spans += scan_html(text, *match.span(4))
        elif not kind or "javascript" in kind or kind == "module":
            spans += scan_js(text, *match.span(4))
    return spans


def scan_graphql(text):
    pattern = re.compile(r'"""(?:\\"""|.)*?"""|"(?:\\.|[^"\\\n])*"|(#[^\n]*)', re.S)
    return [m.span(1) for m in pattern.finditer(text) if m.group(1)]


def scan_php(text, info):
    """Merges PHP comments with the comments of the markup around the PHP code."""
    spans = [(c["start"], c["end"], c["member"]) for c in info["comments"]]
    if any(text[a:b].strip() for a, b in info["markup"]):
        masked = list(re.sub(r"[^\n]", " ", text))
        for a, b in info["markup"]:
            masked[a:b] = text[a:b]
        spans += [(a, b, "") for a, b in scan_html("".join(masked))]
    return sorted(spans)


SCANNERS = {
    "js": scan_js,
    "css": scan_css,
    "less": lambda text: scan_css(text, line_comments=True),
    "xml": scan_xml,
    "html": scan_html,
    "graphql": scan_graphql,
}


def scan_files(paths):
    """Returns {path: (text, comments)}; one character of the text is one byte of the file."""
    php = inspect_php([p for p in paths if file_format(p) == "php"])
    result = {}
    for path in paths:
        text = path.read_bytes().decode("latin-1")
        info = php.get(str(path))
        if info:
            spans = scan_php(text, info)
        else:
            spans = [(a, b, "") for a, b in SCANNERS[file_format(path)](text)]
        result[path] = (text, group_comments(text, spans), info)
    return result


def group_comments(text, spans):
    """Joins line comments standing on consecutive lines into one comment."""
    comments = []
    for start, end, member in spans:
        while end > start and text[end - 1] in "\r\n":
            end -= 1
        line = text.count("\n", 0, start) + 1
        is_line = text[start:start + 2] == "//" or text[start] == "#"
        alone = not text[text.rfind("\n", 0, start) + 1:start].strip()
        previous = comments[-1] if comments else None
        joins = previous and is_line and alone and previous["is_line"] and previous["alone"]
        if joins and previous["end_line"] == line - 1:
            previous["end"], previous["end_line"] = end, line
        else:
            comments.append({"start": start, "end": end, "line": line, "alone": alone, "is_line": is_line,
                             "end_line": line + text.count("\n", start, end), "member": member})
    for comment in comments:
        raw = text[comment["start"]:comment["end"]]
        comment["lines"] = clean_lines(raw.encode("latin-1").decode("utf-8", "replace"))
        comment["key"] = " ".join(line for line in comment["lines"] if line)
    return comments


def clean_lines(raw):
    raw = re.sub(r"^\s*(<!--|/\*+)|(-->|\*+/)\s*$", "", raw)
    lines = [re.sub(r"^\s*(/\*+|//+|#+(?!\[)|\*+/?)?\s?", "", line).strip() for line in raw.split("\n")]
    return ["" if re.fullmatch(r"[\W_]*", line) else line for line in lines]
