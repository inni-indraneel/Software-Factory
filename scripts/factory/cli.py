"""factory: the one interactive entry point of the software factory.

  factory run SOURCE "REQUEST"   SOURCE is a zip, a directory, a git URL, or "new"
  factory status RUN_ID
  factory report RUN_ID
  factory gates RUN_ID           run the gates by hand (no model needed)
  factory profile PATH           profile any directory (no model needed)
  factory list
  factory ui [--port 8380]       dashboard of all runs

Intake asks its questions once, then everything after it runs without a human.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import factory_dir, git, load_json, save_json, write_report  # noqa: E402

HERE = Path(__file__).resolve().parent
CITY = HERE.parent.parent
RUNS = CITY / "runs"
CONFIG = CITY / "factory.json"
REQUEST_TYPES = ["feature", "bugfix", "refactor", "poc", "new-project"]
DEFAULT_CONFIG = {
    "git_name": "Software Factory",
    "git_email": "factory@localhost",
    "max_attempts": 5,
    "default_developer": "backend",
}


def config() -> dict:
    return {**DEFAULT_CONFIG, **(load_json(CONFIG, {}) or {})}


def guess_type(request: str, source: str) -> str:
    r = request.lower()
    if source == "new":
        return "new-project"
    if re.search(r"\b(bug|fix|broken|crash|error|regression|fails?)\b", r):
        return "bugfix"
    if re.search(r"\b(refactor|clean ?up|restructure|rename|extract)\b", r):
        return "refactor"
    if re.search(r"\b(poc|proof of concept|prototype|spike)\b", r):
        return "poc"
    return "feature"


def ask(question: str, default: str, interactive: bool) -> str:
    if not interactive:
        return default
    answer = input(f"{question} [{default}]: ").strip()
    return answer or default


def safe_unzip(zpath: Path, dest: Path) -> None:
    with zipfile.ZipFile(zpath) as z:
        for member in z.infolist():
            target = (dest / member.filename).resolve()
            if not str(target).startswith(str(dest.resolve())):
                raise SystemExit(f"refusing zip entry outside the workspace: {member.filename}")
        z.extractall(dest)
    entries = [p for p in dest.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():  # zip with a single top folder
        inner = entries[0]
        for p in inner.iterdir():
            shutil.move(str(p), dest / p.name)
        inner.rmdir()


def prepare_workspace(source: str, work: Path, cfg: dict) -> str:
    work.mkdir(parents=True)
    if source == "new":
        pass
    elif re.match(r"^(https?://|git@|ssh://)", source):
        subprocess.run(["git", "clone", "--quiet", source, str(work)], check=True)
    elif source.endswith(".zip") and Path(source).is_file():
        safe_unzip(Path(source), work)
    elif Path(source).is_dir():
        shutil.copytree(source, work, dirs_exist_ok=True, symlinks=True,
                        ignore=shutil.ignore_patterns("node_modules", ".factory", ".venv", "venv"))
    else:
        raise SystemExit(f"source not found: {source}")

    if not (work / ".git").exists():
        git(work, "init", "-q")
    git(work, "config", "user.name", cfg["git_name"])
    git(work, "config", "user.email", cfg["git_email"])
    exclude = work / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a") as fh:
        fh.write("\n.factory/\n.opencode/\n.gc/\n__pycache__/\n*.egg-info/\nnode_modules/\n")  # run state, Gas City, build output
    git(work, "add", "-A")
    if git(work, "status", "--porcelain").strip() or not git(work, "rev-parse", "--verify", "HEAD", check=False).strip():
        git(work, "commit", "-q", "--allow-empty", "-m", "factory: import source")
    return git(work, "rev-parse", "HEAD").strip()


def cmd_run(args) -> int:
    cfg = config()
    interactive = sys.stdin.isatty() and not args.yes
    request = Path(args.request[1:]).read_text() if args.request.startswith("@") else args.request
    run_id = "r" + time.strftime("%Y%m%d-%H%M%S")
    run_dir = RUNS / run_id
    work = run_dir / "work"

    print(f"Run {run_id}\n")
    rtype = args.type or ask(f"Request type ({'/'.join(REQUEST_TYPES)})", guess_type(request, args.source), interactive)
    if rtype not in REQUEST_TYPES:
        raise SystemExit(f"unknown request type: {rtype}")
    restrictions = ask("Restrictions (files, hosts or repos the factory must not touch)", "none", interactive)
    max_attempts = int(ask("Attempts per task", str(args.max_attempts or cfg["max_attempts"]), interactive))
    push = ask("Push the branch to a remote when done? (no / remote URL)", "no", interactive)
    developer = ask("Developer for single-lane work (backend/frontend)", args.developer or cfg["default_developer"], interactive)

    base = prepare_workspace(args.source, work, cfg)
    branch = f"factory/{run_id}"
    git(work, "checkout", "-q", "-b", branch)

    run_cfg = {
        "run_id": run_id, "source": args.source, "request": request, "request_type": rtype,
        "restrictions": restrictions, "max_attempts": max_attempts, "push": push,
        "developer": developer, "base_commit": base, "branch": branch, "workdir": str(work),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model_setup": "configured in opencode (not chosen per run yet)",
    }
    fdir = factory_dir(work)
    save_json(fdir / "run.json", run_cfg)
    (fdir / "request.md").write_text(f"# Request ({rtype})\n\n{request.strip()}\n\nRestrictions: {restrictions}\n")
    write_report(work, "intake.md", "# Stage report: Intake\n\n" + "\n".join(
        f"- {k}: {v}" for k, v in run_cfg.items() if k != "request") + f"\n\nRequest:\n\n{request.strip()}\n")

    if rtype == "new-project":
        print("New project: the planner scaffolds first; profiling happens after the scaffold.")
        has_tests = "false"
    else:
        print("Analyzing the stack (proving commands on the untouched code)...")
        rc = subprocess.run([sys.executable, str(HERE / "profiler.py"), "--workdir", str(work)]).returncode
        prof = load_json(fdir / "profile.json", {})
        if rc != 0 or not prof.get("primary"):
            print("Halted: no stack could be analyzed, so nothing could be gated. See reports/analyze.md.")
            return 1
        has_tests = "true" if prof.get("has_tests") else "false"

    rig = f"factory-{run_id}"
    sling = ["gc", "sling", f"{rig}/factory.planner", "factory-build", "--formula",
             "--title", f"{run_id}: {request.strip().splitlines()[0][:60]}",
             "--var", f"workdir={work}", "--var", f"run_id={run_id}", "--var", f"request_type={rtype}",
             "--var", f"has_tests={has_tests}", "--var", f"developer={developer}"]
    run_cfg["sling"] = sling
    save_json(fdir / "run.json", run_cfg)
    if args.no_sling:
        print("\n--no-sling: workspace ready. To start the agents:\n  gc rig add", work, "--name", rig,
              "\n ", " ".join(sling))
        return 0
    subprocess.run(["gc", "rig", "add", str(work), "--name", rig], cwd=CITY, check=True)
    # `gc rig add` runs `bd init`, which commits Gas City's tracking files on the run branch.
    # Gates compare against the commit after that; source_commit is the user's original code.
    run_cfg["source_commit"] = base
    git(work, "add", "-A", "--", ".gitignore", ".beads")
    if git(work, "diff", "--cached", "--name-only").strip():
        git(work, "commit", "-q", "-m", "factory: Gas City rig setup")
    run_cfg["base_commit"] = git(work, "rev-parse", "HEAD").strip()
    save_json(fdir / "run.json", run_cfg)
    rc = subprocess.run(sling, cwd=CITY).returncode
    if rc == 0:
        run_cfg["started"] = True
        save_json(fdir / "run.json", run_cfg)
    return rc


def run_workdir(run_id: str) -> Path:
    work = RUNS / run_id / "work"
    if not work.is_dir():
        raise SystemExit(f"no such run: {run_id}")
    return work


def cmd_status(args) -> int:
    from status import run_state
    run_workdir(args.run_id)
    s = run_state(RUNS / args.run_id)
    print(f"{s['run_id']}  {s['status'].upper()}  ({s['request_type']}, {s['progress']}% of stages)")
    print(f"  {s['request'].splitlines()[0] if s['request'] else ''}")
    for st in s["stages"]:
        print(f"  {st['state']:8} {st['label']:18} {st['detail']}")
    print(f"  workdir: {s['workdir']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="factory", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="start a run")
    r.add_argument("source")
    r.add_argument("request", help='request text, or @file')
    r.add_argument("--type", choices=REQUEST_TYPES)
    r.add_argument("--max-attempts", type=int)
    r.add_argument("--developer", choices=["backend", "frontend"])
    r.add_argument("--yes", action="store_true", help="accept intake defaults without asking")
    r.add_argument("--no-sling", action="store_true", help="prepare and profile only; do not start agents")
    for name in ("status", "report", "gates"):
        s = sub.add_parser(name)
        s.add_argument("run_id")
    p = sub.add_parser("profile")
    p.add_argument("path")
    sub.add_parser("list")
    u = sub.add_parser("ui", help="serve the factory dashboard")
    u.add_argument("--port", type=int, default=8380)
    args = ap.parse_args()

    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "list":
        for d in sorted(RUNS.glob("r*")) if RUNS.exists() else []:
            rc = load_json(d / "work" / ".factory" / "run.json", {})
            print(f"{d.name}  {rc.get('request_type', '?'):12} {rc.get('request', '').strip()[:60]}")
        return 0
    if args.cmd == "ui":
        return subprocess.run([sys.executable, str(HERE / "dashboard.py"), "--port", str(args.port)]).returncode
    if args.cmd == "report":
        return subprocess.run([sys.executable, str(HERE / "report.py"), "--workdir", str(run_workdir(args.run_id))]).returncode
    if args.cmd == "gates":
        return subprocess.run([sys.executable, str(HERE / "gates.py"), "--workdir", str(run_workdir(args.run_id))]).returncode
    if args.cmd == "profile":
        return subprocess.run([sys.executable, str(HERE / "profiler.py"), "--workdir", args.path]).returncode
    return 2


if __name__ == "__main__":
    sys.exit(main())
