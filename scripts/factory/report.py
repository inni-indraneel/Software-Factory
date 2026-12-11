"""Final report: built only from recorded files, never from an agent's own account.

Writes <workdir>/FACTORY_REPORT.md. Usage: python3 report.py --workdir PATH
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import factory_dir, git, load_json, resolve_workdir  # noqa: E402


def outcome(latest_gates: dict | None, reviews: list[dict]) -> str:
    if not latest_gates:
        return "halted"
    approved = bool(reviews) and str(reviews[-1].get("verdict", "")).lower() == "approve"
    return "complete" if latest_gates.get("passed") and approved else "partial"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir")
    wd = resolve_workdir(ap.parse_args().workdir)
    fdir = factory_dir(wd)
    run_cfg = load_json(fdir / "run.json", {})
    prof = load_json(fdir / "profile.json", {})
    attempts = [load_json(p) for p in sorted((fdir / "gates").glob("attempt-*.json"),
                                             key=lambda p: int(p.stem.split("-")[1]))] if (fdir / "gates").exists() else []
    latest = load_json(fdir / "gates" / "latest.json")
    reviews = [load_json(p) for p in sorted(fdir.glob("review-*.json"), key=lambda p: int(p.stem.split("-")[1]))]
    result = outcome(latest, reviews)

    out = [f"# Factory report: {run_cfg.get('run_id', '?')}", "",
           f"**Outcome: {result}**" + ("" if result == "complete" else " (this branch is incomplete)"), "",
           "## Request", "", run_cfg.get("request", "").strip() or "(none recorded)", "",
           f"- Type: {run_cfg.get('request_type', '?')}",
           f"- Source: {run_cfg.get('source', '?')}",
           f"- Base commit: `{run_cfg.get('base_commit', '?')[:12]}`",
           f"- Branch: `{run_cfg.get('branch', '?')}`", ""]

    p = prof.get("primary") or {}
    out += ["## Project profile", "", f"- Stack: {p.get('language', 'unknown')} ({p.get('package_manager', '?')})",
            f"- Tests at baseline: {'yes' if prof.get('has_tests') else 'no'}", ""]

    plan = fdir / "plan.md"
    if plan.exists():
        out += ["## Plan", "", plan.read_text().strip(), ""]

    out += ["## Attempts", "", "| Attempt | Gates | Failed gates |", "| --- | --- | --- |"]
    for a in attempts:
        failed = ", ".join(f"{g['id']} {g['name']}" for g in a["gates"] if g["status"] == "fail") or "none"
        out.append(f"| {a['attempt']} | {'pass' if a['passed'] else 'fail'} | {failed} |")
    if not attempts:
        out.append("| - | not run | - |")
    out.append("")

    if latest:
        out += ["## Final gate results", "", "| # | Gate | Result | Summary |", "| --- | --- | --- | --- |"]
        out += [f"| {g['id']} | {g['name']} | {g['status']} | {g['summary']} |" for g in latest["gates"]]
        out.append("")
        new = next((g.get("new_test_files") for g in latest["gates"] if g["id"] == "3"), None)
        if new:
            out += ["New tests:"] + [f"- `{t}`" for t in new] + [""]

    out += ["## Reviews", ""]
    for i, r in enumerate(reviews, 1):
        out.append(f"{i}. **{r.get('verdict', '?')}**" + "".join(f"\n   - {f}" for f in (r.get("findings") or [])))
    if not reviews:
        out.append("No review recorded.")
    out.append("")

    open_issues = list(prof.get("notes") or [])
    if latest:
        open_issues += [f"Gate {g['id']} {g['name']}: {g['summary']}" for g in latest["gates"] if g["status"] in ("fail", "warn")]
        open_issues += [f"Test integrity: {n.lstrip('- ')}" for n in latest.get("test_integrity", [])]
    out += ["## Open issues", ""] + ([f"- {i}" for i in open_issues] or ["None."]) + [""]

    try:
        stat = git(wd, "diff", "--stat", run_cfg.get("base_commit", "HEAD"), check=False)
    except Exception:  # noqa: BLE001
        stat = ""
    if stat.strip():
        out += ["## Changes", "", "```", stat.strip(), "```", ""]

    (wd / "FACTORY_REPORT.md").write_text("\n".join(out))
    print(f"wrote {wd / 'FACTORY_REPORT.md'} (outcome: {result})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
