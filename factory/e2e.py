"""Browser (end-to-end) testing with Playwright: what to detect and what to run.

The factory never downloads a browser. Playwright drives an installed Chrome/Chromium/Edge
(passed to the tests as PLAYWRIGHT_CHROME_EXECUTABLE) or a Playwright browser that is already
cached. With neither, the stage is skipped with a clear hint instead of failing the run.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
from dataclasses import dataclass
from pathlib import Path

from .repo import SKIP_DIRS

PLAYWRIGHT_CONFIGS = ("playwright.config.js", "playwright.config.ts", "playwright.config.mjs",
                      "playwright.config.cjs")

# Dependencies that mean "this project has a UI that runs in a browser".
UI_DEPS = {"react", "react-dom", "react-scripts", "vue", "nuxt", "svelte", "@sveltejs/kit",
           "@angular/core", "next", "preact", "solid-js", "vite", "gatsby", "astro", "lit"}
HTML_ENTRY_POINTS = ("index.html", "public/index.html", "src/index.html", "static/index.html")

BROWSER_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium",
    "/usr/bin/chromium-browser", "/usr/bin/microsoft-edge",
)
BROWSER_COMMANDS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                    "microsoft-edge")

NO_BROWSER_HINT = (
    "No browser is available for browser tests. Install Google Chrome, or set "
    "`e2e_browser_path` in config.yaml, or run `npx playwright install chromium` once "
    "(that downloads about 150 MB, so the factory never does it on its own)."
)


def _project_dirs(workdir: Path) -> list[Path]:
    """The repo root, then each real folder one level down (backend/, frontend/, ...)."""
    subs = [p for p in sorted(workdir.iterdir())
            if p.is_dir() and not p.name.startswith(".") and p.name not in SKIP_DIRS]
    return [workdir, *subs]


def _deps(folder: Path) -> set[str]:
    try:
        data = json.loads((folder / "package.json").read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    return set(data.get("dependencies", {})) | set(data.get("devDependencies", {}))


def looks_like_web_app(workdir: Path) -> bool:
    """A UI framework dependency, or an HTML entry point, at the root or one folder down."""
    for folder in _project_dirs(workdir):
        if _deps(folder) & UI_DEPS:
            return True
        if any((folder / entry).is_file() for entry in HTML_ENTRY_POINTS):
            return True
    return False


def find_playwright_setup(workdir: Path) -> Path | None:
    """The folder that holds a Playwright config (root first, then one folder down)."""
    for folder in _project_dirs(workdir):
        if any((folder / name).is_file() for name in PLAYWRIGHT_CONFIGS):
            return folder
    return None


def system_browser(configured: str | None = None) -> str | None:
    """Path to an installed Chromium-family browser, or None."""
    for candidate in (configured, os.environ.get("PLAYWRIGHT_CHROME_EXECUTABLE")):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    for path in BROWSER_PATHS:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    for name in BROWSER_COMMANDS:
        found = shutil.which(name)
        if found:
            return found
    return None


def has_cached_playwright_browser() -> bool:
    """A Chromium that Playwright downloaded earlier (this module never downloads one)."""
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
             str(Path.home() / "Library" / "Caches" / "ms-playwright"),
             str(Path.home() / ".cache" / "ms-playwright")]
    for root in roots:
        if root and Path(root).is_dir() and any(
                p.name.startswith("chromium") for p in Path(root).iterdir()):
            return True
    return False


def free_port() -> int:
    """A port nothing is listening on right now (the OS picks it)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class BrowserSetup:
    ok: bool
    env: dict[str, str]
    path: str | None
    hint: str = ""


def browser_setup(configured: str | None = None) -> BrowserSetup:
    """Environment for browser tests: the browser to use, and free ports for the app. Fixed
    ports fail on a Mac (5000 is AirPlay) or when something is left running on 3000."""
    path = system_browser(configured)
    env = {"PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1",  # npm installs must not fetch browsers
           "E2E_WEB_PORT": str(free_port()), "E2E_API_PORT": str(free_port())}
    if path:
        env["PLAYWRIGHT_CHROME_EXECUTABLE"] = path
        return BrowserSetup(True, env, path)
    if has_cached_playwright_browser():
        return BrowserSetup(True, env, None)
    return BrowserSetup(False, env, None, NO_BROWSER_HINT)


def run_command(workdir: Path, setup_dir: Path) -> str:
    """Install the Playwright test runner into the project if it is missing, then run every
    browser test once, headless. The tests' own config starts the app (webServer)."""
    rel = setup_dir.resolve().relative_to(workdir.resolve())
    prefix = "" if str(rel) == "." else f"cd {shlex.quote(str(rel))} && "
    return (f"{prefix}([ -d node_modules/@playwright/test ] || "
            "npm install --no-audit --no-fund --silent --save-dev @playwright/test) "
            "&& npx playwright test --reporter=line")


CONFIG_EXAMPLE = """\
// playwright.config.js  (CommonJS; use `import` syntax if the project uses ES modules)
const { defineConfig } = require('@playwright/test');

// Free ports chosen by the factory for every run. Never hardcode ports: 5000 is taken by
// macOS AirPlay and 3000 is often busy.
const WEB = process.env.E2E_WEB_PORT || '4173';
const API = process.env.E2E_API_PORT || '4174';

module.exports = defineConfig({
  testDir: './e2e',
  timeout: 30000,
  retries: 0,
  workers: 1,
  use: {
    headless: true,
    baseURL: `http://localhost:${WEB}`,
    // Use the browser the factory found on this machine; never download one.
    launchOptions: process.env.PLAYWRIGHT_CHROME_EXECUTABLE
      ? { executablePath: process.env.PLAYWRIGHT_CHROME_EXECUTABLE } : {},
  },
  // Start every server the app needs and wait for its port; never reuse a running one.
  // Hand each server its port and the API URL through the app's own environment variables
  // (read the code to find their names; the names below suit an Express API + React app).
  webServer: [
    { command: 'npm start --prefix backend', port: Number(API), reuseExistingServer: false,
      timeout: 120000, stdout: 'pipe', stderr: 'pipe', env: { PORT: API } },
    { command: 'npm start --prefix frontend', port: Number(WEB), reuseExistingServer: false,
      timeout: 120000, stdout: 'pipe', stderr: 'pipe',  // pipe: a server that dies says why
      env: { BROWSER: 'none', PORT: WEB, REACT_APP_API_URL: `http://localhost:${API}/api` } },
  ],
});
"""
