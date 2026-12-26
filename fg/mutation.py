"""Mutation score of the agent's OWN tests: small AST mutations of its source, run with its test suite.

Built in (not mutmut) so it works on any project layout and runs inside the app's own venv.
"""
from __future__ import annotations

import ast
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from fg import sandbox
from fg.quality import source_files
from fg.runner import VENV, _uv, ensure_venv, safe_env, staged

SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
        ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
        ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult, ast.Mod: ast.FloorDiv,
        ast.And: ast.Or, ast.Or: ast.And}
MAX_MUTANTS = 80
MAX_CRASHED = 0.05  # share of mutants that may go unmeasured
TEST_DEPS = ["pytest", "httpx"]


@dataclass(frozen=True)
class Candidate:
    file: str
    index: int  # n-th mutable node in the file, in ast.walk order
    kind: str
    line: int
    where: str  # file:function


def _mutable(node: ast.AST) -> str | None:
    if isinstance(node, ast.Compare) and type(node.ops[0]) in SWAP:
        return "compare"
    if isinstance(node, ast.BinOp) and type(node.op) in SWAP:
        return "binop"
    if isinstance(node, ast.BoolOp):
        return "boolop"
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return "number"
    if isinstance(node, ast.Constant) and type(node.value) is bool:
        return "bool"
    return None


def _functions(tree: ast.AST) -> dict[int, str]:
    owner = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for line in range(fn.lineno, fn.end_lineno + 1):
                owner[line] = fn.name  # inner functions are walked later and win
    return owner


def candidates(code: dict[str, str]) -> list[Candidate]:
    out = []
    for path, text in sorted(code.items()):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        owner = _functions(tree)
        i = 0
        for node in ast.walk(tree):
            kind = _mutable(node)
            if kind is None:
                continue
            line = node.lineno
            if line in owner:  # module-level constants and annotations are not behaviour under test
                out.append(Candidate(path, i, kind, line, f"{path}:{owner[line]}"))
            i += 1
    return out


def _flip(node: ast.AST) -> ast.AST:
    if isinstance(node, ast.Compare):
        node.ops[0] = SWAP[type(node.ops[0])]()
    elif isinstance(node, ast.BinOp):
        node.op = SWAP[type(node.op)]()
    elif isinstance(node, ast.BoolOp):
        node.op = SWAP[type(node.op)]()
    elif type(node.value) is bool:
        node.value = not node.value
    else:
        node.value = node.value + 1
    return node


def mutate_source(text: str, index: int) -> str:
    """Flip the index-th mutable node, counted in ast.walk order exactly as candidates() counts."""
    tree = ast.parse(text)
    target = [n for n in ast.walk(tree) if _mutable(n) is not None][index]
    _flip(target)
    return ast.unparse(tree)


def _sample(cands: list[Candidate], limit: int) -> list[Candidate]:
    if len(cands) <= limit:
        return cands
    step = len(cands) / limit
    return [cands[int(k * step)] for k in range(limit)]


def _has_tests(app_dir: Path) -> bool:
    return any(p for p in app_dir.rglob("*.py") if VENV not in p.parts and
               (p.name.startswith("test_") or p.name.endswith("_test.py")))


def _test_env() -> dict:
    """No bytecode files: mutants replace the same file within a second, and Python would run the previous
    mutant's cached bytecode when size and timestamp match, giving a different score each time."""
    return safe_env({"PYTHONDONTWRITEBYTECODE": "1"})


class TestsCrashed(Exception):
    """The test process died (out of memory, say) without saying what failed."""


def _pytest(python: Path, cwd: Path, timeout_s: float) -> list[str]:
    """What failed; empty when the tests pass."""
    try:
        run = subprocess.run([str(python), "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider"], cwd=cwd,
                             capture_output=True, text=True, errors="replace", timeout=timeout_s, env=_test_env(),
                             **sandbox.as_agent())
    except subprocess.TimeoutExpired:
        return ["timed out"]
    if run.returncode == 0:
        return []
    unloadable = run.returncode in (2, 4) and any(
        s in run.stdout + run.stderr for s in ("during collection", "error during", "errors during", "while loading conftest"))
    if run.returncode != 1 and not unloadable:
        raise TestsCrashed(f"pytest exited {run.returncode}")
    return [line for line in run.stdout.splitlines() if line.startswith(("FAILED", "ERROR"))][:5] or [
        f"pytest exited {run.returncode}"]


def _caught(python: Path, cwd: Path, timeout_s: float) -> bool | None:
    """Whether the tests notice a mutant; None if their process crashed twice, which shows nothing either way."""
    for _ in range(2):
        try:
            return bool(_pytest(python, cwd, timeout_s))
        except TestsCrashed:
            pass
    return None


def _replace(app_dir: Path, name: str, text: str) -> None:
    """Write a source file. The tests may have put a link in its place, so nothing is ever written through one."""
    target = app_dir / name
    if not target.parent.resolve().is_relative_to(app_dir.resolve()):
        raise RuntimeError(f"{name} now leads outside the project")
    fd, new = tempfile.mkstemp(dir=target.parent)
    with open(fd, "w") as f:
        f.write(text)
    Path(new).chmod(0o644)
    sandbox.give(Path(new))
    Path(new).replace(target)


def mutation(app_dir: Path, timeout_s: float = 900, max_mutants: int = MAX_MUTANTS, workers: int = 4) -> dict:
    app_dir = Path(app_dir).resolve()
    result = {"killed": 0, "survived": 0, "total": 0, "score": None, "reason": None, "survivors": []}
    if not _has_tests(app_dir):
        result["reason"] = "no tests found in the workspace"
        return result
    with staged(app_dir) as local:  # never the bind-mounted dir: see staged()
        return _mutation(local, result, timeout_s, max_mutants, workers)


def _mutation(app_dir: Path, result: dict, timeout_s: float, max_mutants: int, workers: int) -> dict:
    python = ensure_venv(app_dir) / "bin" / "python"
    _uv("pip", "install", "--quiet", "--python", str(python), *TEST_DEPS)
    code = {p.relative_to(app_dir).as_posix(): p.read_text() for p in source_files(app_dir)}
    chosen = _sample(candidates(code), max_mutants)
    tmp = Path(tempfile.mkdtemp(prefix="fg-mutation-"))
    try:
        copies = []
        for w in range(workers):
            copy = tmp / f"w{w}"
            shutil.copytree(app_dir, copy, symlinks=True, ignore=shutil.ignore_patterns(VENV, "__pycache__", ".git"))
            if (copy / "run.sh").is_file():
                (copy / "run.sh").chmod(0o755)  # an older kit lost this bit, and tests start the server
            copies.append(copy)
        sandbox.give(tmp)
        try:
            failures = _pytest(python, copies[0], timeout_s)
        except TestsCrashed as e:
            failures = [str(e)]
        if failures:
            result["reason"] = "the workspace's own tests fail before mutation"
            result["failed_tests"] = failures
            return result
        per_mutant = max(30.0, timeout_s / max(1, len(chosen)) * workers)

        def run(w: int) -> list[tuple[Candidate, bool | None]]:
            done = []
            for c in chosen[w::workers]:
                _replace(copies[w], c.file, mutate_source(code[c.file], c.index))
                done.append((c, _caught(python, copies[w], per_mutant)))
                _replace(copies[w], c.file, code[c.file])
            return done

        with ThreadPoolExecutor(workers) as pool:
            outcomes = [o for part in pool.map(run, range(workers)) for o in part]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return _tally(result, outcomes)


def _tally(result: dict, outcomes: list[tuple[Candidate, bool | None]]) -> dict:
    def places(wanted):
        return [{"where": c.where, "line": c.line, "kind": c.kind} for c, k in outcomes if k is wanted]
    crashed = places(None)
    result["total"] = len(outcomes) - len(crashed)
    result["killed"] = sum(k is True for _, k in outcomes)
    result["survived"] = result["total"] - result["killed"]
    result["survivors"] = places(False)
    result["score"] = round(100 * result["killed"] / result["total"], 1) if result["total"] else None
    if crashed:
        result["unmeasured"] = crashed
    if len(crashed) > MAX_CRASHED * len(outcomes):
        result["score"] = None
        result["reason"] = f"the test process crashed on {len(crashed)} of {len(outcomes)} mutants"
    elif not result["total"]:
        result["reason"] = "no mutable code found"
    return result
