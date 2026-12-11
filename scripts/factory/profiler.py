"""Stack profiler: find how to install, build, test, lint and run a project, and prove it.

Writes <workdir>/.factory/profile.json and reports/analyze.md.

Usage:
  python3 profiler.py --workdir PATH [--no-prove] [--test-runs 3]
  python3 profiler.py --workdir PATH --refresh-tests   # after the QA agent adds a framework
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (EXIT_FAIL, EXIT_INFRA, EXIT_PASS, InfraError, factory_dir,  # noqa: E402
                    load_json, run, save_json, write_report)

JUNIT = ".factory/junit.xml"
VENV_PY = ".factory/venv/bin/python"

TEST_FILE_PATTERNS = [
    r"(^|/)test_[^/]+\.py$", r"(^|/)[^/]+_test\.py$", r"(^|/)tests?/.+\.py$",
    r"\.(test|spec)\.[cm]?[jt]sx?$", r"(^|/)__tests__/",
    r"_test\.go$",
    r"(^|/)src/test/", r"Tests?\.(java|kt)$",
    r"(^|/)tests/.+\.rs$",
    r"(^|/)spec/.+_spec\.rb$", r"(^|/)test/.+_test\.rb$",
]

UI_DEPS = {"react", "react-dom", "vue", "svelte", "next", "nuxt", "@angular/core", "solid-js", "preact"}
SKIP_DIRS = {".git", "node_modules", ".factory", "venv", ".venv", "target", "build", "dist", "vendor", "__pycache__"}


def is_test_file(path: str) -> bool:
    return any(re.search(p, path) for p in TEST_FILE_PATTERNS)


def list_files(root: Path, limit: int = 20000) -> list[str]:
    out = []
    for p in root.rglob("*"):
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        if p.is_file():
            out.append(str(p.relative_to(root)))
            if len(out) >= limit:
                break
    return out


def cmd(command: str, source: str) -> dict:
    return {"cmd": command, "source": source}


# --------------------------------------------------------------------------- detectors

def detect_node(root: Path, files: list[str]) -> dict | None:
    pkg_path = root / "package.json"
    if not pkg_path.exists():
        return None
    pkg = load_json(pkg_path, {}) or {}
    scripts = pkg.get("scripts") or {}
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    if (root / "pnpm-lock.yaml").exists():
        pm, install = "pnpm", "pnpm install --frozen-lockfile"
    elif (root / "yarn.lock").exists():
        pm, install = "yarn", "yarn install --frozen-lockfile"
    elif (root / "bun.lockb").exists() or (root / "bun.lock").exists():
        pm, install = "bun", "bun install"
    elif (root / "package-lock.json").exists():
        pm, install = "npm", "npm ci"
    else:
        pm, install = "npm", "npm install"
    runner = "npm run" if pm == "npm" else pm

    def script(*names):
        for n in names:
            if n in scripts:
                return n
        return None

    c: dict = {"install": cmd(install, "lockfile")}
    if (s := script("build")):
        c["build"] = cmd(f"{runner} {s}", "package.json scripts")
    test_script = scripts.get("test", "")
    if test_script and "no test specified" not in test_script:
        c["test"] = cmd(f"{runner} test", "package.json scripts")
        if "vitest" in test_script or "vitest" in deps:
            c["test_files"] = cmd("npx vitest run {files}", "vitest")
        elif "jest" in test_script or "jest" in deps:
            c["test_files"] = cmd("npx jest {files}", "jest")
    if (s := script("lint")):
        c["lint"] = cmd(f"{runner} {s}", "package.json scripts")
    if (s := script("typecheck", "type-check", "tsc", "check-types")):
        c["typecheck"] = cmd(f"{runner} {s}", "package.json scripts")
    elif (root / "tsconfig.json").exists():
        c["typecheck"] = cmd("npx tsc --noEmit", "tsconfig.json")
    if (s := script("start", "dev", "serve", "preview")):
        c["start"] = cmd(f"{runner} {s}", "package.json scripts")
    return {
        "language": "typescript" if (root / "tsconfig.json").exists() else "javascript",
        "package_manager": pm,
        "frameworks": sorted(d for d in deps if d in UI_DEPS or d in {"express", "fastify", "koa", "nestjs", "@nestjs/core", "vitest", "jest", "mocha", "playwright", "@playwright/test"}),
        "has_ui": bool(UI_DEPS & set(deps)),
        "commands": c,
        "dependency_dirs": ["node_modules"],
    }


def detect_python(root: Path, files: list[str]) -> dict | None:
    markers = ["pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile"]
    if not any((root / m).exists() for m in markers) and not any(f.endswith(".py") for f in files[:2000]):
        return None
    pyproject = (root / "pyproject.toml").read_text(errors="replace") if (root / "pyproject.toml").exists() else ""
    reqs = sorted(f for f in files if re.match(r"^requirements[^/]*\.txt$", f))
    req_text = " ".join((root / r).read_text(errors="replace") for r in reqs)
    setup_cfg = (root / "setup.cfg").read_text(errors="replace") if (root / "setup.cfg").exists() else ""
    all_text = (pyproject + req_text + setup_cfg).lower()

    steps = ["python3 -m venv .factory/venv", f"{VENV_PY} -m pip install -q --upgrade pip"]
    for r in reqs:
        steps.append(f"{VENV_PY} -m pip install -q -r {r}")
    if (root / "pyproject.toml").exists() or (root / "setup.py").exists():
        steps.append(f"({VENV_PY} -m pip install -q -e '.[dev,test]' || {VENV_PY} -m pip install -q -e .)")
    has_pytest = "pytest" in all_text or (root / "pytest.ini").exists() or (root / "conftest.py").exists()
    test_files = [f for f in files if f.endswith(".py") and is_test_file(f)]
    if has_pytest or test_files:
        steps.append(f"{VENV_PY} -m pip install -q pytest")
    c: dict = {"install": cmd(" && ".join(steps), "manifests")}
    if has_pytest or test_files:
        c["test"] = cmd(f"{VENV_PY} -m pytest -q -p no:cacheprovider --junitxml={JUNIT}", "pytest")
        c["test_files"] = cmd(f"{VENV_PY} -m pytest -q -p no:cacheprovider {{files}}", "pytest")
    if "ruff" in all_text or (root / "ruff.toml").exists() or (root / ".ruff.toml").exists():
        c["lint"] = cmd(f"{VENV_PY} -m pip install -q ruff && {VENV_PY} -m ruff check --output-format=concise .", "ruff config")
    elif "flake8" in all_text or (root / ".flake8").exists():
        c["lint"] = cmd(f"{VENV_PY} -m pip install -q flake8 && {VENV_PY} -m flake8 .", "flake8 config")
    if "mypy" in all_text or (root / "mypy.ini").exists():
        c["typecheck"] = cmd(f"{VENV_PY} -m pip install -q mypy && {VENV_PY} -m mypy .", "mypy config")
    frameworks = sorted(f for f in ["django", "flask", "fastapi", "pytest", "streamlit"] if f in all_text)
    if "fastapi" in frameworks:
        c["start"] = cmd(f"{VENV_PY} -m uvicorn main:app --port 8000", "fastapi guess")
    elif "django" in frameworks and (root / "manage.py").exists():
        c["start"] = cmd(f"{VENV_PY} manage.py runserver 8000", "manage.py")
    return {
        "language": "python",
        "package_manager": "pip",
        "frameworks": frameworks,
        "has_ui": "django" in frameworks or "streamlit" in frameworks,
        "commands": c,
        "dependency_dirs": [".factory/venv"],
    }


def detect_go(root: Path, files: list[str]) -> dict | None:
    if not (root / "go.mod").exists():
        return None
    return {
        "language": "go", "package_manager": "go modules", "frameworks": [], "has_ui": False,
        "commands": {
            "install": cmd("go mod download", "go.mod"),
            "build": cmd("go build ./...", "go.mod"),
            "test": cmd("go test ./...", "go.mod"),
            "lint": cmd("go vet ./...", "go toolchain"),
        },
        "dependency_dirs": [],
    }


def detect_rust(root: Path, files: list[str]) -> dict | None:
    if not (root / "Cargo.toml").exists():
        return None
    return {
        "language": "rust", "package_manager": "cargo", "frameworks": [], "has_ui": False,
        "commands": {
            "install": cmd("cargo fetch", "Cargo.toml"),
            "build": cmd("cargo build --quiet", "Cargo.toml"),
            "test": cmd("cargo test --quiet", "Cargo.toml"),
            "lint": cmd("cargo clippy --quiet", "cargo toolchain"),
        },
        "dependency_dirs": [],
        "test_layout": "inline",  # unit tests usually live inside source files
    }


def detect_java(root: Path, files: list[str]) -> dict | None:
    if (root / "pom.xml").exists():
        mvn = "./mvnw" if (root / "mvnw").exists() else "mvn"
        c = {"install": cmd(f"{mvn} -q -B dependency:resolve", "pom.xml"),
             "build": cmd(f"{mvn} -q -B -DskipTests compile", "pom.xml"),
             "test": cmd(f"{mvn} -q -B test", "pom.xml")}
        return {"language": "java", "package_manager": "maven", "frameworks": [], "has_ui": False,
                "commands": c, "dependency_dirs": []}
    gradle = next((g for g in ["build.gradle", "build.gradle.kts"] if (root / g).exists()), None)
    if gradle:
        gw = "./gradlew" if (root / "gradlew").exists() else "gradle"
        c = {"build": cmd(f"{gw} -q assemble", gradle), "test": cmd(f"{gw} -q test", gradle)}
        return {"language": "java/kotlin", "package_manager": "gradle", "frameworks": [], "has_ui": False,
                "commands": c, "dependency_dirs": []}
    return None


def detect_make(root: Path, files: list[str]) -> dict | None:
    mk = root / "Makefile"
    if not mk.exists():
        return None
    targets = set(re.findall(r"^([A-Za-z0-9_.-]+):", mk.read_text(errors="replace"), re.M))
    c = {k: cmd(f"make {k}", "Makefile") for k in ["build", "test", "lint"] if k in targets}
    if "install" in targets:
        c["install"] = cmd("make install", "Makefile")
    if not c:
        return None
    return {"language": "unknown (Makefile)", "package_manager": "make", "frameworks": [], "has_ui": False,
            "commands": c, "dependency_dirs": []}


DETECTORS = [detect_node, detect_python, detect_go, detect_rust, detect_java, detect_make]


# --------------------------------------------------------------------------- tests

def parse_junit(path: Path) -> dict[str, str] | None:
    """Return {test_id: 'pass'|'fail'|'skip'} from a JUnit XML file, or None."""
    if not path.exists():
        return None
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return None
    results = {}
    for case in root.iter("testcase"):
        tid = f"{case.get('classname', '')}::{case.get('name', '')}"
        if case.find("failure") is not None or case.find("error") is not None:
            results[tid] = "fail"
        elif case.find("skipped") is not None:
            results[tid] = "skip"
        else:
            results[tid] = "pass"
    return results


def run_tests(root: Path, test_cmd: str, timeout: int) -> dict:
    junit = root / JUNIT
    if junit.exists():
        junit.unlink()
    result = run(test_cmd, root, timeout=timeout)
    result["tests"] = parse_junit(junit)
    return result


def test_baseline(root: Path, test_cmd: str, runs: int, timeout: int) -> dict:
    attempts = [run_tests(root, test_cmd, timeout) for _ in range(runs)]
    codes = [a["exit_code"] for a in attempts]
    per_test = [a["tests"] for a in attempts if a["tests"] is not None]
    baseline = {
        "suite_passed": codes[0] == 0,
        "suite_flaky": len(set(c == 0 for c in codes)) > 1,
        "exit_codes": codes,
        "per_test": None,
        "flaky_tests": [],
        "output": attempts[0]["output"],
    }
    if per_test:
        merged, flaky = {}, set()
        for t in per_test:
            for tid, status in t.items():
                if tid in merged and merged[tid] != status:
                    flaky.add(tid)
                merged.setdefault(tid, status)
        baseline["per_test"] = merged
        baseline["flaky_tests"] = sorted(flaky)
    return baseline


# --------------------------------------------------------------------------- main

def profile(root: Path, prove: bool, test_runs: int) -> dict:
    files = list_files(root)
    stacks = [s for s in (d(root, files) for d in DETECTORS) if s]
    test_files = sorted(f for f in files if is_test_file(f))
    prof = {
        "workdir": str(root),
        "stacks": stacks,
        "primary": stacks[0] if stacks else None,
        "test_files": test_files[:500],
        "test_layout": (stacks[0].get("test_layout") if stacks else None) or "separate",
        "has_tests": False,
        "has_ui": any(s.get("has_ui") for s in stacks),
        "commands": {},
        "baseline": {},
        "notes": [],
    }
    if not stacks:
        prof["notes"].append("No known stack detected. The run cannot be gated and should halt.")
        return prof

    commands = dict(stacks[0]["commands"])
    for extra in stacks[1:]:  # e.g. a Python API plus a Node frontend in one repo
        for k, v in extra["commands"].items():
            commands.setdefault(k, v)
    prof["commands"] = commands

    if not prove:
        prof["has_tests"] = "test" in commands and bool(test_files)
        return prof

    timeouts = {"install": 1200, "build": 900, "test": 900, "lint": 600, "typecheck": 600}
    for name in ["install", "build", "lint", "typecheck"]:
        if name not in commands:
            continue
        r = run(commands[name]["cmd"], root, timeout=timeouts[name])
        commands[name].update(proven=r["exit_code"] == 0, baseline_exit=r["exit_code"], seconds=r["seconds"])
        prof["baseline"][name] = {"exit_code": r["exit_code"], "output": r["output"]}
        if name == "install" and r["exit_code"] != 0:
            prof["notes"].append("Install failed on the untouched repo; later commands may fail for that reason.")

    if "test" in commands:
        tb = test_baseline(root, commands["test"]["cmd"], test_runs, timeouts["test"])
        commands["test"].update(proven=tb["suite_passed"], baseline_exit=tb["exit_codes"][0])
        prof["baseline"]["test"] = tb
        ran_any = bool(tb["per_test"]) or tb["suite_passed"] or bool(test_files)
        prof["has_tests"] = ran_any and not re.search(r"no tests (ran|found)|collected 0 items", tb["output"], re.I)
        if tb["suite_flaky"]:
            prof["notes"].append("The test suite is flaky at baseline (mixed pass and fail across runs).")
    else:
        prof["notes"].append("No test command found. The QA agent must set up a test framework.")

    if "build" not in commands and "test" not in commands:
        prof["notes"].append("Neither a build nor a test command was found: nothing to gate.")
    return prof


def render_report(prof: dict) -> str:
    lines = ["# Stage report: Analyze stack", ""]
    p = prof.get("primary")
    if not p:
        lines += ["**No stack detected.**", ""] + [f"- {n}" for n in prof["notes"]]
        return "\n".join(lines) + "\n"
    lines += [f"- Language: {p['language']}", f"- Package manager: {p['package_manager']}",
              f"- Frameworks: {', '.join(p['frameworks']) or 'none detected'}",
              f"- Has UI: {prof['has_ui']}", f"- Has tests: {prof['has_tests']}",
              f"- Test layout: {prof['test_layout']}", "", "| Command | How | Proven on baseline |",
              "| --- | --- | --- |"]
    for name, c in prof["commands"].items():
        proven = {True: "yes", False: "**no (baseline failure)**", None: "not run"}[c.get("proven")]
        lines.append(f"| {name} | `{c['cmd']}` | {proven} |")
    tb = prof["baseline"].get("test")
    if tb:
        lines += ["", f"Test runs at baseline: exit codes {tb['exit_codes']}."]
        if tb.get("per_test"):
            counts = {s: list(tb["per_test"].values()).count(s) for s in ("pass", "fail", "skip")}
            lines.append(f"Per-test results: {counts['pass']} pass, {counts['fail']} fail, {counts['skip']} skip.")
        if tb.get("flaky_tests"):
            lines.append("Flaky tests: " + ", ".join(f"`{t}`" for t in tb["flaky_tests"]))
    if prof["notes"]:
        lines += ["", "Notes:"] + [f"- {n}" for n in prof["notes"]]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--no-prove", action="store_true", help="detect only; do not run commands")
    ap.add_argument("--test-runs", type=int, default=3)
    ap.add_argument("--refresh-tests", action="store_true",
                    help="re-detect and re-prove after a test framework was added; exit 1 if tests still do not run")
    args = ap.parse_args()
    root = Path(args.workdir).resolve()
    if not root.is_dir():
        print(f"profile: workdir {root} does not exist", file=sys.stderr)
        return EXIT_INFRA
    try:
        prof = profile(root, prove=not args.no_prove, test_runs=args.test_runs)
    except InfraError as exc:
        print(f"profile: {exc}", file=sys.stderr)
        return EXIT_INFRA
    save_json(factory_dir(root) / "profile.json", prof)
    report = render_report(prof)
    write_report(root, "analyze.md", report)
    print(report)
    if args.refresh_tests:
        tb = prof["baseline"].get("test") or {}
        if not (prof["has_tests"] and tb.get("suite_passed")):
            print("bootstrap check: the test command is missing or does not pass on the current code.\n"
                  + (tb.get("output", "")[-3000:] if tb else "no test command detected"), file=sys.stderr)
            return EXIT_FAIL
    return EXIT_PASS


if __name__ == "__main__":
    sys.exit(main())
