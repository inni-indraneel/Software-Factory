from fastapi.testclient import TestClient

from factory.server import create_app

from .conftest import FakeRunner, implement_ok, plan_ok, review_pass, write_tests


def _client(config):
    runner = FakeRunner(planner=plan_ok, tester=write_tests, implementer=implement_ok,
                        reviewer=review_pass)
    app = create_app(config, runner=runner, start_worker=False)
    return app, TestClient(app)


def test_create_list_and_process_run(config, target_repo):
    app, client = _client(config)
    res = client.post("/api/runs", json={"repo": str(target_repo), "request": "Add mul"})
    assert res.status_code == 201
    run_id = res.json()["id"]
    assert res.json()["status"] == "queued"

    assert [r["id"] for r in client.get("/api/runs").json()] == [run_id]

    app.state.worker.drain()
    detail = client.get(f"/api/runs/{run_id}").json()
    assert detail["status"] == "done"
    assert any(e["type"] == "run_done" for e in detail["events"])
    assert client.get(f"/api/runs/{run_id}/report").status_code == 200


def test_rejects_non_git_repo(config, tmp_path):
    _, client = _client(config)
    res = client.post("/api/runs", json={"repo": str(tmp_path), "request": "Add mul"})
    assert res.status_code == 400


def test_serves_board(config):
    _, client = _client(config)
    res = client.get("/")
    assert res.status_code == 200 and "Software Factory" in res.text


def test_restart_marks_running_runs_interrupted(config, target_repo):
    app, client = _client(config)
    run_id = client.post("/api/runs", json={"repo": str(target_repo), "request": "x y z"}).json()["id"]
    store = app.state.store
    run = store.load(run_id)
    run.status = "running"
    store.save(run)

    _, client2 = _client(config)
    assert client2.get(f"/api/runs/{run_id}").json()["status"] == "failed"
