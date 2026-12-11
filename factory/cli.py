"""Command line: run a feature, serve the dashboard, resume, answer questions."""

from __future__ import annotations

import argparse
import sys

from .config import load_config
from .orchestrator import Orchestrator


def _print_state(st, orch):
    print(f"run {st['run_id']}: {st['status']}")
    if st["status"] == "waiting_for_human":
        for q in st["questions"]:
            if q["status"] == "pending":
                print(f"  question {q['id']}: {q['question']}")
                print(f"  options: {', '.join(q['options']) or '(free text)'}  recommended: {q['recommended']}")
                print(f"  answer with: python -m factory.cli answer {q['id']} \"<option or text>\"")
    if st["status"] == "completed":
        print(f"  branch: {st['branch']} in {st['repo']}")
        print(f"  report: {st['report_path']}")
    if st["failure_reason"]:
        print(f"  reason: {st['failure_reason']}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="factory", description="Personal software factory")
    parser.add_argument("--config", default=None, help="path to config.yaml")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="run a feature request in the foreground")
    run_p.add_argument("--request", required=True)
    run_p.add_argument("--repo", default=None)
    run_p.add_argument("--dry-run", action="store_true", help="use the stub model, no LLM calls")

    serve_p = sub.add_parser("serve", help="start the dashboard")
    serve_p.add_argument("--host", default=None)
    serve_p.add_argument("--port", type=int, default=None)
    serve_p.add_argument("--dry-run", action="store_true")

    resume_p = sub.add_parser("resume", help="resume a run that is waiting, failed or stopped")
    resume_p.add_argument("run_id")

    answer_p = sub.add_parser("answer", help="answer a pending question, then resume its run")
    answer_p.add_argument("question_id")
    answer_p.add_argument("text", nargs="+")

    approve_p = sub.add_parser("approve", help="approve (or reject) a run waiting at the approval gate")
    approve_p.add_argument("run_id")
    approve_p.add_argument("--reject", action="store_true", help="reject instead of approve")

    sub.add_parser("runs", help="list runs")

    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    if args.cmd == "serve":
        import uvicorn

        from .server import create_app

        host = args.host or cfg["dashboard"]["host"]
        port = args.port or int(cfg["dashboard"]["port"])
        app = create_app(args.config, dry_run=args.dry_run)
        print(f"dashboard: http://{host}:{port}")
        uvicorn.run(app, host=host, port=port, log_level="warning")
        return 0

    orch = Orchestrator(cfg, dry_run=getattr(args, "dry_run", False))
    if args.cmd == "run":
        state = orch.create_run(args.request, args.repo, args.dry_run)
        print(f"started run {state['run_id']}")
        _print_state(orch.run(state["run_id"]), orch)
        return 0
    if args.cmd == "resume":
        _print_state(orch.run(args.run_id), orch)
        return 0
    if args.cmd == "answer":
        run_id = orch.find_question_run(args.question_id)
        if not run_id:
            print(f"unknown question {args.question_id}", file=sys.stderr)
            return 1
        orch.answer(run_id, args.question_id, " ".join(args.text))
        _print_state(orch.run(run_id), orch)
        return 0
    if args.cmd == "approve":
        st = orch.load(args.run_id)
        gate = next((q for q in st["questions"] if q.get("gate") and q["status"] == "pending"), None)
        if gate is None:
            print(f"run {args.run_id} is not waiting at the approval gate", file=sys.stderr)
            return 1
        orch.answer(args.run_id, gate["id"], "reject" if args.reject else "approve")
        _print_state(orch.run(args.run_id), orch)
        return 0
    if args.cmd == "runs":
        for st in orch.list_runs():
            print(f"{st['run_id']}  {st['status']:<18} {st['request'][:70]}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
