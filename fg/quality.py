"""Static quality metrics for a Python codebase. External analysers run through uvx at pinned versions."""
from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import math
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from fg import sandbox
from fg.abstractions import single_use_abstractions
from fg.source import loads, parse, plain

TOOLS = {"radon": "radon==6.0.1", "ruff": "ruff==0.17.7", "mypy": "mypy==2.4.1", "vulture": "vulture==2.16"}
RUFF_RULES = "E,F,W,B,SIM,C4,UP,N"
RUFF_LINE_LENGTH = "120"
WEB = {"fastapi", "starlette"}
DB = {"sqlite3", "sqlalchemy", "sqlmodel", "aiosqlite", "peewee", "databases", "psycopg", "psycopg2", "pymongo"}
DUP_WINDOW = 6
SKIP_DIRS = {".fg-venv", "tests", "test", "node_modules", "__pycache__", "docs"}


def source_files(app_dir: Path) -> list[Path]:
    """Non-test Python source files, sorted."""
    out = []
    for p in sorted(Path(app_dir).rglob("*.py")):
        rel = p.relative_to(app_dir)
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts[:-1]):
            continue
        if p.name == "conftest.py" or p.name.startswith("test_") or p.name.endswith("_test.py"):
            continue
        if p.is_symlink() or not p.is_file():  # a link could lead to a file that is not the project's
            continue
        out.append(p)
    return out


def _code_lines(text: str) -> list[tuple[int, str]]:
    return [(i, s) for i, line in enumerate(text.splitlines(), 1) if (s := line.strip()) and not s.startswith("#")]


def _functions(code: dict[str, str]) -> list[int]:
    lengths = []
    for text in code.values():
        if (tree := parse(text)) is None:
            continue
        lengths += [n.end_lineno - n.lineno + 1 for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    return lengths


def _unusable(raw: dict[str, bytes], functions: int) -> str | None:
    """Why this code earns nothing for quality, or None. The analysers skip or refuse such code, so their numbers would
    be missing or would flatter it."""
    if not raw:
        return "no Python source files"
    if broken := [rel for rel, source in raw.items() if not loads(source)]:
        return f"does not parse: {', '.join(broken)}"
    return None if functions else "no functions"


def _imports(text: str) -> list[str]:
    if (tree := parse(text)) is None:
        return []
    roots = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            roots |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            roots.add(n.module.split(".")[0])
    return [c for c, names in (("web", WEB), ("db", DB)) if roots & names]


def duplicated_lines(code: dict[str, str]) -> int:
    """Lines inside a run of >= DUP_WINDOW normalised lines that also appears earlier (any file, same file included)."""
    windows: dict[str, list[list[tuple[str, int]]]] = {}
    for path, text in code.items():
        lines = [(i, s) for i, s in _code_lines(text) if not s.startswith(("import ", "from "))]
        for k in range(len(lines) - DUP_WINDOW + 1):
            chunk = lines[k:k + DUP_WINDOW]
            key = hashlib.sha1("\n".join(s for _, s in chunk).encode()).hexdigest()
            windows.setdefault(key, []).append([(path, i) for i, _ in chunk])
    marked = set()
    for occurrences in windows.values():
        for occ in occurrences[1:]:
            marked |= set(occ)
    return len(marked)


def _p90(values: list[int]) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]


def _run(uvx: str | None, tool: list[str], cwd: Path, ok_codes=(0,)) -> str:
    if uvx is None:
        raise RuntimeError("uvx is not available")
    env = {k: v for k, v in os.environ.items() if k != "UV_OVERRIDE"}  # the project's pins are not the analysers'
    if sandbox.active():
        env["HOME"] = sandbox.HOME
    proc = subprocess.run([uvx, "--quiet", *tool], cwd=cwd, capture_output=True, text=True, timeout=600, env=env,
                          **sandbox.as_agent())  # they read code that nobody has checked
    if proc.returncode not in ok_codes:
        raise RuntimeError(f"{tool[0]} exited {proc.returncode}: {(proc.stderr or proc.stdout)[-500:]}")
    return proc.stdout


@contextmanager
def _readable(app_dir: Path, raw: dict[str, bytes], sources: dict[str, bytes]):
    """The project as every analyser can read it: itself, or a copy when a file has an encoding some of them refuse."""
    changed = {rel: source for rel, source in sources.items() if source != raw[rel]}
    if not changed:
        yield app_dir
        return
    from fg.runner import staged
    with staged(app_dir) as copy:
        for rel, source in changed.items():
            (copy / rel).write_bytes(source)
        yield copy


def quality(app_dir: Path, uvx: str | None = shutil.which("uvx")) -> dict:
    if sandbox.active():  # the analysers run as the agent user, who cannot enter the run folder
        from fg.runner import staged
        with staged(Path(app_dir).resolve()) as local:
            return _quality(local, uvx)
    return _quality(Path(app_dir).resolve(), uvx)


def _quality(app_dir: Path, uvx: str | None) -> dict:
    raw = {p.relative_to(app_dir).as_posix(): p.read_bytes() for p in source_files(app_dir)}
    sources = {rel: plain(source) for rel, source in raw.items()}
    with _readable(app_dir, raw, sources) as readable:
        return _analyse(app_dir, readable, raw, sources, uvx)


def _analyse(app_dir: Path, readable: Path, raw: dict[str, bytes], sources: dict[str, bytes], uvx: str | None) -> dict:
    rels = list(raw)
    code = {rel: io.TextIOWrapper(io.BytesIO(source), encoding="utf-8", errors="replace").read()
            for rel, source in sources.items()}
    loc = sum(len(_code_lines(t)) for t in code.values())
    lengths = _functions(code)
    imports = {rel: cats for rel, t in code.items() if (cats := _imports(t))}
    dup = duplicated_lines(code)
    q: dict = {"files": len(rels), "loc": loc, "fn_count": len(lengths), "fn_len_p90": _p90(lengths),
               "fn_len_max": max(lengths, default=None), "dup_lines": dup, "dup_pct": round(100 * dup / loc, 2) if loc else 0.0,
               "imports": imports, "mixed_modules": sum(1 for c in imports.values() if len(c) == 2),
               "single_use_abstractions": single_use_abstractions(code),
               "unusable": _unusable(raw, len(lengths)), "reasons": {}}

    def measure(keys: list[str], fn) -> None:
        try:
            q.update(fn())
        except Exception as e:  # a missing or failing tool must not stop the other metrics
            for k in keys:
                q[k] = None
                q["reasons"][k] = str(e)

    def complexity():
        with tempfile.TemporaryDirectory(prefix="fg-radon-") as empty:  # radon obeys settings in the folder it starts in
            sandbox.give(Path(empty))
            data = json.loads(_run(uvx, [TOOLS["radon"], "cc", "-j", *(str(readable / rel) for rel in rels)],
                                   Path(empty)) or "{}")
        if refused := [f"{file.removeprefix(f'{readable}/')}: {found['error']}" for file, found in data.items()
                       if "error" in found]:
            raise RuntimeError(f"radon could not read {'; '.join(refused)}")
        cc = [b["complexity"] for blocks in data.values() for b in blocks
              if b.get("type") in ("function", "method")]
        return {"cc_avg": round(sum(cc) / len(cc), 2) if cc else 0.0, "cc_max": max(cc, default=0),
                "funcs_over_10": sum(c > 10 for c in cc)}

    def ruff():
        out = _run(uvx, [TOOLS["ruff"], "check", "--isolated", "--line-length", RUFF_LINE_LENGTH, "--select", RUFF_RULES, "--output-format", "json",
                         "--exit-zero", *rels], readable)
        return {"ruff_issues": len(json.loads(out or "[]"))}

    def mypy():
        venv_py = app_dir / ".fg-venv" / "bin" / "python"
        extra = ["--python-executable", str(venv_py)] if venv_py.exists() else []
        out = _run(uvx, [TOOLS["mypy"], "--config-file=", "--ignore-missing-imports", "--follow-imports=silent",
                         "--explicit-package-bases", "--no-error-summary", "--hide-error-context", "--no-color-output", *extra, *rels],
                   readable, (0, 1))
        return {"mypy_errors": sum(": error:" in line for line in out.splitlines())}

    def vulture():
        out = _run(uvx, [TOOLS["vulture"], "--config", os.devnull, "--min-confidence", "80", *rels], readable, (0, 1, 3))
        return {"dead_code": sum(1 for line in out.splitlines() if line.strip())}

    if not rels:
        q["reasons"]["files"] = "no Python source files found"
    measure(["cc_avg", "cc_max", "funcs_over_10"], complexity)
    measure(["ruff_issues"], ruff)
    measure(["mypy_errors"], mypy)
    measure(["dead_code"], vulture)
    return q
