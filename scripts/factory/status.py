"""Derive a run's state from its recorded files. Used by the dashboard and `factory status`.

Nothing here asks an agent anything: every state comes from files the scripts wrote.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from common import FACTORY_DIR, load_json

STAGES = [
    ("intake", "Intake"),
    ("analyze", "Analyze stack"),
    ("plan", "Plan"),
    ("bootstrap", "Bootstrap tests"),
    ("implement", "Implement + gates"),
    ("review", "Review"),
    ("finalize", "Report"),
]


def _attempt_files(fdir: Path) -> list[dict]:
    gdir = fdir / "gates"
    if not gdir.exists():
        return []
    files = sorted(gdir.glob("attempt-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [a for a in (load_json(p) for p in files) if a]


def _reviews(fdir: Path) -> list[dict]:
    files = sorted(fdir.glob("review-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [r for r in (load_json(p) for p in files) if r]


def parse_tasks(plan_text: str) -> list[dict]:
    m = re.search(r"^##\s*Tasks\s*$(.*?)(^##\s|\Z)", plan_text, re.M | re.S | re.I)
    if not m:
        return []
    tasks = []
    for line in m.group(1).splitlines():
        t = re.match(r"^\s*(?:\d+[.)]|[-*])\s+(.*\S)", line)
        if t:
            text = t.group(1)
            owner = re.search(r"\b(backend|frontend|qa|devops)\b", text, re.I)
            if owner:
                text = re.sub(r"^\**\s*(backend|frontend|qa|devops)\s*\**\s*[:\-]\s*", "", text, flags=re.I)
            tasks.append({"text": text, "owner": owner.group(1).lower() if owner else None})
    return tasks


def run_state(run_dir: Path, max_review_rounds: int = 3) -> dict:
    work = run_dir / "work"
    fdir = work / FACTORY_DIR
    cfg = load_json(fdir / "run.json", {}) or {}
    prof = load_json(fdir / "profile.json")
    attempts = _attempt_files(fdir)
    reviews = _reviews(fdir)
    max_attempts = int(cfg.get("max_attempts") or 5)
    report_done = (work / "FACTORY_REPORT.md").exists()
    plan_path = fdir / "plan.md"
    plan_text = plan_path.read_text() if plan_path.exists() else ""
    plan_ok = (fdir / "reports" / "plan.md").exists()
    has_tests = bool(prof and prof.get("has_tests"))
    started = bool(cfg.get("started"))

    st: dict[str, dict] = {k: {"state": "pending", "detail": ""} for k, _ in STAGES}
    st["intake"] = {"state": "done" if cfg else "pending", "detail": cfg.get("request_type", "")}

    halted = False
    if cfg.get("request_type") == "new-project" and not prof:
        st["analyze"] = {"state": "pending", "detail": "after scaffold"}
    elif prof is None:
        st["analyze"] = {"state": "active" if cfg else "pending", "detail": "profiling"}
    elif not prof.get("primary"):
        st["analyze"] = {"state": "failed", "detail": "no stack detected"}
        halted = True
    else:
        p = prof["primary"]
        st["analyze"] = {"state": "done", "detail": f"{p['language']} · {p['package_manager']}"}

    if plan_ok:
        st["plan"] = {"state": "done", "detail": f"{len(parse_tasks(plan_text))} tasks"}
    elif plan_text:
        st["plan"] = {"state": "active", "detail": "plan written, being checked"}
    elif started and not halted:
        st["plan"] = {"state": "active", "detail": "planner working"}

    if has_tests or cfg.get("request_type") == "refactor":
        st["bootstrap"] = {"state": "skipped", "detail": "tests already present"}
    elif (fdir / "test-framework.md").exists():
        st["bootstrap"] = {"state": "done", "detail": "framework added"}
    elif plan_ok:
        st["bootstrap"] = {"state": "active", "detail": "QA setting up tests"}

    if attempts:
        last = attempts[-1]
        failed = [g["name"] for g in last["gates"] if g["status"] == "fail"]
        if last["passed"]:
            st["implement"] = {"state": "done", "detail": f"passed on attempt {len(attempts)}/{max_attempts}"}
        elif len(attempts) >= max_attempts:
            st["implement"] = {"state": "failed", "detail": f"{max_attempts} attempts used; failing: {', '.join(failed)}"}
        else:
            st["implement"] = {"state": "active", "detail": f"attempt {len(attempts) + 1}/{max_attempts}; last failed: {', '.join(failed)}"}
    elif plan_ok and st["bootstrap"]["state"] in ("done", "skipped"):
        st["implement"] = {"state": "active", "detail": f"attempt 1/{max_attempts}"}

    if reviews:
        verdict = str(reviews[-1].get("verdict", "")).lower()
        if verdict == "approve":
            st["review"] = {"state": "done", "detail": f"approved in round {len(reviews)}"}
        elif len(reviews) >= max_review_rounds:
            st["review"] = {"state": "failed", "detail": f"not approved after {len(reviews)} rounds"}
        else:
            st["review"] = {"state": "active", "detail": f"round {len(reviews) + 1}: fixing {len(reviews[-1].get('findings') or [])} finding(s)"}
    elif st["implement"]["state"] == "done":
        st["review"] = {"state": "active", "detail": "reviewer working"}

    if report_done:
        st["finalize"] = {"state": "done", "detail": "FACTORY_REPORT.md committed"}

    if halted:
        status = "halted"
    elif report_done:
        ok = attempts and attempts[-1]["passed"] and reviews and str(reviews[-1].get("verdict")).lower() == "approve"
        status = "complete" if ok else "partial"
    elif any(s["state"] == "failed" for s in st.values()):
        status = "partial"
    elif not started:
        status = "prepared"
    else:
        status = "running"

    current = next((label for key, label in STAGES if st[key]["state"] == "active"), None)
    if current is None:
        current = {"complete": "Done", "partial": "Stopped", "halted": "Stopped", "prepared": "Not started"}.get(status)
    done_count = sum(1 for k, _ in STAGES if st[k]["state"] in ("done", "skipped"))
    return {
        "run_id": run_dir.name,
        "status": status,
        "request": (cfg.get("request") or "").strip(),
        "request_type": cfg.get("request_type"),
        "source": cfg.get("source"),
        "branch": cfg.get("branch"),
        "started_at": cfg.get("started_at"),
        "workdir": str(work),
        "current_stage": current,
        "progress": round(100 * done_count / len(STAGES)),
        "stages": [{"key": k, "label": label, **st[k]} for k, label in STAGES],
        "tasks": parse_tasks(plan_text),
        "attempts": [{"attempt": a["attempt"], "passed": a["passed"],
                      "gates": [{k: g.get(k) for k in ("id", "name", "status", "summary")} for g in a["gates"]]}
                     for a in attempts],
        "reviews": [{"verdict": r.get("verdict"), "findings": r.get("findings") or []} for r in reviews],
        "reports": sorted(p.name for p in (fdir / "reports").glob("*.md")) if (fdir / "reports").exists() else [],
        "profile": {"language": prof["primary"]["language"], "has_tests": prof.get("has_tests"),
                    "commands": {k: {"cmd": v["cmd"], "proven": v.get("proven")} for k, v in prof["commands"].items()}}
                   if prof and prof.get("primary") else None,
    }


def git_log(workdir: Path, base: str | None, limit: int = 20) -> list[str]:
    if not base:
        return []
    proc = subprocess.run(["git", "log", "--oneline", f"-{limit}", f"{base}..HEAD"], cwd=workdir,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return proc.stdout.splitlines()
