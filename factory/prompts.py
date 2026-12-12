"""Role prompts and parsers for agent output."""

from __future__ import annotations

import json
import re

RULES = (
    "Rules: work only inside the current directory. Do not run git commit, git push or "
    "change branches; the factory commits for you. Do not ask questions; nobody will answer."
)


def planner(request: str, repo_map: str, standards: str, test_command: str | None) -> str:
    return f"""You are the PLANNER in an autonomous software factory.

Feature request:
{request}

Codebase overview:
{repo_map}

Test command: {test_command or "unknown"}

Engineering standards:
{standards}

Read the relevant files, then reply with ONLY a JSON object in a ```json block:
{{"summary": "one paragraph", "files": ["paths you expect to change or create"],
 "acceptance_criteria": ["observable behaviours"], "test_plan": ["tests to add"]}}

Do not modify any files. {RULES}"""


def tester(request: str, plan: dict, test_command: str | None) -> str:
    return f"""You are the TEST WRITER in an autonomous software factory.

Feature request:
{request}

Plan:
{json.dumps(plan, indent=2)}

Write ONLY tests: automated tests for every acceptance criterion, using the repo's existing
test framework, folder layout and naming.

Do NOT write application code: no servers, routes, models, components, services or business
logic. The Implementer does that next. If the project has no test setup yet, create only what
is needed to run tests: the test runner config and a test script (package.json "test",
pytest config, or a Makefile `test` target) at the repo root or in each package folder.
The tests are expected to fail until the feature exists; do not try to make them pass, and do
not install the whole application. Write the test files, then stop. Test command:
{test_command or "unknown (create the test script described above)"}.
{RULES}"""


def implementer(request: str, plan: dict, test_command: str | None, feedback: str,
                attempt: int) -> str:
    fb = f"\nThe previous attempt failed. Fix these problems:\n{feedback}\n" if feedback else ""
    run_hint = (f"Run `{test_command}` yourself before finishing." if test_command else
                "The factory cannot find a test command yet: make sure the tests can run "
                "(a test script at the repo root, or in each package folder such as backend/ "
                "and frontend/), and run them yourself before finishing.")
    return f"""You are the IMPLEMENTER in an autonomous software factory (attempt {attempt}).

Feature request:
{request}

Plan:
{json.dumps(plan, indent=2)}
{fb}
Implement the feature so the whole test suite passes, including the new tests. {run_hint} Do not delete, skip or weaken tests.
Follow the existing code style. {RULES}"""


def reviewer(request: str, plan: dict, diff_text: str, standards: str) -> str:
    return f"""You are the REVIEWER in an autonomous software factory. The tests already pass.

Feature request:
{request}

Plan:
{json.dumps(plan, indent=2)}

Engineering standards:
{standards}

Diff:
{diff_text}

Check the diff against the request and the standards. Do not modify any files.
Reply with ONLY a JSON object in a ```json block:
{{"verdict": "pass" or "fail", "issues": ["specific problems that must be fixed"]}}
Use "fail" only for real problems: missing behaviour, broken standards, or unsafe code."""


def change_request(text: str, base_branch: str, problem_path: str | None) -> str:
    """The task for a change request on a project that already exists."""
    spec = f" The original problem statement is in `{problem_path}`." if problem_path else ""
    return (
        f"CHANGE REQUEST on an existing project. This repository already contains the project "
        f"built so far (branch `{base_branch}`).{spec} Read the existing code first. Keep "
        f"everything that works, change only what this request needs, and keep all existing "
        f"tests passing.\n\nChange request:\n{text}"
    )


def browser_tester(task: str, plan: dict, browser_path: str | None, has_setup: bool,
                   example: str) -> str:
    """The prompt for the Playwright (browser) tester."""
    browser = (f"A browser is installed at {browser_path}. The environment variable "
               "PLAYWRIGHT_CHROME_EXECUTABLE already points to it; use it as in the example "
               "and never run `npx playwright install` (it downloads a browser)."
               if browser_path else
               "Use Playwright's own Chromium; do not run `npx playwright install`.")
    setup = ("A Playwright setup already exists: read it and add tests for acceptance "
             "criteria that are not covered yet." if has_setup else
             "There is no Playwright setup yet: create `playwright.config.js` (see the example) "
             "and an `e2e/` folder with the tests, and add `@playwright/test` to the "
             "devDependencies of the package that holds the UI.")
    return f"""You are the BROWSER TESTER in an autonomous software factory. The application
is built and its unit tests pass. Your job is to test it the way a user does, in a real
headless browser, with Playwright.

Feature request:
{task}

Plan:
{json.dumps(plan, indent=2)}

{setup}

How to work:
1. Read the application code to learn its pages, buttons, labels, routes and API ports.
2. Write Playwright tests (folder `e2e/`) that cover each acceptance criterion through the UI:
   open the page, click, type, and assert on what the user sees. Prefer role/label/text
   locators over CSS paths. Each test starts from a clean state.
3. The config must start every server the app needs with `webServer` and wait for its port.
   NEVER hardcode ports. The factory gives you free ones in E2E_WEB_PORT (the page) and
   E2E_API_PORT (the API): read them from process.env in the config and in the tests. Port 5000
   is used by macOS AirPlay and 3000 is often busy, so a hardcoded port fails. Give each
   server its port, and the frontend the API's address, through the environment variables the
   app itself reads (look in the code; the example shows the usual ones).
4. Run the tests yourself: `npx playwright test --reporter=line` (from the folder that holds
   the config). If a test fails because of a mistake in the TEST (a wrong selector, wrong
   timing), fix the test. If it fails because the APP is wrong, leave the test as it is: it
   has found a real bug, and the implementer will be told to fix it.
5. Do NOT change application code, and do not weaken a test to make it pass.

{browser}

Example playwright.config.js (adapt the ports and start commands to this app):
{example}
{RULES}"""


FINALIZE_PLAN = """Stop reading files and do not use any more tools. Using what you have
already learned, reply now with ONLY the plan as a JSON object in a ```json block:
{"summary": "...", "files": ["..."], "acceptance_criteria": ["..."], "test_plan": ["..."]}"""

FINALIZE_REVIEW = """Do not use any more tools. Reply now with ONLY your verdict as a JSON
object in a ```json block: {"verdict": "pass" or "fail", "issues": ["..."]}"""


_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _close_truncated(raw: str) -> str:
    """Append the brackets a small model forgot, e.g. '{"verdict":"pass","issues":[]'."""
    stack: list[str] = []
    in_str = escaped = False
    for ch in raw:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    return raw + ('"' if in_str else "") + "".join(reversed(stack))


def extract_json(text: str) -> dict | None:
    """Find a JSON object in agent output: fenced blocks first, then the outermost braces,
    then a repaired version of a reply that was cut off before its closing brackets."""
    candidates = [m.group(1) for m in _JSON_BLOCK.finditer(text)]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    if start != -1:
        candidates.insert(0, _close_truncated(text[start:].rstrip().rstrip("`").rstrip()))
    for raw in reversed(candidates):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _str_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [value]
    return []


def parse_plan(text: str, request: str) -> dict:
    data = extract_json(text) or {}
    plan = {
        "summary": str(data.get("summary") or "").strip() or request,
        "files": _str_list(data.get("files")),
        "acceptance_criteria": _str_list(data.get("acceptance_criteria")) or [request],
        "test_plan": _str_list(data.get("test_plan")),
    }
    plan["parsed"] = bool(data)
    return plan


def parse_review(text: str) -> dict:
    data = extract_json(text)
    if not data or str(data.get("verdict", "")).lower() not in {"pass", "fail"}:
        return {"verdict": "inconclusive", "issues": [], "raw": text[-1500:]}
    return {"verdict": str(data["verdict"]).lower(), "issues": _str_list(data.get("issues"))}
