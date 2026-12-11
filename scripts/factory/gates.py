"""Gate runner: decides, by script, whether a change is done.

Gates (from the design): 1 build, 2 existing tests, 3 new tests fail before / pass after,
4 lint + typecheck on changed lines. Gates 5-6 (app launch, Playwright) come later.

Exit codes follow Gas City checks: 0 pass, 1 fail (uses an attempt), 75 infrastructure problem.
On failure the summary goes to stderr (Gas City stores it in gc.attempt_log for the next attempt)
and the full detail to <workdir>/.factory/last-gate-failure.md.

Usage: python3 gates.py [--workdir PATH] [--attempt N]
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (EXIT_FAIL, EXIT_INFRA, EXIT_PASS, InfraError, factory_dir, git,  # noqa: E402
                    load_json, resolve_workdir, run, save_json, write_report)
from profiler import is_test_file, run_tests  # noqa: E402

MANIFESTS = re.compile(r"(^|/)(package\.json|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|requirements[^/]*\.txt|"
                       r"pyproject\.toml|setup\.py|setup\.cfg|go\.mod|go\.sum|Cargo\.toml|pom\.xml|build\.gradle(\.kts)?)$")
BUILD_ERROR = re.compile(r"ModuleNotFoundError|ImportError|SyntaxError|NameError|cannot find module|"
                         r"Cannot find module|is not exported|undefined: |cannot find symbol|"
                         r"unresolved import|error\[E\d+\]|compilation (error|failed)|TS\d{4}:", re.I)
FINDING = re.compile(r"^(?:\./)?(?P<path>[^\s:][^:\n]*?):(?P<line>\d+)(?::\d+)?[:\s]")
REPAIR_RERUNS = 2


def gate(gid: str, name: str, status: str, summary: str, **extra) -> dict:
    return {"id": gid, "name": name, "status": status, "summary": summary, **extra}


# --------------------------------------------------------------------------- change set

def changed_files(wd: Path, base: str) -> dict[str, str]:
    """{path: status} for everything that differs from the base commit, committed or not."""
    out: dict[str, str] = {}
    for line in git(wd, "diff", "--name-status", "--no-renames", base).splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            out[parts[-1]] = parts[0][0]
    for path in git(wd, "ls-files", "--others", "--exclude-standard").splitlines():
        out[path] = "A"
    return {p: s for p, s in out.items() if not p.startswith((".factory/", ".opencode/", ".beads/", ".gc/"))}


def changed_lines(wd: Path, base: str, files: dict[str, str]) -> dict[str, set[int] | None]:
    """{path: set of new line numbers}; None means the whole file is new."""
    result: dict[str, set[int] | None] = {}
    for path, status in files.items():
        if status == "D":
            continue
        if status == "A":
            result[path] = None
            continue
        lines: set[int] = set()
        for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", git(wd, "diff", "-U0", base, "--", path), re.M):
            start, count = int(m.group(1)), int(m.group(2) or "1")
            lines.update(range(start, start + count))
        result[path] = lines
    return result


# --------------------------------------------------------------------------- gates

def gate_install(wd: Path, prof: dict, files: dict) -> dict | None:
    install = prof["commands"].get("install")
    if not install or not any(MANIFESTS.search(p) for p in files):
        return None
    r = run(install["cmd"], wd, timeout=1200)
    if r["exit_code"] == 0:
        return gate("0", "Dependencies", "pass", "Manifests changed; reinstall succeeded.")
    return gate("0", "Dependencies", "fail", "Manifests changed and the install command failed.",
                cmd=r["cmd"], exit_code=r["exit_code"], output=r["output"])


def gate_build(wd: Path, prof: dict) -> dict:
    c = prof["commands"].get("build")
    if not c:
        return gate("1", "Build", "skip", "No build command for this stack.")
    r = run(c["cmd"], wd, timeout=900)
    if r["exit_code"] == 0:
        return gate("1", "Build", "pass", f"`{c['cmd']}` exited 0.")
    if c.get("proven") is False:
        return gate("1", "Build", "warn", "Build fails, but it also failed on the untouched repo (baseline failure).",
                    cmd=r["cmd"], exit_code=r["exit_code"], output=r["output"])
    return gate("1", "Build", "fail", f"`{c['cmd']}` exited {r['exit_code']}.",
                cmd=r["cmd"], exit_code=r["exit_code"], output=r["output"])


def gate_existing_tests(wd: Path, prof: dict) -> dict:
    c = prof["commands"].get("test")
    if not c:
        return gate("2", "Existing tests", "skip", "No test command.")
    base = prof["baseline"].get("test") or {}
    flaky = set(base.get("flaky_tests") or [])
    r = run_tests(wd, c["cmd"], 900)
    base_tests, cur = base.get("per_test"), r["tests"]

    if base_tests and cur is not None:
        def regressions(current):
            return sorted(t for t, s in base_tests.items()
                          if s == "pass" and t not in flaky and current.get(t) == "fail")
        regs = regressions(cur)
        for _ in range(REPAIR_RERUNS):
            if not regs:
                break
            rr = run_tests(wd, c["cmd"], 900)
            still = set(regressions(rr["tests"] or {}))
            regs = [t for t in regs if t in still]
        missing = sorted(t for t, s in base_tests.items() if s == "pass" and t not in cur)
        extra = {"missing_tests": missing} if missing else {}
        if regs:
            return gate("2", "Existing tests", "fail",
                        f"{len(regs)} test(s) that passed at baseline now fail.",
                        failing_tests=regs, cmd=r["cmd"], exit_code=r["exit_code"], output=r["output"], **extra)
        return gate("2", "Existing tests", "pass",
                    "Every test that passed at baseline still passes." + (" Some baseline tests are missing; see test integrity." if missing else ""), **extra)

    if base.get("suite_passed"):
        code = r["exit_code"]
        for _ in range(REPAIR_RERUNS):
            if code == 0:
                break
            r = run_tests(wd, c["cmd"], 900)
            code = r["exit_code"]
        if code == 0:
            return gate("2", "Existing tests", "pass", "The suite passes, as it did at baseline.")
        return gate("2", "Existing tests", "fail", f"The suite passed at baseline and now exits {code}.",
                    cmd=r["cmd"], exit_code=code, output=r["output"])
    return gate("2", "Existing tests", "warn",
                "The suite already failed at baseline and gives no per-test results, so regressions cannot be told apart.",
                cmd=r["cmd"], exit_code=r["exit_code"], output=r["output"])


def _symlink_deps(wd: Path, tree: Path, prof: dict) -> None:
    (tree / ".factory").mkdir(exist_ok=True)
    for stack in prof.get("stacks", []):
        for d in stack.get("dependency_dirs", []):
            src, dst = wd / d, tree / d
            if src.exists() and not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.symlink_to(src, target_is_directory=True)


def gate_new_tests(wd: Path, prof: dict, run_cfg: dict, files: dict) -> dict:
    rtype = run_cfg.get("request_type", "feature")
    if rtype == "refactor":
        return gate("3", "New tests", "skip", "Refactor: behaviour must not change, so no new tests are required.")
    new_tests = sorted(p for p, s in files.items() if s in "AM" and is_test_file(p))
    if not new_tests:
        return gate("3", "New tests", "fail",
                    "No test files were added or changed. Add tests that fail without this change and pass with it.")
    if prof.get("test_layout") == "inline":
        return gate("3", "New tests", "warn",
                    "Tests live inside source files here, so they cannot be run against the old code. Reviewer must judge them.",
                    new_test_files=new_tests)
    tf = prof["commands"].get("test_files") or prof["commands"].get("test")
    if not tf:
        return gate("3", "New tests", "fail", "Test files were added but there is no test command to run them.")
    files_arg = " ".join(shlex.quote(p) for p in new_tests)
    command = tf["cmd"].replace("{files}", files_arg)

    tree = factory_dir(wd) / "base-tree"
    if tree.exists():
        git(wd, "worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(tree, ignore_errors=True)
    git(wd, "worktree", "add", "--detach", "--force", str(tree), run_cfg["base_commit"])
    try:
        _symlink_deps(wd, tree, prof)
        for p in new_tests:
            (tree / p).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wd / p, tree / p)
        before = run(command, tree, timeout=900)
    finally:
        git(wd, "worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(tree, ignore_errors=True)

    if before["exit_code"] == 0:
        return gate("3", "New tests", "fail",
                    "The new tests pass on the old code, so they do not test this change.",
                    new_test_files=new_tests, cmd=command, output=before["output"])
    after = run(command, wd, timeout=900)
    if after["exit_code"] != 0:
        return gate("3", "New tests", "fail", "The new tests fail on the changed code.",
                    new_test_files=new_tests, cmd=command, exit_code=after["exit_code"], output=after["output"])
    if BUILD_ERROR.search(before["output"]):
        return gate("3", "New tests", "pass",
                    "Fail before (build or import error on the old code) and pass after. Reviewer must confirm they assert behaviour.",
                    new_test_files=new_tests, before_kind="build-error", review_flag=True)
    return gate("3", "New tests", "pass", "Fail before (assertion) and pass after.",
                new_test_files=new_tests, before_kind="assertion")


def gate_lint(wd: Path, prof: dict, lines: dict) -> dict:
    results, failed = [], []
    for name in ("lint", "typecheck"):
        c = prof["commands"].get(name)
        if not c:
            continue
        r = run(c["cmd"], wd, timeout=600)
        if r["exit_code"] == 0:
            results.append(f"{name}: clean")
            continue
        hits = []
        for raw in r["output"].splitlines():
            m = FINDING.match(raw.strip())
            if not m:
                continue
            path = m.group("path")
            if os.path.isabs(path):
                try:
                    path = str(Path(path).resolve().relative_to(wd))
                except ValueError:
                    continue
            if path in lines and (lines[path] is None or int(m.group("line")) in lines[path]):
                hits.append(raw.strip())
        if hits:
            failed.append({"tool": name, "cmd": c["cmd"], "findings": hits[:50]})
        elif c.get("baseline_exit", 1) == 0:
            failed.append({"tool": name, "cmd": c["cmd"], "findings": [],
                           "note": "clean at baseline, failing now, output not attributable to lines",
                           "output": r["output"]})
        else:
            results.append(f"{name}: only pre-existing findings")
    if not results and not failed:
        return gate("4", "Lint and typecheck", "skip", "No lint or typecheck command.")
    if failed:
        n = sum(len(f["findings"]) for f in failed)
        return gate("4", "Lint and typecheck", "fail", f"{n} finding(s) on lines this change touched.", problems=failed)
    return gate("4", "Lint and typecheck", "pass", "; ".join(results))


def test_integrity(files: dict, missing: list[str]) -> list[str]:
    edited = sorted(p for p, s in files.items() if s in "MD" and is_test_file(p))
    notes = [f"- `{p}` was {'deleted' if files[p] == 'D' else 'modified'}" for p in edited]
    notes += [f"- baseline test `{t}` no longer runs" for t in missing[:50]]
    return notes


# --------------------------------------------------------------------------- reporting

def render(attempt: int, gates: list[dict], passed: bool) -> str:
    icon = {"pass": "PASS", "fail": "FAIL", "skip": "skip", "warn": "warn"}
    lines = [f"# Gates, attempt {attempt}: {'PASSED' if passed else 'FAILED'}", "",
             "| # | Gate | Result | Summary |", "| --- | --- | --- | --- |"]
    lines += [f"| {g['id']} | {g['name']} | {icon[g['status']]} | {g['summary']} |" for g in gates]
    return "\n".join(lines) + "\n"


def failure_detail(attempt: int, gates: list[dict]) -> str:
    out = [f"# Gate failure, attempt {attempt}", "",
           "Fix these before anything else. Commands are run from the repo root.", ""]
    for g in gates:
        if g["status"] != "fail":
            continue
        out += [f"## Gate {g['id']}: {g['name']}", "", g["summary"], ""]
        if g.get("cmd"):
            out += [f"Command: `{g['cmd']}` (exit {g.get('exit_code', '?')})", ""]
        for key in ("failing_tests", "new_test_files"):
            if g.get(key):
                out += [f"{key.replace('_', ' ').capitalize()}:"] + [f"- `{t}`" for t in g[key][:30]] + [""]
        for prob in g.get("problems", []):
            out += [f"`{prob['cmd']}`:"] + [f"- {f}" for f in prob["findings"]] + [""]
            if prob.get("output"):
                out += ["```", prob["output"][-3000:], "```", ""]
        if g.get("output"):
            out += ["Output (tail):", "```", g["output"][-4000:], "```", ""]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workdir")
    ap.add_argument("--attempt", type=int)
    ap.add_argument("--label", help="record as gates/<label>.json instead of a numbered implement attempt")
    args = ap.parse_args()
    try:
        wd = resolve_workdir(args.workdir)
        fdir = factory_dir(wd)
        prof = load_json(fdir / "profile.json")
        run_cfg = load_json(fdir / "run.json")
        if not prof or not run_cfg:
            raise InfraError(f"missing profile.json or run.json in {fdir}")
        files = changed_files(wd, run_cfg["base_commit"])
        lines = changed_lines(wd, run_cfg["base_commit"], files)
    except InfraError as exc:
        print(f"gates: infrastructure problem: {exc}", file=sys.stderr)
        return EXIT_INFRA

    previous = sorted((fdir / "gates").glob("attempt-*.json")) if (fdir / "gates").exists() else []
    attempt = args.attempt or int(os.environ.get("GC_ITERATION") or os.environ.get("GC_ATTEMPT") or len(previous) + 1)

    gates: list[dict] = []
    try:
        if (g := gate_install(wd, prof, files)):
            gates.append(g)
        if not any(g["status"] == "fail" for g in gates):
            gates.append(gate_build(wd, prof))
            gates.append(gate_existing_tests(wd, prof))
            gates.append(gate_new_tests(wd, prof, run_cfg, files))
            gates.append(gate_lint(wd, prof, lines))
    except InfraError as exc:
        print(f"gates: infrastructure problem: {exc}", file=sys.stderr)
        return EXIT_INFRA

    missing = next((g.get("missing_tests", []) for g in gates if g["id"] == "2"), [])
    integrity = test_integrity(files, missing)
    if integrity:
        (fdir / "test-changes.md").write_text(
            "# Changes to existing tests\n\nThe reviewer must see a justification for each of these.\n\n"
            + "\n".join(integrity) + "\n")

    passed = not any(g["status"] == "fail" for g in gates)
    result = {"attempt": attempt, "passed": passed, "gates": gates, "changed_files": files,
              "test_integrity": integrity}
    name = args.label or f"attempt-{attempt}"
    if args.label:
        result["label"] = args.label
    save_json(fdir / "gates" / f"{name}.json", result)
    save_json(fdir / "gates" / "latest.json", result)
    report = render(attempt, gates, passed).replace(f"attempt {attempt}", args.label) if args.label else render(attempt, gates, passed)
    write_report(wd, f"{name}-gates.md", report)
    print(report)

    last = fdir / "last-gate-failure.md"
    if passed:
        if last.exists():
            last.unlink()
        return EXIT_PASS
    last.write_text(failure_detail(attempt, gates))
    for g in gates:
        if g["status"] == "fail":
            print(f"GATE {g['id']} {g['name']} FAILED: {g['summary']}", file=sys.stderr)
    print(f"Full detail: {last}", file=sys.stderr)
    return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
