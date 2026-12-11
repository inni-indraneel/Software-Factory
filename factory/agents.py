"""Agents. Each role is a system prompt, an allowed tool set, and an expected output shape.

Agents talk to models with plain JSON replies, so any open-weight model that can follow instructions works.
Tool use is a JSON loop run by this code, not a provider's native function calling.
"""

from __future__ import annotations

from pathlib import Path

from .llm import parse_json
from .recorder import now_iso
from .tools import ToolError

STANDARDS_PATH = Path(__file__).with_name("standards.md")


class StageFailed(Exception):
    """A stage cannot succeed within its retry limit."""


class StopRequested(Exception):
    """The user asked to stop this run."""


class RunContext:
    """Everything an agent needs from the run: state, recorder, models, tools and control hooks."""

    def __init__(self, run_id, state, recorder, router, cfg, run_dir, stop_check, set_status):
        self.run_id = run_id
        self.state = state
        self.recorder = recorder
        self.router = router
        self.cfg = cfg
        self.run_dir = Path(run_dir)
        self.toolbox = None
        self._stop_check = stop_check
        self._set_status = set_status

    def check_stop(self):
        if self._stop_check():
            raise StopRequested()

    def set_status(self, agent, role, model, status, task=""):
        self._set_status(agent, {
            "agent": agent, "role": role, "model": model, "status": status,
            "task": task, "run_id": self.run_id, "updated_at": now_iso(),
        })

    def add_usage(self, info):
        m = self.state["metrics"]
        m["llm_calls"] += 1
        m["prompt_tokens"] += info["prompt_tokens"]
        m["completion_tokens"] += info["completion_tokens"]
        m["latency_ms"] += info["latency_ms"]
        m["cost"] = round(m["cost"] + info["cost"], 6)
        self.recorder.event("llm_call", **info)


TOOL_PROTOCOL = """You act only through tools. Reply with ONE JSON object and nothing else:
{"actions": [{"tool": "<name>", "args": {...}}], "done": false, "summary": "<short progress note>"}

Tools:
- read_file {"path": "relative/path"}
- write_file {"path": "relative/path", "content": "full file content"}
- list_dir {"path": "relative/dir"}
- run_command {"command": "<allowlisted command, e.g. pytest -q>"}
- git_diff {}
- git_commit {"message": "short message"}

Tool results come back to you in the next message. When the task is finished, reply with "actions": [] and "done": true and a summary.
If a human decision is needed that the code cannot settle, reply instead with:
{"question": {"question": "...", "why": "...", "options": ["..."], "recommended": "..."}}"""

SPEC_SYSTEM = """You are the Planner in an automated software factory. Read the feature request and write a precise spec:
the goal, the required behaviour, testable acceptance criteria, and what is out of scope.
Ask a human only when the request is blocked or ambiguous in a way that changes the code. Do not ask about things you can decide.
Reply with ONE JSON object and nothing else:
{"spec": "<markdown spec>", "assumptions": ["<assumption you made>"]}
or {"question": {"question": "...", "why": "...", "options": ["..."], "recommended": "..."}}"""

PLAN_SYSTEM = """You are the Planner in an automated software factory. Break the spec into an ordered list of small tasks.
Each task must be implementable and verifiable on its own. Prefer the fewest tasks that cover the spec:
usually 1 to 3 for a small change, never more than 8. Do not add tasks that only verify or inspect
existing files; the gates already check the result.
Reply with ONE JSON object and nothing else:
{"tasks": [{"id": "T1", "title": "...", "description": "..."}]}
or {"question": {"question": "...", "why": "...", "options": ["..."], "recommended": "..."}}"""

IMPL_SYSTEM = """You are the Implementer in an automated software factory. You change the code in the repository workspace
to complete exactly ONE task. Keep changes minimal and in the style of the existing code.
Do not edit tests unless the task says so. The factory commits for you, so you do not need git_commit.
If a test command is given, run it before you finish and fix what you broke."""

TEST_SYSTEM = """You are the Tester in an automated software factory. Write or update automated tests that check the
acceptance criteria in the spec. Follow the repository's existing test layout. Do not change non-test source code.
Run the test command before you finish and report the result in your summary."""

REVIEW_SYSTEM = """You are the Reviewer in an automated software factory. Check the diff against the spec and the standards checklist.
Approve only if the diff implements the spec and meets every standard. Otherwise revise and give concrete, actionable reasons.
Reply with ONE JSON object and nothing else:
{"verdict": "approve" or "revise", "reasons": ["..."]}"""


def answers_block(answers):
    if not answers:
        return ""
    lines = [f"- {a['question']} -> {a['answer']} (decided by {a['decided_by']})" for a in answers]
    return "\nHuman answers and decisions so far:\n" + "\n".join(lines) + "\n"


def normalize_question(raw):
    if not isinstance(raw, dict):
        raw = {"question": str(raw)}
    options = [str(o) for o in (raw.get("options") or [])][:4]
    return {
        "question": str(raw.get("question") or "Decision needed"),
        "why": str(raw.get("why") or ""),
        "options": options,
        "recommended": str(raw.get("recommended") or (options[0] if options else "Use the simplest reasonable option")),
        "key": str(raw.get("key") or ""),
    }


def normalize_tasks(raw):
    if not isinstance(raw, list):
        return []
    tasks = []
    for i, item in enumerate(raw[:8], 1):
        if isinstance(item, dict) and item.get("title"):
            tasks.append({
                "id": str(item.get("id") or f"T{i}"),
                "title": str(item["title"]),
                "description": str(item.get("description") or ""),
            })
    return tasks


class Agent:
    name = "agent"
    role = "coder"
    allowed_tools = ("read_file", "write_file", "list_dir", "run_command", "git_diff", "git_commit")

    def __init__(self, ctx):
        self.ctx = ctx
        self.llm = ctx.router.get(self.role)

    def _status(self, status, task=""):
        self.ctx.set_status(self.name, self.role, self.llm.model, status, task)

    def _chat(self, messages, purpose):
        self.ctx.check_stop()
        text, info = self.llm.chat(messages, purpose=purpose)
        self.ctx.add_usage(info)
        self.ctx.recorder.event("exchange", agent=self.name, purpose=purpose,
                                prompt=messages[-1]["content"], reply=text)
        return text

    def _run_action(self, action):
        if not isinstance(action, dict):
            return "ERROR: each action must be an object"
        tool = str(action.get("tool") or "")
        if tool not in self.allowed_tools:
            return f"{tool or 'action'}: ERROR not allowed for {self.name}"
        try:
            return f"{tool}: {self.ctx.toolbox.execute(tool, action.get('args') or {})}"
        except ToolError as exc:
            return f"{tool}: ERROR {exc}"

    def _tool_loop(self, system, user, label):
        messages = [{"role": "system", "content": system + "\n\n" + TOOL_PROTOCOL},
                    {"role": "user", "content": user}]
        max_steps = int(self.ctx.cfg.get("max_agent_steps", 12))
        self._status("working", label)
        for step in range(max_steps):
            text = self._chat(messages, f"{self.name}:{label}:step{step}")
            messages.append({"role": "assistant", "content": text})
            try:
                obj = parse_json(text)
            except ValueError:
                messages.append({"role": "user",
                                 "content": "Your reply was not a single valid JSON object. Reply again with only the JSON object."})
                continue
            if not isinstance(obj, dict):
                messages.append({"role": "user", "content": "Reply with a JSON object, not a list or a string."})
                continue
            if obj.get("question"):
                self._status("waiting", label)
                return {"question": normalize_question(obj["question"])}
            actions = obj.get("actions") or []
            if not isinstance(actions, list):
                actions = []
            results = [self._run_action(a) for a in actions[:10]]
            if results:
                messages.append({"role": "user", "content": "Tool results:\n" + "\n\n".join(results)})
            if obj.get("done"):
                self._status("idle")
                return {"ok": True, "summary": str(obj.get("summary") or "")}
            if not actions:
                messages.append({"role": "user",
                                 "content": "You gave no actions and done is false. Take the next action, or set done to true if the task is finished."})
        self._status("idle")
        return {"ok": False, "summary": f"no completion after {max_steps} steps"}


class Planner(Agent):
    name = "planner"
    role = "coder"

    def run(self, mode, request, spec="", answers=None):
        """mode is 'spec' or 'plan'. Returns {'spec', 'assumptions'}, {'tasks'} or {'question'}."""
        if mode == "spec":
            system = SPEC_SYSTEM
            user = f"Feature request:\n{request}\n"
        else:
            system = PLAN_SYSTEM
            user = f"Feature request:\n{request}\n\nSpec:\n{spec}\n"
        user += answers_block(answers)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        self._status("working", mode)
        for attempt in range(3):
            text = self._chat(messages, f"planner.{mode}:try{attempt}")
            messages.append({"role": "assistant", "content": text})
            try:
                obj = parse_json(text)
            except ValueError:
                obj = None
            if isinstance(obj, dict) and obj.get("question"):
                self._status("waiting", mode)
                return {"question": normalize_question(obj["question"])}
            if isinstance(obj, dict) and mode == "spec":
                if isinstance(obj.get("spec"), str) and obj["spec"].strip():
                    self._status("idle")
                    return {"spec": obj["spec"].strip(),
                            "assumptions": [str(a) for a in (obj.get("assumptions") or [])]}
            elif isinstance(obj, dict):
                tasks = normalize_tasks(obj.get("tasks"))
                if tasks:
                    self._status("idle")
                    return {"tasks": tasks}
            messages.append({"role": "user",
                             "content": "Reply with the JSON object in the required shape, and nothing else."})
        self._status("idle")
        raise StageFailed(f"planner could not produce a valid {mode} after 3 attempts")


class Implementer(Agent):
    name = "implementer"
    role = "coder"

    def run(self, task, spec, answers=None, test_command=""):
        user = (f"Spec:\n{spec}\n\nTask {task['id']}: {task['title']}\n{task.get('description', '')}\n"
                f"\nTest command: {test_command or '(none)'}\n") + answers_block(answers)
        return self._tool_loop(IMPL_SYSTEM, user, f"impl-{task['id']}")


class Tester(Agent):
    name = "tester"
    role = "coder"

    def run(self, spec, request, test_command, answers=None):
        user = (f"Feature request:\n{request}\n\nSpec:\n{spec}\n\nTest command: {test_command}\n"
                ) + answers_block(answers)
        return self._tool_loop(TEST_SYSTEM, user, "tests")


class Reviewer(Agent):
    name = "reviewer"
    role = "reviewer"

    def run(self, diff, spec):
        """Single call, no tools: the reviewer reads the diff and returns a verdict."""
        standards = STANDARDS_PATH.read_text(encoding="utf-8")
        user = (f"Standards checklist:\n{standards}\n\nSpec:\n{spec}\n\n"
                f"Diff (may be truncated):\n{diff[:12000] or '(empty diff)'}")
        messages = [{"role": "system", "content": REVIEW_SYSTEM}, {"role": "user", "content": user}]
        self._status("working", "review")
        obj = {}
        for attempt in range(2):
            text = self._chat(messages, f"reviewer:review:try{attempt}")
            try:
                obj = parse_json(text)
            except ValueError:
                obj = {}
            if isinstance(obj, dict) and str(obj.get("verdict", "")).lower() in ("approve", "revise"):
                break
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": 'Your reply was not valid. Reply with ONE JSON object only: '
                                                        '{"verdict": "approve" or "revise", "reasons": ["..."]}'})
        verdict = str(obj.get("verdict", "")).lower() if isinstance(obj, dict) else ""
        if verdict not in ("approve", "revise"):
            verdict = "revise"
            reasons = ["reviewer reply did not contain a valid verdict"]
        else:
            reasons = [str(r) for r in (obj.get("reasons") or [])]
        self._status("idle")
        return {"verdict": verdict, "reasons": reasons}
