"""Reading a submitted project's Python files without trusting them to be well-formed."""
from __future__ import annotations

import ast
import codecs
import io
import re
import tokenize
import warnings

TOO_DEEP = (RecursionError, MemoryError)  # what Python raises for code nested too deeply to parse


def parse(text: str) -> ast.Module | None:
    """The syntax tree, or None if Python cannot build one."""
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, *TOO_DEEP):
        return None


def loads(source: bytes) -> bool:
    """Whether Python can load this file. Bytes, because Python accepts a byte order mark or a declared encoding, but no
    stray bytes. Compiled, not run: a parse alone accepts a ``break`` outside a loop, which stops mypy."""
    try:
        with warnings.catch_warnings(action="ignore"):
            compile(source, "<project>", "exec", dont_inherit=True)
    except (SyntaxError, ValueError, *TOO_DEEP):
        return False
    return True


def plain(source: bytes) -> bytes:
    """The same code as UTF-8 without a byte order mark, which is all that some analysers can read. Lines keep their
    numbers and lengths. Bytes that already are that, or that Python cannot decode, come back unchanged."""
    try:
        encoding = codecs.lookup(tokenize.detect_encoding(io.BytesIO(source).readline)[0]).name
        text = source.decode(encoding)
        if text.encode() == source:
            return source
        if encoding not in ("utf-8", "utf-8-sig"):  # the declaration would now be wrong
            lines = io.StringIO(text, newline="").readlines()
            lines[:2] = [re.sub(r"coding(?=[:=])", "c0ding", x) if x.lstrip(" \t\f").startswith("#") else x
                         for x in lines[:2]]
            text = "".join(lines)
        return text.encode()
    except (SyntaxError, LookupError, ValueError):
        return source
