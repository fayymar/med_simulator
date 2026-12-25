"""Starts the fake services and the real backend on free local ports."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait(url, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if httpx.get(url, timeout=1).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"{url} did not start")


@pytest.fixture(scope="session")
def stack():
    fake_port, api_port = _free_port(), _free_port()
    fake = subprocess.Popen([sys.executable, "-m", "uvicorn", "tests.fakes.fake_services:app",
                             "--port", str(fake_port)], cwd=ROOT,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    env = {**os.environ,
           "SUPABASE_URL": f"http://127.0.0.1:{fake_port}", "SUPABASE_SERVICE_KEY": "sb_secret_test",
           "SUPABASE_SCHEMA": "medsim_en", "GROQ_API_KEY": "test",
           "GROQ_URL": f"http://127.0.0.1:{fake_port}/groq"}
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "api.main:app", "--port", str(api_port)],
                           cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait(f"http://127.0.0.1:{fake_port}/_db")
        _wait(f"http://127.0.0.1:{api_port}/health")
        yield {"api": f"http://127.0.0.1:{api_port}", "fake": f"http://127.0.0.1:{fake_port}"}
    finally:
        api.terminate()
        fake.terminate()


@pytest.fixture()
def fresh(stack):
    httpx.post(f"{stack['fake']}/_reset")
    return stack
