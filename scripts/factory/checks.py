"""Small Gas City check scripts for the factory formula.

  python3 checks.py plan     # planner wrote a usable plan
  python3 checks.py review   # reviewer approved AND the gates still pass
  python3 checks.py finalize # write the final report and commit it to the run branch

All take --workdir; inside Gas City the workdir is found from the bead's gc.var.workdir.
Exit codes: 0 pass, 1 fail (uses an attempt), 75 infrastructure.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (EXIT_FAIL, EXIT_INFRA, EXIT_PASS, InfraError, factory_dir, git,  # noqa: E402
                    load_json, resolve_workdir, save_json, write_report)


def check_plan(wd: Path) -> int:
    plan = factory_dir(wd) / "plan.md"
    if not plan.exists():
        print(f"plan check: {plan} was not written", file=sys.stderr)
        return EXIT_FAIL
    text = plan.read_text()
    problems = []
    section = re.search(r"^##\s*Acceptance criteria\s*$(.*?)(^##\s|\Z)", text, re.M | re.S | re.I)
    if not section or not re.search(r"^\s*[-*]\s+\S", section.group(1), re.M):
        problems.append("missing '## Acceptance criteria' with at least one bullet")
    if not re.search(r"^##\s*Tasks\s*$", text, re.M | re.I):
        problems.append("missing '## Tasks' section")
    if problems:
        for p in problems:
            print(f"plan check: {p}", file=sys.stderr)
        return EXIT_FAIL
    write_report(wd, "plan.md", "# Stage report: Plan\n\n" + text)
    return EXIT_PASS


def check_review(wd: Path) -> int:
    fdir = factory_dir(wd)
    verdict_file = fdir / "review.json"
    review = load_json(verdict_file)
    if not review:
        print("review check: the reviewer wrote no .factory/review.json verdict", file=sys.stderr)
        return EXIT_FAIL
    # Consume the verdict so the next loop iteration needs a fresh review.
    n = len(list(fdir.glob("review-*.json"))) + 1
    review["consumed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    save_json(fdir / f"review-{n}.json", review)
    verdict_file.unlink()

    verdict = str(review.get("verdict", "")).lower()
    findings = review.get("findings") or []
    lines = [f"# Review {n}: {verdict or 'no verdict'}", ""] + [f"- {f}" for f in findings]
    write_report(wd, f"review-{n}.md", "\n".join(lines) + "\n")
    if verdict != "approve":
        print(f"review check: verdict is '{verdict or 'missing'}', not 'approve'. Findings:", file=sys.stderr)
        for f in findings[:30]:
            print(f"- {f}", file=sys.stderr)
        return EXIT_FAIL
    # Approval never overrides a failing gate: re-run the gates on the final code.
    gates = subprocess.run([sys.executable, str(Path(__file__).with_name("gates.py")), "--workdir", str(wd),
                            "--label", f"review-{n}-verify"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if gates.returncode != 0:
        print("review check: reviewer approved, but the gates fail on the final code:", file=sys.stderr)
        print(gates.stderr[-3000:], file=sys.stderr)
        return gates.returncode
    return EXIT_PASS


def check_finalize(wd: Path) -> int:
    report = subprocess.run([sys.executable, str(Path(__file__).with_name("report.py")), "--workdir", str(wd)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if report.returncode != 0:
        print(f"finalize check: report failed: {report.stderr[-2000:]}", file=sys.stderr)
        return EXIT_FAIL
    git(wd, "add", "FACTORY_REPORT.md")
    if git(wd, "status", "--porcelain", "--", "FACTORY_REPORT.md").strip():
        git(wd, "-c", "user.name=Software Factory", "-c", "user.email=factory@localhost",
            "commit", "-q", "-m", "factory: final report", "--", "FACTORY_REPORT.md")
    return EXIT_PASS


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("which", choices=["plan", "review", "finalize"])
    ap.add_argument("--workdir")
    args = ap.parse_args()
    try:
        wd = resolve_workdir(args.workdir)
        return {"plan": check_plan, "review": check_review, "finalize": check_finalize}[args.which](wd)
    except InfraError as exc:
        print(f"{args.which} check: infrastructure problem: {exc}", file=sys.stderr)
        return EXIT_INFRA


if __name__ == "__main__":
    sys.exit(main())
