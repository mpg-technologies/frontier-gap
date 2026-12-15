"""Scrub provider secrets from what the kit writes under runs/ (and so from what it re-uploads to other sessions).

Agents run with the caller's environment, so a builder that runs `env` or writes a `.env` can put a provider key
into a tool output or a workspace file. Known key shapes are replaced wherever they appear. The generic rule (for
NAME=value or NAME: value where NAME ends in API_KEY, TOKEN or SECRET, keep the name and replace the value) applies
to the kit's logs and meta text, and in a workspace only to `.env` / `.env.*` files: it also matches ordinary code
(`API_TOKEN: str = ...`), and the kit must never change the agent's code before scoring it.
"""
from __future__ import annotations

import os
import re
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


def scrub_tree(root: Path) -> int:
    """Rewrite UTF-8 text files under ``root`` with secrets replaced (the file is kept); skips .git and symlinks.
    Code is never changed: only key shapes are replaced, except in `.env` / `.env.*` files (the generic rule too)."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            f = Path(dirpath) / name
            if f.is_symlink():
                continue
            try:
                text = f.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                continue
            new, k = scrub(text, generic=is_env_file(name))
            if k:
                f.write_bytes(new.encode("utf-8"))
                n += k
    return n
