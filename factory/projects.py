"""Projects: a remote git repo the factory clones, builds from and pushes back to.

The access token is stored only in projects.json (file mode 0600). It is never returned by
the API, never written into a clone's git config, and never passed to an agent.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from .store import now_iso

ALLOWED_SCHEMES = {"https", "file"}  # https for real remotes, file:// for local testing


@dataclass
class Project:
    id: str
    name: str
    git_url: str
    username: str = ""
    token: str = ""
    problem_path: str | None = None
    test_command: str | None = None
    created_at: str = field(default_factory=now_iso)

    def public(self) -> dict:
        data = asdict(self)
        data.pop("token")
        data["has_token"] = bool(self.token)
        return data


def validate_git_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ALLOWED_SCHEMES:
        raise ValueError("Git URL must start with https:// (or file:// for a local repo).")
    if parsed.username or parsed.password:
        raise ValueError("Put the username and token in their own fields, not in the URL.")
    if parsed.scheme == "https" and not parsed.netloc:
        raise ValueError("Git URL is missing the host.")
    return url


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "project"


def redact(text: str, secret: str) -> str:
    return text.replace(secret, "[REDACTED]") if secret else text


class ProjectStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "projects.json"
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Project]:
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text())
        return {pid: Project(**p) for pid, p in data.items()}

    def _write(self, projects: dict[str, Project]) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({pid: asdict(p) for pid, p in projects.items()}, fh, indent=2)
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def list(self) -> list[Project]:
        return sorted(self._read().values(), key=lambda p: p.created_at)

    def get(self, project_id: str) -> Project | None:
        return self._read().get(project_id)

    def create(self, name: str, git_url: str, username: str = "", token: str = "",
               problem_path: str | None = None, test_command: str | None = None) -> Project:
        with self._lock:
            projects = self._read()
            base = slugify(name)
            pid, n = base, 2
            while pid in projects:
                pid, n = f"{base}-{n}", n + 1
            project = Project(
                id=pid, name=name.strip(), git_url=validate_git_url(git_url),
                username=username.strip(), token=token.strip(),
                problem_path=(problem_path or "").strip() or None,
                test_command=(test_command or "").strip() or None,
            )
            projects[pid] = project
            self._write(projects)
            return project

    def delete(self, project_id: str) -> bool:
        with self._lock:
            projects = self._read()
            if projects.pop(project_id, None) is None:
                return False
            self._write(projects)
            return True
