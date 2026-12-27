#!/usr/bin/env python3
"""
Siêu Trí Tuệ MCP v5.2
Gồm: Project Memory, Smart File, Symbol Loader, Outline, Edit, Checkpoint, Git, tiện ích.
"""
from __future__ import annotations

import argparse, ast, asyncio, base64, difflib, hashlib, hmac, http.client, ipaddress, json, math, operator, os
import platform, re, signal, socket, ssl, subprocess, sys, tempfile, time, uuid
from html.parser import HTMLParser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import HTTPHandler, HTTPSHandler, ProxyHandler, Request, build_opener

try:
    import regex  # có timeout, chống biểu thức treo máy
except ImportError:
    regex = None

try:
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings
except ImportError:
    sys.exit('Cài: pip install "mcp[cli]>=1.20,<2"')

if __package__:
    from . import store
    from .symbols import SUPPORTED, symbols
    from .token_core import (
        cache, memory, estimate_tokens, content_hash, short_ref,
        messages_to_text, ultra_summary, check_and_suggest, make_token_report, aggressive_compress as core_compress,
        DEFAULT_MAX_TOKENS, CACHE_DIR, MEMORY_DIR, CHECKPOINT_DIR
    )
else:  # chạy thẳng: python src/sieu_tri_tue/server.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from sieu_tri_tue import store
    from sieu_tri_tue.symbols import SUPPORTED, symbols
    from sieu_tri_tue.token_core import (
        cache, memory, estimate_tokens, content_hash, short_ref,
        messages_to_text, ultra_summary, check_and_suggest, make_token_report, aggressive_compress as core_compress,
        DEFAULT_MAX_TOKENS, CACHE_DIR, MEMORY_DIR, CHECKPOINT_DIR
    )

VERSION = "5.2.0"
ROOT = Path(os.getenv("MCP_WORKSPACE") or os.getcwd()).expanduser().resolve()
TOKEN = os.getenv("MCP_AUTH_TOKEN", "").strip()
ALLOW_WRITE = os.getenv("MCP_ALLOW_WRITE") == "1"
MAX_BYTES = 524_288
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "Library", ".token_cache"}
SECRET = re.compile(r"(^\.env)|(\.(pem|key|p12|pfx|env|jks|keystore)$)|(^id_(rsa|ed25519|ecdsa))|(^\.(npmrc|netrc|git-credentials|pypirc|ssh|aws)$)|(credential|secret)", re.I)

mcp = FastMCP(
    "sieu-tri-tue-v5",
    instructions=(
        "Đọc file, sửa code, git và Project Memory trong thư mục làm việc. "
        "Đầu phiên gọi project_resume. Đọc code: outline_file rồi load_symbol. "
        "Sửa file có sẵn: edit_file thay vì ghi lại cả file."
    ),
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)

# ============================================================
# Helpers
# ============================================================

def _path(path: str = ".") -> Path:
    p = (ROOT / path).resolve()
    if p != ROOT and ROOT not in p.parents:
        raise PermissionError("Đường dẫn ngoài workspace")
    rel = p.relative_to(ROOT).parts
    if ".git" in (x.lower() for x in rel) or any(SECRET.search(x) for x in rel):
        raise PermissionError("File nhạy cảm")
    return p

def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()

def _walk(base: Path):
    if base.is_file():
        yield base
        return
    for d, dirs, files in os.walk(base):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not SECRET.search(x))
        for f in sorted(files):
            try:
                yield _path(str(Path(d, f)))
            except (PermissionError, OSError):
                continue

def _text(p: Path) -> str:
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("File > 512KB")
    return p.read_text(encoding="utf-8", errors="replace")


def _matcher(text: str, use_regex: bool, ignore_case: bool):
    if not use_regex:
        if ignore_case:
            low = text.lower()
            return lambda line: low in line.lower()
        return lambda line: text in line
    if regex is None:
        raise ValueError("Tìm bằng regex cần thư viện 'regex' (pip install -e .)")
    pat = regex.compile(text, regex.I if ignore_case else 0)
    deadline = time.monotonic() + 5

    def match(line: str) -> bool:
        if time.monotonic() > deadline:
            raise ValueError("Tìm quá lâu, hãy thu hẹp biểu thức")
        return bool(pat.search(line, timeout=1))
    return match


# ============================================================
# 1. TOKEN (chỉ tính trên dữ liệu được truyền vào, không bắt buộc gọi)
# ============================================================

@mcp.tool()
def check_context(messages: List[Dict[str, Any]], max_model_tokens: int = DEFAULT_MAX_TOKENS) -> dict:
    """Ước lượng token của messages truyền vào."""
    return check_and_suggest(messages, max_model_tokens)


@mcp.tool()
def report_tokens(messages: List[Dict[str, Any]], max_model_tokens: int = DEFAULT_MAX_TOKENS, note: str = "") -> dict:
    """Ước lượng token, trả chuỗi hiển thị."""
    tokens = estimate_tokens(messages_to_text(messages))
    report = make_token_report(tokens, tokens, max_tokens=max_model_tokens, extra=note)
    return {"token_report": report, "display": report["display"]}


@mcp.tool()
def aggressive_compress(messages: List[Dict[str, Any]], max_model_tokens: int = DEFAULT_MAX_TOKENS,
                        mode: str = "aggressive") -> dict:
    """Rút gọn messages truyền vào (normal | aggressive | ultra). Dành cho app tự gọi API. AI đang chat KHÔNG nên gọi: không xoá được context, chỉ tốn thêm token."""
    return core_compress(messages, max_model_tokens, mode)


@mcp.tool()
def trim_conversation(
    messages: List[Dict[str, Any]],
    max_model_tokens: int = DEFAULT_MAX_TOKENS,
    keep_recent: int = 4,
) -> dict:
    """Cắt deterministic (nhẹ hơn aggressive)."""
    if not messages:
        return {"messages": [], "original_tokens": 0, "new_tokens": 0}
    original = estimate_tokens(messages_to_text(messages))
    system = [m for m in messages if m.get("role") == "system"]
    others = [m for m in messages if m.get("role") != "system"]
    kept = system + (others[-keep_recent:] if keep_recent > 0 else [])
    new_tokens = estimate_tokens(messages_to_text(kept))
    return {
        "messages": kept,
        "original_tokens": original,
        "new_tokens": new_tokens,
        "saved_percent": round((1 - new_tokens / original) * 100, 1) if original else 0,
        "strategy": "trim",
    }


# ============================================================
# 2. SEMANTIC PROJECT MEMORY
# ============================================================

@mcp.tool()
def memory_add(category: str, content: str, tags: Optional[List[str]] = None) -> dict:
    """
    Thêm vào Project Memory.
    category: decisions | conventions | architecture | bugs | notes
    Dùng để thay thế lịch sử dài.
    """
    allowed = {"decisions", "conventions", "architecture", "bugs", "notes"}
    if category not in allowed:
        return {"error": f"category phải là một trong {allowed}"}
    entry = memory.add(category, content, tags)
    return {"status": "added", "entry": entry}


@mcp.tool()
def memory_search(query: str, limit: int = 8) -> dict:
    """Tìm trong Project Memory."""
    results = memory.search(query, limit)
    return {"results": results, "count": len(results)}


@mcp.tool()
def memory_summary(max_tokens: int = 1200) -> dict:
    """Lấy bản tóm tắt Project Memory (để inject vào context)."""
    summary = memory.get_summary(max_tokens)
    return {
        "summary": summary,
        "tokens": estimate_tokens(summary),
        "stats": memory.stats(),
    }


@mcp.tool()
def memory_stats() -> dict:
    """Thống kê Project Memory."""
    return memory.stats()


# ============================================================
# 3. SMART FILE + SYMBOL LOADER (giảm token cực mạnh)
# ============================================================

@mcp.tool()
def read_file_smart(path: str, force_summary: bool = False) -> dict:
    """
    Đọc file chỉ 1 lần.
    Lần sau cùng nội dung → trả cache + ref (không đọc lại).
    """
    try:
        p = _path(path)
        content = _text(p)
    except Exception as e:
        return {"error": str(e), "path": path}

    h = content_hash(content)
    cut = "BẢN CẮT NGẮN, chưa phải cả file: dùng retrieve_content(ref) hoặc read_lines."
    existing = cache.get(h)
    if existing:
        shown = ultra_summary(content) if force_summary else existing.get("summary") or ultra_summary(content)
        return {
            "status": "cached",
            "ref": existing["ref"],
            "path": _rel(p),
            "summary": shown,
            "truncated": shown != content,
            "original_tokens": existing["original_tokens"],
            "summary_tokens": existing.get("summary_tokens", 0),
            "saved_percent": existing.get("saved_percent", 0),
            "note": cut if shown != content else "HIT CACHE – không đọc lại file",
        }

    tokens = estimate_tokens(content)
    need_sum = force_summary or tokens > 800
    summary = ultra_summary(content) if need_sum else content
    result = cache.set(content, summary, meta={"path": _rel(p)}, kind="file")
    return {
        "status": "new",
        "ref": result["ref"],
        "path": _rel(p),
        "summary": summary,
        "truncated": summary != content,
        "original_tokens": result["original_tokens"],
        "summary_tokens": result["summary_tokens"],
        "saved_percent": result["saved_percent"],
        "note": cut if summary != content else "Đã cache.",
    }


@mcp.tool()
def read_many_files(paths: List[str], force_summary: bool = False) -> dict:
    """Đọc nhiều file – mỗi file chỉ 1 lần."""
    results = []
    total_o, total_s, cached, new = 0, 0, 0, 0
    for path in paths:
        r = read_file_smart(path, force_summary)
        results.append(r)
        if "error" not in r:
            total_o += r.get("original_tokens", 0)
            total_s += r.get("summary_tokens", 0)
            if r.get("status") == "cached":
                cached += 1
            else:
                new += 1
    return {
        "files": results,
        "summary": {
            "total": len(paths), "new": new, "cached": cached,
            "original_tokens": total_o, "summary_tokens": total_s,
            "saved_tokens": total_o - total_s,
            "saved_percent": round((1 - total_s / total_o) * 100, 1) if total_o else 0,
        },
    }


def _symbols(src: str, suffix: str) -> Optional[list]:
    """None nếu thiếu thư viện tree-sitter hoặc đuôi file không thuộc symbols.py."""
    if suffix.lower() not in SUPPORTED:
        return None
    try:
        return symbols(src, suffix)
    except ImportError:
        return None


@mcp.tool()
def load_symbol(path: str, symbol_name: str) -> dict:
    """Chỉ lấy đúng 1 hàm/class. Nhận tên ngắn hoặc Lop.ham."""
    try:
        p = _path(path)
        src = _text(p)
        found = _symbols(src, p.suffix)
    except SyntaxError as e:
        return {"error": f"Syntax error: {e}"}
    except Exception as e:
        return {"error": str(e)}
    lines = src.splitlines()
    if found is not None:
        for key in ("qualified", "name"):
            for item in found:
                if item[key] == symbol_name:
                    code = "\n".join(lines[item["start"] - 1:item["end"]])
                    return {"symbol": symbol_name, "type": item["kind"], "code": code,
                            "tokens": estimate_tokens(code), "lines": f"{item['start']}-{item['end']}"}
    else:
        name = symbol_name.split(".")[-1]
        for i, line in enumerate(lines):
            m = next((m for m in (pat.match(line) for pat in _OUTLINE) if m), None)
            if m and m["name"] == name:
                code = "\n".join(lines[max(0, i - 2): i + 40])
                return {"symbol": symbol_name, "code": code, "tokens": estimate_tokens(code), "method": "text-search"}
    return {"error": f"Không tìm thấy symbol '{symbol_name}' trong {path}"}


@mcp.tool()
def cache_text(text: str, label: str = "text") -> dict:
    """Cache đoạn text dài (tool output, log, paste...)."""
    if not text.strip():
        return {"error": "Text rỗng"}
    h = content_hash(text)
    existing = cache.get(h)
    if existing:
        return {
            "status": "cached", "ref": existing["ref"], "label": label,
            "summary": existing.get("summary") or ultra_summary(text),
            "original_tokens": existing["original_tokens"],
            "saved_percent": existing.get("saved_percent", 0),
        }
    summary = ultra_summary(text)
    result = cache.set(text, summary, meta={"label": label}, kind="text")
    return {
        "status": "new", "ref": result["ref"], "label": label,
        "summary": summary,
        "original_tokens": result["original_tokens"],
        "summary_tokens": result["summary_tokens"],
        "saved_percent": result["saved_percent"],
    }


@mcp.tool()
def retrieve_content(ref: str, offset: int = 0, limit: int = 20_000) -> dict:
    """Lấy lại nội dung gốc từ ref, theo trang (ký tự)."""
    content = cache.retrieve(ref)
    if content is None:
        return {"error": f"Không tìm thấy ref: {ref}"}
    offset, limit = max(0, offset), max(1, min(limit, 100_000))
    part = content[offset:offset + limit]
    end = offset + len(part)
    return {"ref": ref, "content": part, "tokens": estimate_tokens(part),
            "total_chars": len(content), "next_offset": end if end < len(content) else None}


# ============================================================
# 4. SESSION CHECKPOINT + HANDOFF
# ============================================================

@mcp.tool()
def create_checkpoint(
    messages: List[Dict[str, Any]],
    label: str = "auto",
    note: str = "",
) -> dict:
    """
    Tạo checkpoint của conversation hiện tại.
    Dùng để resume hoặc chuyển sang model khác (Claude ↔ Grok).
    """
    # Nén trước khi lưu
    compressed = core_compress(messages, mode="aggressive")
    cp_id = short_ref(content_hash(str(time.time()) + label))
    data = {
        "id": cp_id,
        "label": label,
        "note": note,
        "created_at": time.time(),
        "messages": compressed["messages"],
        "refs": compressed.get("refs", []),
        "original_tokens": compressed["original_tokens"],
        "compressed_tokens": compressed["new_tokens"],
        "memory_stats": memory.stats(),
    }
    # Lưu kèm bản gốc để checkpoint không mất lịch sử khi cache hết hạn
    archive, todo = {}, list(data["refs"])
    while todo:
        ref = todo.pop()
        text = None if ref in archive else cache.retrieve(ref)
        if text is not None:
            archive[ref] = text
            cache.pin(ref)
            todo += re.findall(r"ref=([0-9a-f]{12})", text)
    data["archive"] = archive
    path = CHECKPOINT_DIR / f"{cp_id}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    store.save("checkpoint", path)
    return {
        "checkpoint_id": cp_id,
        "label": label,
        "compressed_tokens": compressed["new_tokens"],
        "saved_percent": compressed["saved_percent"],
        "path": str(path),
        "note": "Dùng load_checkpoint để resume.",
    }


@mcp.tool()
def load_checkpoint(checkpoint_id: str) -> dict:
    """Load lại checkpoint."""
    if not re.fullmatch(r"[0-9a-f]{4,12}", checkpoint_id):
        return {"error": "checkpoint_id không hợp lệ"}
    path = CHECKPOINT_DIR / f"{checkpoint_id}.json"
    if not path.exists():
        # thử tìm theo prefix
        matches = list(CHECKPOINT_DIR.glob(f"{checkpoint_id}*.json"))
        if not matches:
            return {"error": f"Không tìm thấy checkpoint {checkpoint_id}"}
        path = matches[0]
    data = json.loads(path.read_text(encoding="utf-8"))
    for ref, text in data.pop("archive", {}).items():
        if cache.retrieve(ref) is None:
            cache.set(text, ultra_summary(text), kind="conversation")
    return data


@mcp.tool()
def list_checkpoints() -> dict:
    """Liệt kê các checkpoint."""
    items = []
    for f in sorted(CHECKPOINT_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            items.append({
                "id": d.get("id"),
                "label": d.get("label"),
                "created_at": d.get("created_at"),
                "compressed_tokens": d.get("compressed_tokens"),
            })
        except Exception:
            continue
    return {"checkpoints": items}


# ============================================================
# 5. CACHE & STATS
# ============================================================

@mcp.tool()
def get_cache_stats() -> dict:
    """Thống kê cache + memory."""
    return {
        "cache": cache.stats(),
        "memory": memory.stats(),
        "version": VERSION,
    }


@mcp.tool()
def clear_expired_cache() -> dict:
    """Dọn cache hết hạn (TTL 14 ngày)."""
    return {"removed": cache.purge()}


# ============================================================
# 6. FILE / GIT / CODE / UTILS (giữ từ v4 + tối ưu)
# ============================================================

@mcp.tool()
def system_info() -> dict:
    return {"os": platform.system(), "python": platform.python_version(), "version": VERSION}

@mcp.tool()
def server_status() -> dict:
    return {
        "status": "online",
        "version": VERSION,
        "write_enabled": ALLOW_WRITE,
        "persistent_memory": bool(store.URL),
        "cache_dir": str(CACHE_DIR),
        "memory_dir": str(MEMORY_DIR),
    }

@mcp.tool()
def current_time() -> str:
    return datetime.now().astimezone().isoformat()

@mcp.tool()
def list_directory(path: str = ".") -> list:
    return sorted(x.name + ("/" if x.is_dir() else "") for x in _path(path).iterdir() if not SECRET.search(x.name))[:500]

@mcp.tool()
def directory_tree(path: str = ".", max_files: int = 200) -> list:
    out = []
    for f in _walk(_path(path)):
        out.append(_rel(f))
        if len(out) >= max_files:
            break
    return out

@mcp.tool()
def find_files(pattern: str, path: str = ".") -> list:
    out = []
    for f in _walk(_path(path)):
        if f.match(pattern):
            out.append(_rel(f))
            if len(out) >= 150:
                break
    return out

@mcp.tool()
def read_file_safe(path: str) -> str:
    """Đọc file gốc (không cache). Ưu tiên dùng read_file_smart."""
    return _text(_path(path))

@mcp.tool()
def write_file_safe(path: str, content: str) -> str:
    if not ALLOW_WRITE:
        raise PermissionError("Ghi file đang tắt (MCP_ALLOW_WRITE=1)")
    p = _path(path)
    if len(content.encode()) > MAX_BYTES:
        raise ValueError("> 512KB")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content.encode("utf-8"))  # không đổi kiểu xuống dòng
    return f"Đã ghi {_rel(p)}"

@mcp.tool()
def search_in_files(text: str, path: str = ".", regex: bool = False, ignore_case: bool = False,
                    extensions: Optional[List[str]] = None, context: int = 0) -> list:
    """Tìm trong file. Dòng khớp dạng file:so: noi_dung, dòng ngữ cảnh dạng file-so- noi_dung."""
    match = _matcher(text, regex, ignore_case)
    exts = {"." + x.lower().lstrip(".") for x in extensions or []}
    context = max(0, min(context, 5))
    out, hits = [], 0
    for f in _walk(_path(path)):
        if exts and f.suffix.lower() not in exts:
            continue
        try:
            lines = _text(f).splitlines()
        except (OSError, ValueError):
            continue
        found = {i for i, line in enumerate(lines) if match(line)}
        shown = sorted({j for i in found for j in range(max(0, i - context), min(len(lines), i + context + 1))})
        for j in shown:
            sep = ":" if j in found else "-"
            out.append(f"{_rel(f)}{sep}{j + 1}{sep} {lines[j].strip()[:180]}")
            hits += j in found
            if hits >= 80 or len(out) >= 300:
                return out
    return out


@mcp.tool()
def diff_files(a: str, b: str) -> str:
    """So sánh hai file."""
    pa, pb = _path(a), _path(b)
    out = "\n".join(difflib.unified_diff(
        _text(pa).splitlines(), _text(pb).splitlines(), _rel(pa), _rel(pb), lineterm=""))
    return out[:40_000] or "Giống nhau"

@mcp.tool()
def analyze_code_structure(path: str) -> dict:
    p = _path(path)
    src = _text(p)
    res = {"file": _rel(p), "lines": len(src.splitlines()), "tokens": estimate_tokens(src)}
    if p.suffix == ".py":
        try:
            nodes = list(ast.walk(ast.parse(src)))
            res["functions"] = [n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            res["classes"] = [n.name for n in nodes if isinstance(n, ast.ClassDef)]
        except Exception:
            pass
    return res

@mcp.tool()
def analyze_folder(path: str = ".") -> dict:
    count: Dict[str, int] = {}
    for i, f in enumerate(_walk(_path(path))):
        if i >= 4000:
            break
        count[f.suffix or "(none)"] = count.get(f.suffix or "(none)", 0) + 1
    return count


def _git(*args: str, limit: int = 40_000) -> str:
    if not (ROOT / ".git").is_dir():
        raise ValueError("Không phải git repo")
    r = subprocess.run(
        ["git", "-C", str(ROOT), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
    )
    if r.returncode != 0:
        raise ValueError(r.stderr[:2000])
    return r.stdout[:limit]

@mcp.tool()
def git_status() -> str:
    return _git("status", "--short", "--branch")

@mcp.tool()
def git_log(limit: int = 15) -> str:
    return _git("log", "--oneline", f"-n{max(1, min(limit, 50))}")

@mcp.tool()
def git_diff(staged: bool = False) -> str:
    # Tự động cache kết quả diff dài
    opts = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", *(["--staged"] if staged else [])]
    names = _git(*opts, "--name-only", "-z", limit=1_000_000).split("\0")
    # Loại trừ file nhạy cảm (ít) thay vì liệt kê file lành (nhiều, tràn dòng lệnh trên Windows)
    hide = [":(exclude,literal)" + n for n in names if n and any(SECRET.search(x) for x in n.split("/"))]
    raw = _git(*opts, "--", ".", *hide, limit=MAX_BYTES)
    if estimate_tokens(raw) > 1200:
        result = cache.set(raw, ultra_summary(raw, 700), kind="git_diff")
        return f"[GIT DIFF ĐÃ NÉN – ref={result['ref']}]\n{result['summary']}"
    return raw

@mcp.tool()
def git_branch() -> str:
    return _git("branch", "--all")


def _public_ip(host: str, port: int) -> str:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise PermissionError("Không truy cập IP nội bộ")
    return infos[0][4][0]


def _check_url(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Chỉ http/https")


class _HTTP(http.client.HTTPConnection):
    def connect(self):  # kiểm tra và kết nối cùng 1 IP (chống DNS rebinding)
        self.sock = socket.create_connection((_public_ip(self.host, self.port), self.port), self.timeout)


class _HTTPS(http.client.HTTPSConnection):
    def connect(self):
        raw = socket.create_connection((_public_ip(self.host, self.port), self.port), self.timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)


class _PinHTTP(HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTP, req)


class _PinHTTPS(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPS, req)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("script", "style")

    def handle_endtag(self, tag):
        self.skip -= tag in ("script", "style") and self.skip > 0

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data.strip())


@mcp.tool()
def http_fetch(url: str) -> str:
    """Tải trang web công khai. HTML được đổi thành chữ."""
    _check_url(url)
    opener = build_opener(ProxyHandler({}), _PinHTTP, _PinHTTPS)
    try:
        with opener.open(Request(url, headers={"User-Agent": "sieu-tri-tue-v5"}), timeout=20) as r:
            content = r.read(80_000).decode("utf-8", errors="replace")
            if "html" in r.headers.get("Content-Type", ""):
                parser = _Text()
                parser.feed(content)
                content = "\n".join(parser.parts)
    except URLError as e:  # urllib bọc lỗi chặn IP nội bộ, mở ra cho đúng loại
        if isinstance(e.reason, PermissionError):
            raise e.reason
        raise
    if estimate_tokens(content) > 1000:
        result = cache.set(content, ultra_summary(content, 600), kind="http")
        return f"[HTTP ĐÃ NÉN – ref={result['ref']}]\n{result['summary']}"
    return content


OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
       ast.USub: operator.neg, ast.UAdd: operator.pos}

@mcp.tool()
def calc(expression: str) -> float:
    def ev(n):
        if isinstance(n, ast.Constant) and type(n.value) in (int, float): return float(n.value)
        if isinstance(n, ast.UnaryOp) and type(n.op) in OPS: return OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.BinOp) and type(n.op) in OPS: return OPS[type(n.op)](ev(n.left), ev(n.right))
        raise ValueError("Biểu thức không hợp lệ")
    if len(expression) > 200: raise ValueError("Quá dài")
    result = ev(ast.parse(expression, mode="eval").body)
    if isinstance(result, complex) or not math.isfinite(result): raise ValueError("Kết quả không hợp lệ")
    return result

@mcp.tool()
def hash_text(text: str, algorithm: str = "sha256") -> str:
    if algorithm not in {"md5", "sha1", "sha256", "sha512"}: raise ValueError("Thuật toán không hỗ trợ")
    return hashlib.new(algorithm, text.encode()).hexdigest()

@mcp.tool()
def base64_tool(text: str, decode: bool = False) -> str:
    return base64.b64decode(text).decode("utf-8", "replace") if decode else base64.b64encode(text.encode()).decode()

@mcp.tool()
def uuid_gen() -> str:
    return str(uuid.uuid4())


# ============================================================
# 7. OUTLINE + EDIT + RESUME
# ============================================================

_MOD = r"(?:(?:export|default|public|private|protected|internal|static|async|abstract|virtual|override|sealed|partial|pub)\s+)"
_OUTLINE = [re.compile(p) for p in (
    rf"^\s*{_MOD}*(?P<kind>class|struct|interface|enum|trait|function\*?|def|fn|type)\s+(?P<name>[A-Za-z_$][\w$]*)",
    r"^\s*func\s+(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_]\w*)",
    rf"^\s*{_MOD}*(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[\w$]+\s*=>)",
    rf"^\s*(?:{_MOD}+[\w<>\[\],.?]+|void|IEnumerator)\s+(?P<name>[A-Za-z_]\w*)\s*(?:<[^>]*>)?\(",
    r"^(?:[\w<>:*&,]+\s+)+[*&]?\w+::(?P<name>~?[A-Za-z_]\w*)\s*\(",
    r"^\s*(?:(?:async|static|get|set)\s+)*(?!(?:if|for|while|switch|catch)\b)(?P<name>[A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{",
)]


@mcp.tool()
def outline_file(path: str) -> dict:
    """Mục lục file: hàm/class kèm số dòng. Xem trước rồi load_symbol."""
    p = _path(path)
    src = _text(p)
    try:
        found = _symbols(src, p.suffix)
    except SyntaxError as e:
        return {"error": f"Syntax error: {e}"}
    if found is not None:
        out = [f"{s['start']}-{s['end']}: {s['kind']} {s['qualified']}" for s in found]
    elif p.suffix.lower() in SUPPORTED + (".cpp", ".cc", ".h", ".hpp", ".c", ".java", ".go", ".rs"):
        out = []
        for i, line in enumerate(src.splitlines(), 1):
            m = next((m for m in (pat.match(line) for pat in _OUTLINE) if m), None)
            if m:
                out.append(f"{i}: {m.groupdict().get('kind') or 'func'} {m['name']}")
    else:
        return {"error": f"Chưa hỗ trợ đuôi {p.suffix or '(none)'}"}
    return {"file": _rel(p), "lines": len(src.splitlines()), "outline": out[:300]}


@mcp.tool()
def read_lines(path: str, start: int = 1, end: Optional[int] = None) -> dict:
    """Đọc đúng đoạn dòng (tối đa 400 dòng mỗi lần)."""
    p = _path(path)
    lines = _text(p).splitlines()
    start = max(1, start)
    if end is not None and end < start:
        return {"error": "end phải >= start"}
    end = min(len(lines), start + 399, end if end is not None else len(lines))
    content = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
    return {"file": _rel(p), "content": content, "total_lines": len(lines)}


@mcp.tool()
async def run_tests(name: str = "") -> dict:
    """Chạy lệnh test khai sẵn trong MCP_TEST_COMMANDS. Để trống name để xem danh sách."""
    try:
        commands = json.loads(os.getenv("MCP_TEST_COMMANDS") or "{}")
        timeout = float(os.getenv("MCP_TEST_TIMEOUT") or 120)
        available = sorted(commands)
    except (ValueError, TypeError):
        return {"error": "MCP_TEST_COMMANDS / MCP_TEST_TIMEOUT sai định dạng"}
    cmd = commands.get(name)
    if not isinstance(cmd, list) or not cmd:
        return {"available": available}
    env = {k: v for k, v in os.environ.items() if k not in ("MCP_AUTH_TOKEN", "DATABASE_URL")}  # không đưa token cho test
    with tempfile.TemporaryFile() as log:
        try:
            proc = await asyncio.create_subprocess_exec(
                *map(str, cmd), cwd=str(ROOT), env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=os.name != "nt")
        except OSError as e:
            return {"status": "error", "output": str(e)}
        try:
            await asyncio.wait_for(proc.wait(), timeout)
            status = "passed" if proc.returncode == 0 else "failed"
        except asyncio.TimeoutError:
            status = "timeout"
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
        log.seek(max(0, log.seek(0, 2) - 4000))
        out = log.read().decode("utf-8", errors="replace").strip()
    return {"status": status, "exit_code": proc.returncode, "output": out[-900:]}


@mcp.tool()
def edit_file(path: str, old: str, new: str, replace_all: bool = False) -> str:
    """Thay đúng đoạn old bằng new (old phải khớp 1 chỗ, trừ khi replace_all)."""
    if not ALLOW_WRITE:
        raise PermissionError("Ghi file đang tắt (MCP_ALLOW_WRITE=1)")
    p = _path(path)
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("File > 512KB")
    try:
        text = p.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("File không phải UTF-8, không sửa để tránh hỏng")
    if "\r\n" in text and "\r" not in old:  # file kiểu Windows: giữ CRLF
        old, new = old.replace("\n", "\r\n"), new.replace("\r\n", "\n").replace("\n", "\r\n")
    count = text.count(old) if old else 0
    if count == 0:
        raise ValueError("Không tìm thấy đoạn old (hoặc old rỗng)")
    if count > 1 and not replace_all:
        raise ValueError(f"old khớp {count} chỗ; thêm ngữ cảnh hoặc dùng replace_all")
    data = text.replace(old, new).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError("> 512KB")
    p.write_bytes(data)
    return f"Đã sửa {count} chỗ trong {_rel(p)}"


@mcp.tool()
def project_resume() -> dict:
    """Đầu phiên mới: Project Memory + git status + checkpoint mới nhất."""
    try:
        git = _git("status", "--short", "--branch", limit=2000)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        git = None
    latest = list_checkpoints()["checkpoints"][:1]
    checkpoint = None
    if latest:
        data = json.loads((CHECKPOINT_DIR / f"{latest[0]['id']}.json").read_text(encoding="utf-8"))
        checkpoint = {k: data.get(k) for k in ("id", "label", "note", "created_at")}
    return {"memory": memory.get_summary(900), "git": git, "checkpoint": checkpoint}


# ============================================================
# HTTP Auth (giữ từ v4)
# ============================================================

class Auth:
    def __init__(self, app, token: str):
        self.app, self.bearer, self.secret = app, f"Bearer {token}".encode(), f"/{token}/mcp".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] == "http":
            if hmac.compare_digest(scope["path"].encode(), self.secret):
                return await self.app(dict(scope, path="/mcp", raw_path=b"/mcp"), receive, send)
            if hmac.compare_digest(dict(scope["headers"]).get(b"authorization", b""), self.bearer):
                return await self.app(scope, receive, send)
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b"Not found"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-t", "--transport", choices=["stdio", "http"], default="stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("-p", "--port", type=int, default=int(os.getenv("PORT") or 8000))
    a = ap.parse_args()
    if not os.getenv("MCP_WORKSPACE") and ROOT.parent == ROOT:
        sys.exit("Đang đứng ở gốc ổ đĩa: hãy đặt MCP_WORKSPACE")
    if a.transport == "stdio":
        return mcp.run()
    if len(TOKEN) < 24 or not re.fullmatch(r"[A-Za-z0-9_-]+", TOKEN):
        sys.exit("HTTP mode cần MCP_AUTH_TOKEN ≥ 24 ký tự")
    import uvicorn
    uvicorn.run(Auth(mcp.streamable_http_app(), TOKEN), host=a.host, port=a.port, access_log=False)


if __name__ == "__main__":
    main()
