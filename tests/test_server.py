import yaml
from fastapi.testclient import TestClient

from factory.config import ROOT
from factory.server import create_app


def test_dashboard_api_smoke(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump({"runs_dir": str(tmp_path / "runs")}))
    monkeypatch.setenv("FACTORY_CODER_MODEL", "qwen2.5-coder:14b")
    app = create_app(config_path=cfg_path, dry_run=True, start_ticker=False)
    client = TestClient(app)

    page = client.get("/")
    assert page.status_code == 200 and "Software Factory" in page.text

    overview = client.get("/api/overview").json()
    assert overview["status"] == "idle"
    assert client.get("/api/models").status_code == 200
    assert client.get("/api/agents").json()[0]["agent"] == "planner"
    assert client.get("/api/runs/does-not-exist").status_code == 404


def test_answer_unknown_question_is_404(tmp_path):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump({"runs_dir": str(tmp_path / "runs")}))
    client = TestClient(create_app(config_path=cfg_path, dry_run=True, start_ticker=False))
    response = client.post("/api/questions/nope-q1/answer", json={"answer": "x"})
    assert response.status_code == 404


def test_project_root_is_factory_folder():
    assert (ROOT / "factory" / "orchestrator.py").exists()
