"""Cần Postgres thật: TEST_DATABASE_URL=... pytest tests/test_store.py"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

URL = os.getenv("TEST_DATABASE_URL")
SRC = str(Path(__file__).parent.parent / "src")


def run(code, tmp, url):
    env = {**os.environ, "PYTHONPATH": SRC, "DATABASE_URL": url, "MCP_WORKSPACE": str(tmp),
           **{k: str(tmp / k) for k in ("STT_CACHE", "STT_MEMORY", "STT_CHECKPOINT")}}
    return subprocess.run([sys.executable, "-c", "from sieu_tri_tue import server as s\n" + code],
                          env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(not URL, reason="chưa có TEST_DATABASE_URL")
def test_bo_nho_con_lai_sau_khi_mat_dia(tmp_path):
    a = run("s.memory_add('decisions', 'ghi-nho-ben-vung')\n"
            "print(s.create_checkpoint([{'role':'user','content':'chao'}])['checkpoint_id'])", tmp_path / "a", URL)
    assert a.returncode == 0, a.stderr
    cp = a.stdout.strip().splitlines()[-1]
    b = run(f"print(s.memory.get_summary()); print(s.load_checkpoint('{cp}')['id'])", tmp_path / "moi", URL)
    assert "ghi-nho-ben-vung" in b.stdout and cp in b.stdout, b.stderr


def test_db_hong_thi_khong_khoi_dong_va_khong_lo_mat_khau(tmp_path):
    pytest.importorskip("psycopg")
    r = run("", tmp_path, "postgresql://u:matkhau123@127.0.0.1:1/x")
    assert r.returncode != 0 and "matkhau123" not in r.stderr
