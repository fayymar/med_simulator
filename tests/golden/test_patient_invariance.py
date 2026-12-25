"""The AI patient's model-facing payload must not change (master prompt §2).

Re-captures the payloads through the real UI and backend against the fake stack
and compares them with the committed digests. Regenerate the digests ONLY for an
approved change: UPDATE_GOLDEN=1 pytest tests/golden
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.golden.digests import digest

HERE = Path(__file__).parent
DIGESTS = HERE / "patient_payload_digests.json"
PRIVATE = HERE / "private"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_patient_payloads_unchanged(fresh):
    PRIVATE.mkdir(exist_ok=True)
    out = PRIVATE / "patient_payloads.json"
    r = subprocess.run(["node", str(HERE / "capture_patient_payloads.js")], capture_output=True, text=True,
                       env={**os.environ, "BASE_URL": fresh["api"], "FAKE_URL": fresh["fake"], "OUT": str(out)},
                       timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    got = [digest(e) for e in json.loads(out.read_text())]
    if os.environ.get("UPDATE_GOLDEN") == "1":
        DIGESTS.write_text(json.dumps(got, indent=1) + "\n")
    expected = json.loads(DIGESTS.read_text())
    assert got == expected
