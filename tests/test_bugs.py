"""Test tái hiện lỗi. test_loi_* phải FAIL ở bản gốc; test_ok_* là đối chứng.

Chạy:  pip install pytest && pytest tests -q
Chạy trên bản khác:  STT_SRC=/duong/dan/src pytest tests -q
"""
import asyncio, importlib, json, os, subprocess, sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC = Path(os.getenv("STT_SRC") or Path(__file__).resolve().parent.parent / "src").resolve()
sys.dont_write_bytecode = True
MSGS = [{"role": "user", "content": f"tin {i} " + "x" * 3000} for i in range(10)]


@pytest.fixture
def e(tmp_path, monkeypatch):
    """Mỗi test một workspace + cache + memory sạch, import lại module."""
    ws = tmp_path / "ws"
    ws.mkdir()
    for k, v in dict(MCP_WORKSPACE=ws, STT_CACHE=tmp_path / "cache", STT_MEMORY=tmp_path / "mem",
                     STT_CHECKPOINT=tmp_path / "cp", MCP_ALLOW_WRITE=1, PYTHONDONTWRITEBYTECODE=1).items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.syspath_prepend(str(SRC))
    for name in [m for m in sys.modules if m.split(".")[0] == "sieu_tri_tue"]:
        del sys.modules[name]
    s = importlib.import_module("sieu_tri_tue.server")
    return SimpleNamespace(s=s, t=sys.modules["sieu_tri_tue.token_core"], ws=ws, tmp=tmp_path)


@pytest.fixture
def unblocked(e, monkeypatch):
    """Né lỗi đệ quy để lộ các lỗi nằm phía sau nó."""
    monkeypatch.setattr(e.s, "aggressive_compress", e.t.aggressive_compress, raising=False)
    return e


def git(ws, *args):
    subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


def expire_cache(e):
    for entry in e.t.cache._index.values():
        entry["created_at"] = 0
    e.t.cache._save()


# ---------- Sập ----------
def test_loi_chay_theo_readme(e):
    r = subprocess.run([sys.executable, str(SRC / "sieu_tri_tue" / "server.py")],
                       input=b"", capture_output=True, timeout=30, cwd=e.tmp)
    assert r.returncode == 0, r.stderr.decode(errors="replace").strip().splitlines()[-1]

def test_loi_create_checkpoint_de_quy(e):
    assert "checkpoint_id" in e.s.create_checkpoint(MSGS)

def test_loi_checkpoint_messages_rong(unblocked):
    assert "checkpoint_id" in unblocked.s.create_checkpoint([])


# ---------- Bảo mật ----------
@pytest.mark.parametrize("kind", ["tuong_doi", "tuyet_doi"])
def test_loi_load_checkpoint_doc_file_ngoai(e, kind):
    (e.tmp / "rieng.json").write_text('{"bi_mat": 1}')
    ref = "../rieng" if kind == "tuong_doi" else str(e.tmp / "rieng")
    assert "bi_mat" not in e.s.load_checkpoint(ref)

def test_loi_load_checkpoint_nhan_dau_sao(e):
    (e.t.CHECKPOINT_DIR / "abcd1234.json").write_text('{"id": "abcd1234"}')
    assert "error" in e.s.load_checkpoint("*")

def test_loi_git_diff_lo_env(e):
    (e.ws / ".env").write_text("KEY=cu\n")
    (e.ws / "a.txt").write_text("cu\n")
    git(e.ws, "init", "-q"); git(e.ws, "add", "-A"); git(e.ws, "commit", "-qm", "1")
    (e.ws / ".env").write_text("KEY=LO_ROI\n")
    (e.ws / "a.txt").write_text("moi\n")
    out = e.s.git_diff()
    assert "+moi" in out and "LO_ROI" not in out

def test_loi_doc_duoc_prod_env(e):
    (e.ws / "prod.env").write_text("K=1")
    with pytest.raises(PermissionError):
        e.s.read_file_safe("prod.env")


# ---------- Mất dữ liệu ----------
def test_loi_checkpoint_mat_lich_su_khi_cache_het_han(unblocked):
    s = unblocked.s
    cp = s.create_checkpoint(MSGS)
    expire_cache(unblocked)
    ref = s.load_checkpoint(cp["checkpoint_id"])["refs"][0]
    assert "content" in s.retrieve_content(ref)

def test_loi_memory_hong_bi_ghi_de(e):
    e.t.memory.file.write_text("{hong")
    m = e.t.ProjectMemory()
    m.add("notes", "moi")
    assert any(p.read_text() == "{hong" for p in e.t.MEMORY_DIR.iterdir())

def test_loi_memory_2_tien_trinh_ghi_de_nhau(e):
    a, b = e.t.ProjectMemory(), e.t.ProjectMemory()
    a.add("bugs", "tu A"); b.add("bugs", "tu B")
    assert len(e.t.ProjectMemory().search("tu ")) == 2


# ---------- Nén & memory ----------
def test_loi_trim_keep_recent_0(e):
    assert e.s.trim_conversation(MSGS, keep_recent=0)["messages"] == []

def test_loi_nen_bo_qua_gioi_han(e):
    msgs = [{"role": "user", "content": "q" * 30000}] * 6 + [{"role": "user", "content": "hi"}]
    assert e.t.aggressive_compress(msgs, 16000, "ultra")["new_tokens"] <= 6400

def test_loi_nen_lai_bi_nhan_doi(e):
    e.t.memory.add("decisions", "dung Python")
    first = e.t.aggressive_compress(MSGS)["messages"]
    out = e.t.aggressive_compress(first + MSGS[:4])["messages"]
    heads = [m["content"][:8] for m in out]
    assert heads.count("[PROJECT") == 1 and heads.count("[LỊCH SỬ") == 1

def test_loi_nen_hoi_thoai_ngan_bi_phinh(e):
    r = e.t.aggressive_compress([{"role": "user", "content": "a"}] * 5)
    assert r["new_tokens"] <= r["original_tokens"]

def test_loi_memory_summary_bo_notes(e):
    e.t.memory.add("notes", "ghi chu quan trong")
    assert "ghi chu quan trong" in e.t.memory.get_summary()

def test_loi_memory_summary_day_thi_mat_muc_moi(e):
    cats = ("architecture", "decisions", "conventions", "bugs")
    for c in cats:
        for i in range(5):
            e.t.memory.add(c, f"{c}-{i} " + "y" * 170)
    out = e.t.memory.get_summary(900)
    assert all(f"{c}-4" in out for c in cats)

def test_loi_memory_search_tra_muc_cu_truoc(e):
    e.t.memory.add("notes", "muc cu"); e.t.memory.add("notes", "muc moi")
    assert e.t.memory.search("muc", 1)[0]["content"] == "muc moi"

def test_loi_ultra_summary_mat_dong_todo(e):
    text = "\n".join(["a"] * 5 + ["# TODO quan trong"] + ["b" * 50] * 20)
    assert "TODO quan trong" in e.t.ultra_summary(text)


# ---------- File & code ----------
def test_loi_load_symbol_mat_decorator(e):
    (e.ws / "a.py").write_text("@staticmethod\ndef foo():\n    pass\n")
    assert "@staticmethod" in e.s.load_symbol("a.py", "foo")["code"]

@pytest.mark.parametrize("file,code,name", [
    ("a.js", "export async function load() {}\n", "load"),
    ("a.js", "const add = (a, b) => a + b\n", "add"),
    ("a.js", "class A {\n  update(dt) {\n  }\n}\n", "update"),
    ("P.cs", "class P {\n    void Update() {}\n}\n", "Update"),
    ("P.cs", "    public IEnumerator Fade(float t) { }\n", "Fade"),
    ("A.cpp", "void AMyActor::Tick(float D)\n{\n}\n", "Tick"),
], ids=["js_async", "js_arrow", "js_method", "unity_void", "unity_coroutine", "unreal_cpp"])
def test_loi_load_symbol_ngon_ngu_khac(e, file, code, name):
    (e.ws / file).write_text(code)
    assert name in e.s.load_symbol(file, name).get("code", "")

def test_loi_force_summary_bi_lo_khi_trung_cache(e):
    (e.ws / "a.txt").write_text("dong\n" * 300)
    e.s.read_file_smart("a.txt")
    assert len(e.s.read_file_smart("a.txt", force_summary=True)["summary"]) <= 601

def test_loi_1_file_cam_lam_hong_ca_lo(e):
    (e.ws / "a.py").write_text("x = 1\n")
    assert len(e.s.read_many_files(["a.py", "../x", ".env"])["files"]) == 3

def test_loi_search_va_find_tren_1_file(e):
    (e.ws / "a.py").write_text("def foo(): pass\n")
    assert e.s.search_in_files("foo", "a.py") and e.s.find_files("*.py", "a.py") == ["a.py"]

def test_loi_clear_expired_cache_khong_xoa(e):
    h = e.t.cache.set("cu " * 100, "s")["hash"]
    expire_cache(e)
    e.s.clear_expired_cache()
    assert not (e.t.cache.dir / f"{h}.content").exists()

def test_loi_mat_tool_diff_files(e):
    (e.ws / "a").write_text("1\n"); (e.ws / "b").write_text("2\n")
    assert "+2" in e.s.diff_files("a", "b")

def test_loi_calc_toan_tu_la_nem_keyerror(e):
    with pytest.raises(ValueError):
        e.s.calc("1<<2")

def test_loi_git_loi_bi_tra_nhu_ket_qua(e):
    git(e.ws, "init", "-q")  # repo chưa có commit -> git log lỗi
    with pytest.raises(ValueError):
        e.s.git_log()


# ---------- Đối chứng: bản gốc cũng phải PASS ----------
def test_ok_calc_hash_base64(e):
    assert e.s.calc("(2+3)*4") == 20 and e.s.base64_tool(e.s.base64_tool("á"), True) == "á"
    assert len(e.s.hash_text("a")) == 64

def test_ok_chan_ra_ngoai_workspace(e):
    with pytest.raises(PermissionError):
        e.s.read_file_safe("../x")

def test_ok_chan_ip_noi_bo(e):
    with pytest.raises(PermissionError):
        e.s.http_fetch("http://127.0.0.1/")

def test_ok_ghi_doc_cache(e):
    e.s.write_file_safe("b.txt", "hi")
    assert e.s.read_file_safe("b.txt") == "hi"
    assert e.s.read_file_smart("b.txt")["status"] == "new"
    assert e.s.read_file_smart("b.txt")["status"] == "cached"
    ref = e.s.cache_text("z" * 5000)["ref"]
    assert e.s.retrieve_content(ref)["content"] == "z" * 5000


# ---------- Tính năng 5.1 ----------
def test_moi_khong_bat_bao_token(e):
    assert "report_tokens" not in e.s.mcp.instructions


def test_moi_edit_file_giu_crlf_va_bom(e):
    (e.ws / "a.cs").write_bytes("\ufeffint a = 1;\r\nint b = 2;\r\n".encode())
    e.s.edit_file("a.cs", "int a = 1;\nint b", "int a = 9;\nint b")
    assert (e.ws / "a.cs").read_bytes() == "\ufeffint a = 9;\r\nint b = 2;\r\n".encode()

@pytest.mark.parametrize("old", ["khong co", "x", ""], ids=["khong_thay", "trung_2_cho", "rong"])
def test_moi_edit_file_tu_choi(e, old):
    (e.ws / "a.txt").write_text("x x")
    with pytest.raises(ValueError):
        e.s.edit_file("a.txt", old, "y")
    assert (e.ws / "a.txt").read_text() == "x x"

def test_moi_edit_file_replace_all(e):
    (e.ws / "a.txt").write_text("x x")
    e.s.edit_file("a.txt", "x", "y", replace_all=True)
    assert (e.ws / "a.txt").read_text() == "y y"

def test_moi_edit_file_an_toan(e, monkeypatch):
    (e.ws / ".env").write_text("K=1")
    (e.ws / "bin").write_bytes(b"\xff\xfeabc")
    with pytest.raises(PermissionError):
        e.s.edit_file(".env", "1", "2")
    with pytest.raises(ValueError):
        e.s.edit_file("bin", "abc", "z")
    assert (e.ws / "bin").read_bytes() == b"\xff\xfeabc"
    monkeypatch.setattr(e.s, "ALLOW_WRITE", False)
    with pytest.raises(PermissionError):
        e.s.edit_file("bin", "abc", "z")

def test_moi_outline_python(e):
    (e.ws / "a.py").write_text("class A:\n    @property\n    def b(self):\n        pass\n\nasync def c():\n    pass\n")
    assert e.s.outline_file("a.py")["outline"] == ["1-4: class A", "2-4: function A.b", "6-7: function c"]

def test_moi_outline_js_cs_cpp(e):
    (e.ws / "m.js").write_text("export class A {\n  update(dt) {\n    if (dt) {\n    }\n  }\n}\nconst add = (a) => a\nconst N = 5\n")
    (e.ws / "P.cs").write_text("public class P {\n    void Update() {}\n    public IEnumerator Fade(float t) { }\n}\n")
    (e.ws / "A.cpp").write_text("void AMyActor::Tick(float D)\n{\n}\n")
    names = lambda p: [x.split()[-1].split(".")[-1] for x in e.s.outline_file(p)["outline"]]
    assert names("m.js") == ["A", "update", "add"]
    assert names("P.cs") == ["P", "Update", "Fade"]
    assert names("A.cpp") == ["Tick"]

def test_moi_project_resume(e):
    r = e.s.project_resume()  # chưa có git, chưa có gì
    assert r["git"] is None and r["checkpoint"] is None
    e.t.memory.add("decisions", "dung Python")
    e.s.create_checkpoint(MSGS, label="buoi1", note="dang lam menu")
    git(e.ws, "init", "-q"); (e.ws / "moi.txt").write_text("1")
    r = e.s.project_resume()
    assert "dung Python" in r["memory"] and "moi.txt" in r["git"] and r["checkpoint"]["note"] == "dang lam menu"
