"""The build process: understand -> plan -> write tests -> (implement -> gates -> review)* -> commit."""

from __future__ import annotations

from pathlib import Path

from . import gates as G
from . import prompts, repo
from .agents import AgentResult, AgentRunner
from .config import Config
from .store import Recorder, Run, RunStore, now_iso


class Pipeline:
    def __init__(self, store: RunStore, config: Config, runner: AgentRunner):
        self.store = store
        self.config = config
        self.runner = runner

    # -- helpers ---------------------------------------------------------------

    def _stage(self, run: Run, rec: Recorder, stage: str) -> None:
        run.status, run.stage = "running", stage
        self.store.save(run)
        rec.event("stage", stage=stage, attempt=run.attempt)

    def _agent(self, run: Run, rec: Recorder, role: str, prompt: str, workdir: Path,
               session_id: str | None = None) -> AgentResult:
        rec.event("agent_start", role=role, attempt=run.attempt, prompt_chars=len(prompt),
                  followup=bool(session_id))
        result = self.runner.run(role, prompt, workdir, session_id=session_id)
        usage = run.usage
        usage["agent_calls"] += 1
        usage["tokens_in"] += result.tokens_in
        usage["tokens_out"] += result.tokens_out
        usage["agent_seconds"] = round(usage["agent_seconds"] + result.duration_s, 2)
        self.store.save(run)
        rec.event(
            "agent_end", role=role, attempt=run.attempt, ok=result.ok,
            exit_code=result.exit_code, duration_s=round(result.duration_s, 2),
            tokens_in=result.tokens_in, tokens_out=result.tokens_out,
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

    def _gates(self, run: Run, work: Path) -> list[G.GateResult]:
        cfg = self.config
        changed = repo.changed_files(work)
        diff_text = repo.diff(work, max_chars=200_000)
        results = [
            G.nonempty_gate(changed),
            G.command_gate("tests", run.test_command, work, cfg.test_timeout_s),
            G.tests_added_gate(changed),
            G.secrets_gate(diff_text, cfg.secret_patterns),
            G.scope_gate(changed, (run.plan or {}).get("files", [])),
        ]
        if cfg.lint_command:
            results.append(G.command_gate("lint", cfg.lint_command, work, cfg.test_timeout_s))
        return results

    # -- main ------------------------------------------------------------------

    def execute(self, run: Run) -> Run:
        rec = Recorder(self.store, run.id)
        cfg = self.config
        rec.event("run_start", request=run.request, repo=run.repo, model=cfg.model)
        try:
            self._stage(run, rec, "understand")
            work = repo.create_worktree(
                Path(run.repo), self.store.run_dir(run.id) / "workspace", run.branch
            )
            run.workspace = str(work)
            run.test_command = cfg.test_command or repo.detect_test_command(work)
            repo_map = repo.repo_map(work)
            standards = cfg.standards()
            baseline = G.command_gate("baseline-tests", run.test_command, work, cfg.test_timeout_s)
            rec.event("baseline", test_command=run.test_command, passed=baseline.passed,
                      detail=baseline.detail[-1500:])

            self._stage(run, rec, "plan")
            res = self._agent(run, rec, "planner",
                              prompts.planner(run.request, repo_map, standards, run.test_command),
                              work)
            run.plan = prompts.parse_plan(res.text, run.request)
            if not run.plan["parsed"]:
                again = self._followup(run, rec, "planner", res, prompts.FINALIZE_PLAN, work)
                if again:
                    run.plan = prompts.parse_plan(again.text, run.request)
            self.store.save(run)
            rec.event("plan", plan=run.plan)

            self._stage(run, rec, "write_tests")
            self._agent(run, rec, "tester",
                        prompts.tester(run.request, run.plan, run.test_command), work)

            feedback = ""
            for attempt in range(1, cfg.max_attempts + 1):
                run.attempt = attempt
                self._stage(run, rec, "implement")
                self._agent(run, rec, "implementer",
                            prompts.implementer(run.request, run.plan, run.test_command,
                                                feedback, attempt), work)

                self._stage(run, rec, "gates")
                results = self._gates(run, work)
                run.gates = [g.to_dict() for g in results]
                self.store.save(run)
                rec.event("gates", attempt=attempt, gates=run.gates)
                failed = [g for g in results if g.blocking and not g.passed]
                if failed:
                    feedback = "\n\n".join(f"[{g.name}] {g.detail}" for g in failed)
                    rec.event("attempt_failed", attempt=attempt, reason="gates",
                              failed=[g.name for g in failed])
                    continue

                self._stage(run, rec, "review")
                res = self._agent(run, rec, "reviewer",
                                  prompts.reviewer(run.request, run.plan, repo.diff(work),
                                                   standards), work)
                run.review = prompts.parse_review(res.text)
                if run.review["verdict"] == "inconclusive":
                    again = self._followup(run, rec, "reviewer", res, prompts.FINALIZE_REVIEW, work)
                    if again:
                        run.review = prompts.parse_review(again.text)
                self.store.save(run)
                rec.event("review", attempt=attempt, review=run.review)
                if run.review["verdict"] == "fail" and attempt < cfg.max_attempts:
                    feedback = "Reviewer issues:\n" + "\n".join(
                        f"- {i}" for i in run.review["issues"]
                    )
                    rec.event("attempt_failed", attempt=attempt, reason="review")
                    continue

                # The reviewer may have touched files; the tests must still pass.
                recheck = G.command_gate("tests", run.test_command, work, cfg.test_timeout_s)
                if not recheck.passed:
                    feedback = f"[tests after review] {recheck.detail}"
                    rec.event("attempt_failed", attempt=attempt, reason="tests after review")
                    continue

                self._stage(run, rec, "commit")
                run.commit = repo.commit(work, f"feat: {run.request.splitlines()[0][:72]}\n\n"
                                               f"Built by Software Factory run {run.id}.")
                run.status, run.stage = "done", "done"
                rec.event("run_done", commit=run.commit, branch=run.branch)
                break
            else:
                run.status, run.stage = "failed", "failed"
                run.error = f"Checks still failing after {cfg.max_attempts} attempts."
                rec.event("run_failed", error=run.error)
        except Exception as exc:  # noqa: BLE001 - any crash ends the run as failed and is recorded
            run.status, run.stage = "failed", "failed"
            run.error = f"{type(exc).__name__}: {exc}"
            rec.event("run_failed", error=run.error)
        finally:
            run.finished_at = now_iso()
            self.store.save(run)
            write_report(self.store, run)
        return run


def write_report(store: RunStore, run: Run) -> Path:
    u = run.usage
    lines = [
        f"# {run.id}: {run.request.splitlines()[0]}",
        "",
        f"- Status: **{run.status}**" + (f" ({run.error})" if run.error else ""),
        f"- Repo: `{run.repo}`",
        f"- Branch: `{run.branch}`" + (f", commit `{run.commit[:10]}`" if run.commit else ""),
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
