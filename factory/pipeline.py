"""The build process: understand -> plan -> write tests -> (implement -> gates -> review)* -> commit."""

from __future__ import annotations

import re
from pathlib import Path

from . import e2e, procs, prompts, repo
from . import gates as G
from .agents import AgentResult, AgentRunner
from .config import Config
from .floor import NOW as _NOW
from .floor import NullReporter
from .logs import log_name
from .projects import ProjectStore
from .store import Recorder, Run, RunStore, now_iso

FACTORY_DIR = Path(__file__).resolve().parent.parent


class Pipeline:
    def __init__(self, store: RunStore, config: Config, runner: AgentRunner,
                 projects: ProjectStore | None = None, reporter: NullReporter | None = None,
                 guard_dirs: list[Path] | None = None):
        self.store = store
        self.config = config
        self.runner = runner
        self.projects = projects
        self.reporter = reporter or NullReporter()
        # Folders agents must never change: the factory's own checkout and where it runs.
        if guard_dirs is None:
            guard_dirs = [FACTORY_DIR, Path.cwd()]
        self.guard_dirs = list(dict.fromkeys(Path(d).resolve() for d in guard_dirs))
        self._outside: dict[str, list[str]] = {}

    def _guard_snapshot(self) -> dict[Path, set[str]]:
        return {d: repo.status_entries(d) for d in self.guard_dirs}

    def _report(self, method: str, *args) -> None:
        """Tell Factory Floor. A reporting problem must never break a run."""
        try:
            getattr(self.reporter, method)(*args)
        except Exception:  # noqa: BLE001, S110
            pass

    # -- helpers ---------------------------------------------------------------

    def _stage(self, run: Run, rec: Recorder, stage: str) -> None:
        run.status, run.stage = "running", stage
        self.store.save(run)
        rec.event("stage", stage=stage, attempt=run.attempt)
        note = f"Attempt {run.attempt}: " if run.attempt > 1 and stage == "implement" else ""
        self._report("stage", run, stage, note + f"{_NOW.get(stage, stage)} ({run.id})")

    def _agent(self, run: Run, rec: Recorder, role: str, prompt: str, workdir: Path,
               session_id: str | None = None) -> AgentResult:
        model_fn = getattr(self.runner, "model_fn", None)
        name = log_name(run.usage["agent_calls"] + 1, role)
        log_path = self.store.run_dir(run.id) / "logs" / name
        rec.event("agent_start", role=role, attempt=run.attempt, prompt_chars=len(prompt),
                  followup=bool(session_id), model=model_fn() if callable(model_fn) else None,
                  log=name)
        self._report("agent", True)
        before = self._guard_snapshot()
        try:
            result = self.runner.run(role, prompt, workdir, session_id=session_id,
                                     log_path=log_path)
        finally:
            self._report("agent", False)
        outside = [f"{d}: {line[3:]}" for d, lines in self._guard_snapshot().items()
                   for line in sorted(lines - before.get(d, set()))]
        if outside:
            seen = self._outside.setdefault(run.id, [])
            seen.extend(o for o in outside if o not in seen)
            rec.event("outside_workspace", role=role, attempt=run.attempt, files=outside[:50])
        usage = run.usage
        usage["agent_calls"] += 1
        usage["tokens_in"] += result.tokens_in
        usage["tokens_out"] += result.tokens_out
        usage["agent_seconds"] = round(usage["agent_seconds"] + result.duration_s, 2)
        if result.model:
            per = usage.setdefault("by_model", {}).setdefault(
                result.model, {"calls": 0, "tokens_in": 0, "tokens_out": 0})
            per["calls"] += 1
            per["tokens_in"] += result.tokens_in
            per["tokens_out"] += result.tokens_out
        self.store.save(run)
        rec.event(
            "agent_end", role=role, attempt=run.attempt, ok=result.ok,
            exit_code=result.exit_code, duration_s=round(result.duration_s, 2),
            tokens_in=result.tokens_in, tokens_out=result.tokens_out, model=result.model,
            tool_calls=result.tool_calls, error=result.error, output=result.text[-2000:],
            session_id=result.session_id,
        )
        return result

    def _followup(self, run: Run, rec: Recorder, role: str, first: AgentResult, prompt: str,
                  workdir: Path) -> AgentResult | None:
        """The agent ended without a usable answer (often a tool call opencode refused):
        continue the same session and ask for the answer only."""
        if not first.session_id:
            rec.event("followup_skipped", role=role, reason="no session id")
            return None
        rec.event("followup", role=role, reason="no parseable JSON in reply")
        return self._agent(run, rec, role, prompt, workdir, session_id=first.session_id)

    def _detect_late(self, run: Run, rec: Recorder, work: Path) -> None:
        """A brand-new project only gets its test setup (package.json, pyproject.toml...)
        once the agents create it."""
        if not run.test_command:
            run.test_command = repo.detect_test_command(work)
            if run.test_command:
                self.store.save(run)
                rec.event("test_command", command=run.test_command, detected="late")

    def _gates(self, run: Run, work: Path) -> list[G.GateResult]:
        cfg = self.config
        changed = repo.changed_files(work)
        diff_text = repo.diff(work, max_chars=200_000)
        results = [
            G.nonempty_gate(changed),
            G.command_gate("tests", run.test_command, work, cfg.test_timeout_s),
            G.tests_added_gate(changed),
            G.secrets_gate(diff_text, [*cfg.secret_patterns,
                                       *(re.escape(v) for v in cfg.known_secrets())]),
            G.scope_gate(changed, (run.plan or {}).get("files", [])),
        ]
        if cfg.lint_command:
            results.append(G.command_gate("lint", cfg.lint_command, work, cfg.test_timeout_s))
        if self._outside.get(run.id):
            results.append(G.outside_workspace_gate(self._outside[run.id][:20]))
        return results

    # -- main ------------------------------------------------------------------

    def execute(self, run: Run) -> Run:
        rec = Recorder(self.store, run.id)
        cfg = self.config
        rec.event("run_start", request=run.request, repo=run.repo, model=cfg.model)
        self._report("run_started", run)
        try:
            self._stage(run, rec, "understand")
            project = self._project(run)
            workspace = self.store.run_dir(run.id) / "workspace"
            if project:
                base = self._resolve_base(run, rec)
                run.base_branch = repo.clone_branch(
                    project.git_url, workspace, run.branch,
                    repo.askpass_script(self.projects.root), project.username, project.token,
                    base=base)
                work = workspace
                self.store.save(run)
                rec.event("cloned", url=project.git_url, branch=run.branch,
                          base=run.base_branch)
                if not run.request:
                    self._load_problem_statement(run, rec, work, project.problem_path)
                # A project brings its own stack: never fall back to the factory-wide
                # test_command (that is for local runs). If nothing is detectable yet, the
                # command is detected again once the agents have created the project files.
                run.test_command = project.test_command or repo.detect_test_command(work)
            else:
                work = repo.create_worktree(Path(run.repo), workspace, run.branch)
                run.test_command = cfg.test_command or repo.detect_test_command(work)
            run.workspace = str(work)
            task = self._task(run, work, project)
            repo_map = repo.repo_map(work)
            standards = cfg.standards()
            baseline = G.command_gate("baseline-tests", run.test_command, work, cfg.test_timeout_s)
            rec.event("baseline", test_command=run.test_command, passed=baseline.passed,
                      detail=baseline.detail[-1500:])

            self._stage(run, rec, "plan")
            res = self._agent(run, rec, "planner",
                              prompts.planner(task, repo_map, standards, run.test_command),
                              work)
            run.plan = prompts.parse_plan(res.text, task)
            if not run.plan["parsed"]:
                again = self._followup(run, rec, "planner", res, prompts.FINALIZE_PLAN, work)
                if again:
                    run.plan = prompts.parse_plan(again.text, task)
            self.store.save(run)
            rec.event("plan", plan=run.plan)

            self._stage(run, rec, "write_tests")
            self._agent(run, rec, "tester",
                        prompts.tester(task, run.plan, run.test_command), work)
            self._detect_late(run, rec, work)

            if not self._attempts(run, rec, work, task, project, standards):
                self._fail(run, rec, f"Checks still failing after {cfg.max_attempts} attempts.")
        except Exception as exc:  # noqa: BLE001 - any crash ends the run as failed and is recorded
            self._fail(run, rec, f"{type(exc).__name__}: {exc}")
        finally:
            self._close(run)
        return run

    def resume(self, run: Run) -> Run:
        """Continue a failed or interrupted run from its workspace instead of starting over.
        Agents left running there are stopped, the workspace is checked as it stands (it may
        already pass), and only then is an agent asked for more work, with a fresh budget of
        attempts. The plan and tests already written are kept."""
        rec = Recorder(self.store, run.id)
        cfg = self.config
        from_stage, from_attempt = run.failed_at or run.stage, run.attempt
        run.resume_pending = False
        run.resumes += 1
        run.status, run.stage, run.error, run.finished_at = "running", "gates", None, None
        self.store.save(run)
        stopped = procs.stop_agents_in(run.workspace) if run.workspace else 0
        rec.event("resume", from_stage=from_stage, attempt=from_attempt, resumes=run.resumes,
                  stopped_agents=stopped, model=cfg.model)
        self._report("run_started", run)
        try:
            work = Path(run.workspace)
            if not (work / ".git").exists():
                raise repo.RepoError("The run's workspace is gone, so there is nothing to resume.")
            project = self._project(run)
            task = self._task(run, work, project)
            # The command saved with the run may predate a fix to detection: look again.
            fresh = ((project.test_command if project else cfg.test_command)
                     or repo.detect_test_command(work))
            if fresh and fresh != run.test_command:
                run.test_command = fresh
                self.store.save(run)
                rec.event("test_command", command=fresh, detected="resume")
            self._detect_late(run, rec, work)
            have_work = from_attempt >= 1  # an implementer has already been through this workspace
            if not have_work:  # it stopped before the tests were done: finish writing them first
                self._stage(run, rec, "write_tests")
                self._agent(run, rec, "tester", prompts.tester(task, run.plan, run.test_command),
                            work)
                self._detect_late(run, rec, work)
            first = max(from_attempt, 1)
            last = first + cfg.max_attempts - (0 if have_work else 1)
            if not self._attempts(run, rec, work, task, project, cfg.standards(),
                                  first_attempt=first, last_attempt=last,
                                  skip_first_implement=have_work):
                self._fail(run, rec, f"Checks still failing after {cfg.max_attempts} more "
                                     "attempts since the resume.")
        except Exception as exc:  # noqa: BLE001 - recorded, never silent
            self._fail(run, rec, f"{type(exc).__name__}: {exc}")
        finally:
            self._close(run)
        return run



    def _e2e(self, run: Run, rec: Recorder, work: Path, task: str) -> G.GateResult | None:
        """Browser tests: a Playwright run of the real app in a headless browser. Returns None
        when the stage does not apply. A run that cannot do browser tests here (no browser,
        no setup produced) gets a non-blocking warning instead of a failure."""
        cfg = self.config
        if cfg.e2e == "off":
            return None
        setup_dir = e2e.find_playwright_setup(work)
        if cfg.e2e != "on" and not setup_dir and not e2e.looks_like_web_app(work):
            rec.event("e2e_skipped", reason="the project has no browser UI")
            return None
        self._stage(run, rec, "e2e")
        browser = e2e.browser_setup(cfg.e2e_browser_path)
        if not browser.ok and not cfg.e2e_command:
            rec.event("e2e_skipped", reason="no browser available")
            return G.GateResult("e2e", False, False, browser.hint)
        if not setup_dir:  # nothing to run yet: the browser tester writes the tests
            self._agent(run, rec, "browser_tester",
                        prompts.browser_tester(task, run.plan, browser.path, False,
                                               e2e.CONFIG_EXAMPLE), work)
            setup_dir = e2e.find_playwright_setup(work)
            if not setup_dir:
                rec.event("e2e_skipped", reason="the browser tester made no Playwright setup")
                return G.GateResult(
                    "e2e", False, False,
                    "The browser tester did not create a Playwright setup "
                    "(playwright.config.js), so browser tests were skipped.")
        command = cfg.e2e_command or e2e.run_command(work, setup_dir)
        gate = G.command_gate("e2e", command, work, cfg.e2e_timeout_s, extra_env=browser.env)
        rec.event("e2e", passed=gate.passed, command=command, detail=gate.detail[-1500:])
        if not gate.passed:
            gate.detail = ("Browser tests (Playwright) failed against the running app. If the "
                           "app is wrong, fix the app; if a test itself is wrong, fix the test."
                           "\n" + gate.detail)
        return gate

    def _attempts(self, run: Run, rec: Recorder, work: Path, task: str, project, standards: str,
                  *, first_attempt: int = 1, last_attempt: int | None = None,
                  skip_first_implement: bool = False, feedback: str = "") -> bool:
        """The implement -> gates -> browser tests -> review -> commit loop. Returns True if the
        run shipped, False if every attempt failed. A resumed run starts it by checking the
        workspace as it stands (skip_first_implement) before asking an agent for more work."""
        cfg = self.config
        last_attempt = cfg.max_attempts if last_attempt is None else last_attempt
        for attempt in range(first_attempt, last_attempt + 1):
            run.attempt = attempt
            if not (skip_first_implement and attempt == first_attempt):
                self._stage(run, rec, "implement")
                self._agent(run, rec, "implementer",
                            prompts.implementer(task, run.plan, run.test_command,
                                                feedback, attempt), work)

            self._stage(run, rec, "gates")
            self._detect_late(run, Recorder(self.store, run.id), work)
            results = self._gates(run, work)
            self._report("tests", next((g.detail for g in results if g.name == "tests"), ""))
            run.gates = [g.to_dict() for g in results]
            self.store.save(run)
            rec.event("gates", attempt=attempt, gates=run.gates)
            failed = [g for g in results if g.blocking and not g.passed]
            if failed:
                feedback = "\n\n".join(f"[{g.name}] {g.detail}" for g in failed)
                rec.event("attempt_failed", attempt=attempt, reason="gates",
                          failed=[g.name for g in failed])
                continue

            e2e_gate = self._e2e(run, rec, work, task)
            if e2e_gate:
                results.append(e2e_gate)
                run.gates = [g.to_dict() for g in results]
                self.store.save(run)
                rec.event("e2e_gate", attempt=attempt, gate=e2e_gate.to_dict())
                if e2e_gate.blocking and not e2e_gate.passed:
                    feedback = f"[e2e] {e2e_gate.detail}"
                    rec.event("attempt_failed", attempt=attempt, reason="e2e",
                              failed=["e2e"])
                    continue

            self._stage(run, rec, "review")
            res = self._agent(run, rec, "reviewer",
                              prompts.reviewer(task, run.plan, repo.diff(work),
                                               standards), work)
            run.review = prompts.parse_review(res.text)
            if run.review["verdict"] == "inconclusive":
                again = self._followup(run, rec, "reviewer", res, prompts.FINALIZE_REVIEW, work)
                if again:
                    run.review = prompts.parse_review(again.text)
            self.store.save(run)
            rec.event("review", attempt=attempt, review=run.review)
            if run.review["verdict"] == "fail" and attempt < last_attempt:
                feedback = "Reviewer issues:\n" + "\n".join(
                    f"- {i}" for i in run.review["issues"]
                )
                rec.event("attempt_failed", attempt=attempt, reason="review")
                continue

            # The reviewer may have touched files; the tests must still pass.
            recheck = G.command_gate("tests", run.test_command, work, cfg.test_timeout_s)
            self._report("tests", recheck.detail)
            if not recheck.passed:
                feedback = f"[tests after review] {recheck.detail}"
                rec.event("attempt_failed", attempt=attempt, reason="tests after review")
                continue

            self._stage(run, rec, "commit")
            run.commit = repo.commit(work, commit_message(run))
            if project:
                self._stage(run, rec, "push")
                repo.push_branch(work, run.branch, repo.askpass_script(self.projects.root),
                                 project.username, project.token)
                run.pushed = True
                rec.event("pushed", branch=run.branch, url=project.git_url)
            run.status, run.stage = "done", "done"
            rec.event("run_done", commit=run.commit, branch=run.branch, pushed=run.pushed)
            return True
        return False

    def _fail(self, run: Run, rec: Recorder, error: str) -> None:
        if run.stage not in ("failed", "done"):
            run.failed_at = run.stage
        run.status, run.stage = "failed", "failed"
        run.error = error
        rec.event("run_failed", error=error)

    def _close(self, run: Run) -> Run:
        run.finished_at = now_iso()
        self.store.save(run)
        write_report(self.store, run)
        self._report("run_finished", run)
        return run

    def _resolve_base(self, run: Run, rec: Recorder) -> str | None:
        """Where a project run starts: None means the repo's default branch."""
        if run.base in (None, "", "default"):
            return None
        if run.base != "latest":
            return run.base
        prev = self.store.latest_shipped(run.project_id, before=run.created_at)
        if prev and prev.id != run.id:
            rec.event("base", resolved=prev.branch, from_run=prev.id)
            return prev.branch
        rec.event("base_fallback", reason="no earlier run of this project has shipped yet")
        return None

    def _task(self, run: Run, work: Path, project) -> str:
        """What the agents are asked to do."""
        if run.kind != "change":
            return run.request
        problem = None
        if project:
            try:
                found = repo.find_problem_statement(work, project.problem_path)
                problem = found[0] if found else None
            except repo.RepoError:
                problem = None
        return prompts.change_request(run.request, run.base_branch or "default branch", problem)

    def _project(self, run: Run):
        if not run.project_id:
            return None
        project = self.projects.get(run.project_id) if self.projects else None
        if not project:
            raise repo.RepoError(f"Project {run.project_id} no longer exists.")
        return project

    def _load_problem_statement(self, run: Run, rec: Recorder, work: Path,
                                preferred: str | None) -> None:
        found = repo.find_problem_statement(work, preferred)
        if not found:
            raise repo.ProblemStatementError(
                "No problem statement found in the repo. Looked for PROBLEM_STATEMENT.md, "
                "PROBLEM.md, a PDF named like problem/statement/requirements, and README.md. "
                "Set the problem statement file on the project."
            )
        path, text = found
        run.problem_path = path
        run.title = problem_title(text, path)
        source = (f"text extracted from `{path}` (a PDF; do not try to open the PDF yourself)"
                  if path.lower().endswith(".pdf") else f"`{path}`")
        run.request = (
            f"Build what the problem statement in {source} asks for, as a complete, working "
            f"project in this repository, with automated tests.\n\n--- {path} ---\n{text}"
        )
        self.store.save(run)
        rec.event("problem_statement", path=path, chars=len(text), title=run.title)


def problem_title(text: str, path: str) -> str:
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not re.fullmatch(r"\[page \d+\]", ln)]
    for line in lines:
        if line.startswith("#"):
            return line.lstrip("#").strip()[:120] or path
    return (lines[0] if lines else path)[:120]


def commit_message(run: Run) -> str:
    subject = (run.title or run.request.splitlines()[0]).strip()
    if len(subject) > 72:
        subject = subject[:72].rsplit(" ", 1)[0] + "..."
    body = f"Built by Software Factory run {run.id}."
    if run.problem_path:
        body += f"\nSource: {run.problem_path}"
    return f"feat: {subject}\n\n{body}"


def write_report(store: RunStore, run: Run) -> Path:
    u = run.usage
    lines = [
        f"# {run.id}: {run.title or run.request.splitlines()[0]}",
        "",
        f"- Status: **{run.status}**" + (f" ({run.error})" if run.error else ""),
        f"- Repo: `{run.repo}`",
        f"- Branch: `{run.branch}`" + (f", commit `{run.commit[:10]}`" if run.commit else "")
        + (" (pushed)" if run.pushed else ""),
        f"- Attempts: {run.attempt}",
        f"- Test command: `{run.test_command}`",
        (f"- Agent calls: {u['agent_calls']}, tokens in/out: {u['tokens_in']}/{u['tokens_out']}, "
         f"agent time: {u['agent_seconds']}s"),
        f"- Started: {run.created_at}, finished: {run.finished_at}",
        "",
        "## Plan",
        (run.plan or {}).get("summary", "(none)"),
        "",
        "## Gates (last attempt)",
    ]
    for g in run.gates:
        mark = "pass" if g["passed"] else ("FAIL" if g["blocking"] else "warn")
        lines.append(f"- {mark}: {g['name']}: {g['detail'].splitlines()[0] if g['detail'] else ''}")
    if run.review:
        lines += ["", "## Review", f"Verdict: {run.review['verdict']}"]
        lines += [f"- {i}" for i in run.review.get("issues", [])]
    path = store.run_dir(run.id) / "report.md"
    path.write_text("\n".join(lines) + "\n")
    return path
