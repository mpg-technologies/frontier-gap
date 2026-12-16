"""Scrub provider secrets from what the kit writes under runs/ (and so from what it re-uploads to other sessions).

Agents run with the caller's environment, so a builder that runs `env` or writes a `.env` can put a provider key
into a tool output or a workspace file. Known key shapes are replaced wherever they appear. The generic rule (for
NAME=value or NAME: value where NAME ends in API_KEY, TOKEN or SECRET, keep the name and replace the value) applies
to the kit's logs and meta text, and in a workspace only to `.env` / `.env.*` files: it also matches ordinary code
(`API_TOKEN: str = ...`), and the kit must never change the agent's code before scoring it.
"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

REDACTED = "[REDACTED]"
_ASSIGN = re.compile(r"([A-Z0-9_]*(?:API_KEY|TOKEN|SECRET)[ \t]*[=:][ \t]*)([^\s\"'}\],]+)")  # one line, stops at quotes/brackets
_KEYS = (re.compile(r"sk-or-v1-[A-Za-z0-9]+"), re.compile(r"sk-ant-[A-Za-z0-9_-]+"))


def scrub(text: str, generic: bool = True) -> tuple[str, int]:
    """(text with secrets replaced, number replaced). Idempotent: a value already redacted is not counted again.
    ``generic=False`` replaces only the known key shapes."""
    n = 0

    def value(m: re.Match) -> str:
        nonlocal n
        if m.string.startswith(REDACTED, m.start(2)):
            return m.group(0)
        n += 1
        return m.group(1) + REDACTED
    if generic:
        text = _ASSIGN.sub(value, text)
    for pattern in _KEYS:
        text, k = pattern.subn(REDACTED, text)
        n += k
    return text, n


def scrub_obj(obj):
    """Scrub every string inside a JSON-like value (before serialising, so the JSON stays valid)."""
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, list):
        out, n = [], 0
        for v in obj:
            v, k = scrub_obj(v)
            out.append(v)
            n += k
        return out, n
    if isinstance(obj, dict):
        out, n = {}, 0
        for key, v in obj.items():
            out[key], k = scrub_obj(v)
            n += k
        return out, n
    return obj, 0


def is_env_file(name: str) -> bool:
    return name == ".env" or name.startswith(".env.")


def _scrub_json_text(text: str, lines: bool) -> tuple[str, int]:
    """Scrub a JSON document (``lines``: JSON lines) value by value, so escapes stay valid JSON; a document or line
    that is not JSON gets the plain scrub. Unchanged lines are kept byte for byte."""
    obj = _NOT_JSON
    if not lines:
        try:
            obj = json.loads(text)
        except ValueError:
            pass
    if obj is not _NOT_JSON:
        new, n = scrub_obj(obj)
        return (json.dumps(new, ensure_ascii=False, indent=2) + "\n", n) if n else (text, 0)
    out, total = [], 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        try:
            new, n = scrub_obj(json.loads(body))
            if n:
                line = json.dumps(new, ensure_ascii=False) + line[len(body):]
        except ValueError:
            body2, n = scrub(body)
            if n:
                line = body2 + line[len(body):]
        out.append(line)
        total += n
    return "".join(out), total


_NOT_JSON = object()


def scrub_tree(root: Path, logs: bool = False) -> int:
    """Rewrite UTF-8 text files under ``root`` with secrets replaced (the file is kept); skips .git, symlinks and
    anything that is not a regular file (socket, FIFO, device), and a file it cannot read or write.
    Code is never changed: only key shapes are replaced, except in `.env` / `.env.*` files (the generic rule too).
    ``logs``: the tree holds logs (a harness's session files), not code to score: the generic rule applies to all,
    and JSON / JSON-lines files are scrubbed value by value so they stay valid."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            f = Path(dirpath) / name
            try:
                if not stat.S_ISREG(f.lstat().st_mode):
                    continue
                text = f.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if logs and name.endswith((".json", ".jsonl")):
                new, k = _scrub_json_text(text, lines=name.endswith(".jsonl"))
            else:
                new, k = scrub(text, generic=logs or is_env_file(name))
            if k:
                try:
                    f.write_bytes(new.encode("utf-8"))
                except OSError:
                    continue
                n += k
    return n
