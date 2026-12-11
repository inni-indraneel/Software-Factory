import shlex
import subprocess
import sys

import pytest

from factory.config import load_config
from factory.llm import StubClient


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    """A small git repo with one passing test. The path contains a space on purpose."""
    path = tmp_path / "target repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "sample.py").write_text("def add(a, b):\n    return a + b\n")
    (path / "test_sample.py").write_text("from sample import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    git(path, "add", "-A")
    git(path, "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-qm", "init")
    return path


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path / "none.yaml")  # defaults from config.example.yaml
    c["targets"]["test_command"] = f"{shlex.quote(sys.executable)} -m pytest -q"
    c["targets"]["lint_command"] = ""
    return c


class Scripted(StubClient):
    """Stub client whose replies can be scripted per purpose prefix."""

    def __init__(self, role, replies):
        super().__init__(role)
        self.replies = replies

    def _reply(self, purpose):
        for prefix, queue in self.replies.items():
            if purpose.startswith(prefix) and queue:
                return queue.pop(0)
        return super()._reply(purpose)


class ScriptedRouter:
    def __init__(self, replies=None):
        self.replies = replies or {}
        self._clients = {}

    def get(self, role):
        if role not in self._clients:
            self._clients[role] = Scripted(role, self.replies)
        return self._clients[role]
