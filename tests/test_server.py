"""Chạy: pip install -e . pytest && pytest -q"""
import asyncio
import json
import os
import sys
import tempfile

# Phải đặt env TRƯỚC khi import server
WS = tempfile.mkdtemp()
os.environ.update(MCP_WORKSPACE=WS, MCP_ALLOW_WRITE="1", MCP_TEST_TIMEOUT="3")
for key in ("STT_CACHE", "STT_MEMORY", "STT_CHECKPOINT"):
    os.environ[key] = tempfile.mkdtemp()

import pytest
from pathlib import Path

from sieu_tri_tue import server as s

ROOT = Path(WS)


def write(name, text):
    (ROOT / name).write_bytes(text.encode("utf-8"))
    return name


def test_compress_and_checkpoint_no_recursion():
    msgs = [{"role": "user", "content": "xin chao " * 200}] * 6
    assert s.aggressive_compress(msgs)["new_tokens"] > 0
    cp = s.create_checkpoint(msgs)
    assert s.load_checkpoint(cp["checkpoint_id"])["messages"]
    assert s.create_checkpoint([])["compressed_tokens"] == 0


def test_checkpoint_id_rejects_path():
    assert "error" in s.load_checkpoint("../../secretfile")
    assert "error" in s.load_checkpoint("*")


SAMPLES = {
    "a.py": ("class Player:\n    @property\n    def hp(self):\n        return 1\n", "Player.hp"),
    "a.js": ("export const jump = (h) => {\n  return h;\n};\nclass P {\n  update(dt) {}\n}\n"
             "module.exports.run = function () {};\n", "P.update"),
    "a.ts": ("interface Hero { hp: number }\nexport function spawn<T>(x: T): T {\n  return x;\n}\n", "spawn"),
    "a.tsx": ("export const App = () => <div>hi</div>;\n", "App"),
    "a.cs": ("\ufeffnamespace G {\n  public class Enemy {\n    public int Hp { get; set; }\n"
             "    void Update() {\n    }\n  }\n}\n", "Enemy.Update"),
}


@pytest.mark.parametrize("name", SAMPLES)
def test_outline_and_load_symbol(name):
    src, symbol = SAMPLES[name]
    write(name, src)
    assert any(line.endswith(" " + symbol) for line in s.outline_file(name)["outline"])
    got = s.load_symbol(name, symbol)
    assert got["symbol"] == symbol and symbol.split(".")[-1] in got["code"]


def test_arrow_const_and_decorator_keep_first_line():
    write("b.js", SAMPLES["a.js"][0])
    assert s.load_symbol("b.js", "jump")["code"].startswith("export const jump")
    write("b.py", SAMPLES["a.py"][0])
    assert "@property" in s.load_symbol("b.py", "hp")["code"]


def test_outline_unsupported():
    write("x.txt", "hi")
    assert "error" in s.outline_file("x.txt")


def test_read_lines():
    write("n.txt", "".join(f"dong {i}\n" for i in range(1, 1001)))
    got = s.read_lines("n.txt", 10, 12)
    assert got["content"] == "10: dong 10\n11: dong 11\n12: dong 12" and got["total_lines"] == 1000
    assert len(s.read_lines("n.txt")["content"].splitlines()) == 400
    assert "error" in s.read_lines("n.txt", 5, 2)


def test_edit_file_keeps_crlf_and_requires_unique():
    write("e.txt", "a\r\nb\r\na\r\n")
    with pytest.raises(ValueError):
        s.edit_file("e.txt", "a", "z")
    with pytest.raises(ValueError):
        s.edit_file("e.txt", "khong co", "z")
    s.edit_file("e.txt", "a\nb", "x\ny")
    assert (ROOT / "e.txt").read_bytes() == b"x\r\ny\r\na\r\n"
    with pytest.raises(PermissionError):
        s.edit_file("../ngoai.txt", "a", "b")
    with pytest.raises(PermissionError):
        s.edit_file(".env", "a", "b")


def test_edit_file_disabled(monkeypatch):
    monkeypatch.setattr(s, "ALLOW_WRITE", False)
    with pytest.raises(PermissionError):
        s.edit_file("e.txt", "a", "b")


def test_search_regex_ext_context():
    write("s1.js", "one\nhp = 10\nthree\n")
    write("s2.md", "hp = 20\n")
    got = s.search_in_files(r"HP = \d+", regex=True, ignore_case=True, extensions=["js"], context=1)
    assert [g for g in got if g.startswith("s1.js")] == ["s1.js-1- one", "s1.js:2: hp = 10", "s1.js-3- three"]
    assert not any(g.startswith("s2.md") for g in got)
    assert s.search_in_files("hp = 20", path="s2.md") == ["s2.md:1: hp = 20"]


def run(name=""):
    return asyncio.run(s.run_tests(name))


def test_run_tests(monkeypatch):
    py = sys.executable
    monkeypatch.setenv("MCP_AUTH_TOKEN", "bi-mat")
    monkeypatch.setenv("MCP_TEST_COMMANDS", json.dumps({
        "ok": [py, "-c", "import os; print(os.environ.get('MCP_AUTH_TOKEN'))"],
        "bad": [py, "-c", "print('noise\\n'*500); assert False, 'hong roi'"],
        "slow": [py, "-c", "import time; time.sleep(30)"],
    }))
    assert run()["available"] == ["bad", "ok", "slow"]
    assert run("rm -rf /")["available"]
    assert run("ok") == {"status": "passed", "exit_code": 0, "output": "None"}
    bad = run("bad")
    assert bad["status"] == "failed" and "hong roi" in bad["output"] and len(bad["output"]) < 1000
    assert run("slow")["status"] == "timeout"


def test_read_file_smart_bao_ro_khi_cat_ngan():
    write("dai.txt", "dong noi dung\n" * 400)
    for _ in range(2):  # lần đầu và lần trúng cache
        out = s.read_file_smart("dai.txt")
        assert out["truncated"] and "CẮT NGẮN" in out["note"]
