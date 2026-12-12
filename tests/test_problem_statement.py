import io
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from factory.pipeline import problem_title
from factory.repo import ProblemStatementError, extract_pdf_text, find_problem_statement
from factory.server import create_app

from .conftest import FakeRunner, review_pass
from .test_projects import impl_mul, plan_mul, write_mul_tests


def make_pdf(pages: list[list[str]]) -> bytes:
    """A minimal valid PDF with real text (Helvetica), one list of lines per page."""
    objects: list[bytes] = []
    n_pages = len(pages)
    font_id = 3 + 2 * n_pages
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n_pages))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    for i, lines in enumerate(pages):
        esc = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines]
        stream = ("BT /F1 12 Tf 14 TL 72 720 Td "
                  + " ".join(f"({ln}) Tj T*" for ln in esc) + " ET").encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode())
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % num + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
              % (len(objects) + 1, xref))
    return out.getvalue()


def blank_pdf() -> bytes:
    """Like a scanned document: pages, but no text layer."""
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


SPEC_PAGES = [
    ["Calculator Service", "Build a Python module calc.py."],
    ["Requirements", "mul(a, b) returns the product of a and b."],
]


def test_extracts_text_from_every_page(tmp_path):
    pdf = tmp_path / "spec.pdf"
    pdf.write_bytes(make_pdf(SPEC_PAGES))
    text = extract_pdf_text(pdf)
    assert "[page 1]\nCalculator Service" in text
    assert "[page 2]" in text and "returns the product" in text
    assert problem_title(text, "spec.pdf") == "Calculator Service"


def test_named_pdf_beats_readme(tmp_path):
    (tmp_path / "README.md").write_text("# Boilerplate readme\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "Problem Statement.pdf").write_bytes(make_pdf(SPEC_PAGES))
    path, text = find_problem_statement(tmp_path)
    assert path == "docs/Problem Statement.pdf" and "Calculator Service" in text


def test_markdown_statement_still_wins_over_pdf(tmp_path):
    (tmp_path / "PROBLEM.md").write_text("# From markdown\n")
    (tmp_path / "requirements.pdf").write_bytes(make_pdf(SPEC_PAGES))
    assert find_problem_statement(tmp_path)[0] == "PROBLEM.md"


def test_only_pdf_is_used_even_without_a_hint_in_its_name(tmp_path):
    (tmp_path / "Brief-v2-final.PDF").write_bytes(make_pdf(SPEC_PAGES))  # "brief" hint
    (tmp_path / "x").mkdir()
    assert find_problem_statement(tmp_path)[0] == "Brief-v2-final.PDF"
    (tmp_path / "Brief-v2-final.PDF").rename(tmp_path / "doc.pdf")
    assert find_problem_statement(tmp_path)[0] == "doc.pdf"


def test_several_unnamed_pdfs_ask_for_the_file(tmp_path):
    (tmp_path / "a.pdf").write_bytes(make_pdf(SPEC_PAGES))
    (tmp_path / "b.pdf").write_bytes(make_pdf(SPEC_PAGES))
    with pytest.raises(ProblemStatementError, match="Set the problem statement file"):
        find_problem_statement(tmp_path)


def test_scanned_pdf_is_an_error_not_a_silent_readme_fallback(tmp_path):
    (tmp_path / "README.md").write_text("# Boilerplate readme\n")
    (tmp_path / "problem.pdf").write_bytes(blank_pdf())
    with pytest.raises(ProblemStatementError, match="scanned"):
        find_problem_statement(tmp_path)


def test_corrupt_pdf_and_binary_files_are_refused(tmp_path):
    (tmp_path / "problem.pdf").write_bytes(b"not really a pdf")
    with pytest.raises(ProblemStatementError, match="Could not read problem.pdf"):
        find_problem_statement(tmp_path)
    (tmp_path / "spec.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    with pytest.raises(ProblemStatementError, match="binary"):
        find_problem_statement(tmp_path, preferred="spec.png")


def test_configured_pdf_path(tmp_path):
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "v1.pdf").write_bytes(make_pdf(SPEC_PAGES))
    path, text = find_problem_statement(tmp_path, preferred="specs/v1.pdf")
    assert path == "specs/v1.pdf" and "product" in text
    with pytest.raises(ProblemStatementError, match="not in the repo"):
        find_problem_statement(tmp_path, preferred="specs/missing.pdf")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_project_run_builds_from_a_pdf_only_repo(config, tmp_path):
    seed = tmp_path / "seed"
    (seed / "docs").mkdir(parents=True)
    (seed / "docs" / "Problem Statement.pdf").write_bytes(make_pdf(SPEC_PAGES))
    (seed / "conftest.py").write_text("")
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "add", "-A")
    _git(seed, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "spec")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(remote))

    runner = FakeRunner(planner=plan_mul, tester=write_mul_tests, implementer=impl_mul,
                        reviewer=review_pass)
    app = create_app(config, runner=runner, start_worker=False)
    client = TestClient(app)
    pid = client.post("/api/projects", json={
        "name": "PDF project", "git_url": f"file://{remote}",
        "test_command": f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider",
    }).json()["id"]
    run_id = client.post(f"/api/projects/{pid}/runs", json={}).json()["id"]
    app.state.worker.drain()
    run = client.get(f"/api/runs/{run_id}").json()

    assert run["status"] == "done", run["error"]
    assert run["problem_path"] == "docs/Problem Statement.pdf"
    assert run["title"] == "Calculator Service"
    planner_prompt = next(p for r, p in runner.calls if r == "planner")
    assert "returns the product of a and b" in planner_prompt
    assert "do not try to open the PDF" in planner_prompt
    assert run["pushed"] is True
