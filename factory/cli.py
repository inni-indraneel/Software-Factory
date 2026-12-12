"""Command line: `factory serve` for the board, `factory run` for one run in the foreground."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .agents import OpencodeRunner
from .config import load_config
from .floor import FloorReporter, check_event, create_reporter
from .pipeline import Pipeline
from .repo import is_git_repo
from .settings import RuntimeSettings
from .store import RunStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory")
    parser.add_argument("--config", help="Path to config.yaml")
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="Start the API and board UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8800)

    run = sub.add_parser("run", help="Run one feature request in the foreground")
    run.add_argument("--repo", required=True, help="Path to the target git repository")
    run.add_argument("--project", help="Project label shown on the board")
    run.add_argument("request", help="The feature request")

    sub.add_parser("status", help="List runs")
    sub.add_parser("floor-check", help="Check the Factory Floor URL and team token")

    args = parser.parse_args(argv)
    config = load_config(args.config)

    if args.cmd == "serve":
        import uvicorn

        from .server import create_app

        uvicorn.run(create_app(config), host=args.host, port=args.port)
        return 0

    store = RunStore(config.runs_dir)
    if args.cmd == "floor-check":
        return floor_check(config, store)
    if args.cmd == "status":
        for r in store.list():
            u = r.usage
            print(f"{r.id}  {r.status:<7} {r.stage:<11} attempt {r.attempt}  "
                  f"tokens {u['tokens_in']}/{u['tokens_out']}  {r.request[:60]}")
        return 0

    if not is_git_repo(Path(args.repo).expanduser()):
        print(f"Not a git repository: {args.repo}", file=sys.stderr)
        return 2
    r = store.create(args.request, str(Path(args.repo).expanduser()), args.project)
    print(f"{r.id} started on branch {r.branch}")
    reporter = create_reporter(config, store.usage_totals)
    reporter.done_in_background = False
    reporter.start()
    runner = OpencodeRunner(config, model_fn=RuntimeSettings(config).current_model)
    r = Pipeline(store, config, runner, reporter=reporter).execute(r)
    reporter.stop()
    print(f"{r.id} {r.status}" + (f": {r.error}" if r.error else ""))
    print(f"Report: {store.run_dir(r.id) / 'report.md'}")
    return 0 if r.status == "done" else 1


def floor_check(config, store: RunStore) -> int:
    reporter = create_reporter(config, store.usage_totals)
    if not isinstance(reporter, FloorReporter):
        print("Factory Floor reporting is off: set floor_url in config.yaml and the "
              "FACTORY_FLOOR_TOKEN environment variable.", file=sys.stderr)
        return 2
    code = reporter.send(check_event(), force=True)
    last = reporter.last
    print(f"POST {config.floor_url} -> {code if code is not None else 'no response'}")
    if last.get("detail"):
        print(last["detail"])
    return 0 if code == 202 else 1


if __name__ == "__main__":
    sys.exit(main())
