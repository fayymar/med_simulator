"""Runs the browser flow (desktop + iPhone 13, student and instructor) against the
fake stack. Needs Node and Playwright with Chromium."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).parent


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_student_and_instructor_flow(fresh, tmp_path):
    r = subprocess.run(["node", str(HERE / "student_flow.js")], capture_output=True, text=True,
                       env={**os.environ, "BASE_URL": fresh["api"], "SHOTS_DIR": str(tmp_path)}, timeout=300)
    print(r.stdout, r.stderr)
    assert r.returncode == 0 and "ALL OK" in r.stdout
