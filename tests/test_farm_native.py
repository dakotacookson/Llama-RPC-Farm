import os
import pytest

from farm_native import run_command


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell assertion")
def test_farm_native_runs_echo():
    out = run_command("printf 'hello'", "", 10)
    assert out["ok"] is True
    assert out["exit_code"] == 0
    assert out["output"] == "hello"


def test_farm_native_rejects_missing_cwd():
    out = run_command("echo hi", "/definitely/not/here", 5)
    assert out["ok"] is False
    assert "cwd" in out["error"]
