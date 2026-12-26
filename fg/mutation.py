"""Mutation score of the agent's OWN tests: small AST mutations of its source, run with its test suite.

Built in (not mutmut) so it works on any project layout and runs inside the app's own venv.
"""
from __future__ import annotations

import ast
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from fg import sandbox
from fg.quality import source_files
from fg.runner import VENV, _uv, ensure_venv, safe_env, staged
from fg.source import loads, parse, plain

SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
        ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
        ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult, ast.Mod: ast.FloorDiv,
        ast.And: ast.Or, ast.Or: ast.And}
MAX_MUTANTS = 80
MAX_UNMEASURED = 0.05  # share of mutants that may go unmeasured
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
        if (tree := parse(text)) is None:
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


class TestsTimedOut(Exception):
    """The tests did not finish in time: the mutant may hang, or the machine may be slow."""


def _pytest(python: Path, cwd: Path, timeout_s: float) -> list[str]:
    """What failed; empty when the tests pass."""
    try:
        run = subprocess.run([str(python), "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider"], cwd=cwd,
                             capture_output=True, text=True, errors="replace", timeout=timeout_s, env=_test_env(),
                             **sandbox.as_agent())
    except subprocess.TimeoutExpired:
        raise TestsTimedOut(f"the tests did not finish in {timeout_s:.0f} seconds") from None
    if run.returncode == 0:
        return []
    unloadable = run.returncode in (2, 4) and any(
        s in run.stdout + run.stderr for s in ("during collection", "error during", "errors during", "while loading conftest"))
    if run.returncode != 1 and not unloadable:
        raise TestsCrashed(f"pytest exited {run.returncode}")
    return [line for line in run.stdout.splitlines() if line.startswith(("FAILED", "ERROR"))][:5] or [
        f"pytest exited {run.returncode}"]


def mutant_limit(baseline_s: float, timeout_s: float, mutants: int, workers: int) -> float:
    """Seconds for one mutant's test run: far more than the unchanged code needed."""
    return max(30.0, 10 * baseline_s, timeout_s / max(1, mutants) * workers)


def _caught(python: Path, copy: Path, limit_s: float, file: str, mutated: bytes, original: bytes) -> bool | None:
    """Whether the tests notice a mutant; None if two runs showed nothing either way. A mutant that hangs twice is
    noticed only if the original code still finishes under the same limit: otherwise the machine is slow, not the mutant."""
    try:
        _replace(copy, file, mutated)
        timeouts = 0
        for _ in range(2):
            try:
                return bool(_pytest(python, copy, limit_s))
            except TestsCrashed:
                pass
            except TestsTimedOut:
                timeouts += 1
        if timeouts < 2:
            return None
        _replace(copy, file, original)
        try:
            return None if _pytest(python, copy, limit_s) else True
        except (TestsCrashed, TestsTimedOut):
            return None
    finally:
        _replace(copy, file, original)


def _replace(app_dir: Path, name: str, source: bytes) -> None:
    """Write a source file. The tests may have put a link in its place, so nothing is ever written through one."""
    target = app_dir / name
    if not target.parent.resolve().is_relative_to(app_dir.resolve()):
        raise RuntimeError(f"{name} now leads outside the project")
    fd, new = tempfile.mkstemp(dir=target.parent)
    with open(fd, "wb") as f:
        f.write(source)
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
    # As bytes, because Python also loads other encodings. A file it cannot load has nothing to mutate.
    original = {p.relative_to(app_dir).as_posix(): p.read_bytes() for p in source_files(app_dir)}
    code = {name: plain(source).decode() for name, source in original.items() if loads(source)}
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
        started = time.monotonic()
        try:
            failures = _pytest(python, copies[0], timeout_s)
        except (TestsCrashed, TestsTimedOut) as e:
            failures = [str(e)]
        if failures:
            result["reason"] = "the workspace's own tests fail before mutation"
            result["failed_tests"] = failures
            return result
        limit = mutant_limit(time.monotonic() - started, timeout_s, len(chosen), workers)

        def run(w: int) -> list[tuple[Candidate, bool | None]]:
            done = []
            for c in chosen[w::workers]:
                mutated = mutate_source(code[c.file], c.index).encode()
                done.append((c, _caught(python, copies[w], limit, c.file, mutated, original[c.file])))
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
    if len(crashed) > MAX_UNMEASURED * len(outcomes):
        result["score"] = None
        result["reason"] = f"the test process crashed or ran out of time on {len(crashed)} of {len(outcomes)} mutants"
    elif not result["total"]:
        result["reason"] = "no mutable code found"
    return result
