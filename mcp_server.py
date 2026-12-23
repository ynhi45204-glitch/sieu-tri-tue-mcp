#!/usr/bin/env python3
"""Sieu Tri Tue MCP v4.1 - stdio + Streamable HTTP, dung cho Claude va Grok."""
from __future__ import annotations

import argparse, ast, base64, difflib, hashlib, hmac, ipaddress, json, math, operator, os
import platform, re, socket, subprocess, sys, uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

try:
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings
except ImportError:
    sys.exit('Cai thu vien: pip install "mcp[cli]>=1.20,<2"')

VERSION = "4.1.0"
ROOT = Path(os.getenv("MCP_WORKSPACE") or os.getcwd()).expanduser().resolve()
TOKEN = os.getenv("MCP_AUTH_TOKEN", "").strip()
ALLOW_WRITE = os.getenv("MCP_ALLOW_WRITE") == "1"
MAX_BYTES = 524_288
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "Library"}
SECRET = re.compile(r"(^\.env)|(\.(pem|key|p12|pfx)$)|(^id_(rsa|ed25519|ecdsa))|(^\.(npmrc|netrc|git-credentials)$)|(credential|secret)", re.I)

mcp = FastMCP(
    "sieu-tri-tue",
    instructions="Doc file, phan tich code, git va tien ich trong thu muc lam viec.",
    stateless_http=True, json_response=True,
    # Che do HTTP da bat buoc token, nen cho phep ten mien cua tunnel/hosting.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)

def _path(path: str = ".") -> Path:
    p = (ROOT / path).resolve()
    if p != ROOT and ROOT not in p.parents:
        raise PermissionError("Duong dan nam ngoai thu muc lam viec")
    rel = p.relative_to(ROOT).parts
    if ".git" in rel or any(SECRET.search(x) for x in rel):
        raise PermissionError("File nhay cam, khong cho phep")
    return p

def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()

def _walk(base: Path):
    for d, dirs, files in os.walk(base):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not SECRET.search(x))
        for f in sorted(files):
            try:
                yield _path(str(Path(d, f)))
            except (PermissionError, OSError):
                continue

def _text(p: Path) -> str:
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("File lon hon 512 KB")
    return p.read_text(encoding="utf-8", errors="replace")

# ---- He thong ----
@mcp.tool()
def system_info() -> dict:
    """He dieu hanh va phien ban Python."""
    return {"os": platform.system(), "python": platform.python_version(), "version": VERSION}

@mcp.tool()
def server_status() -> dict:
    """Kiem tra server."""
    return {"status": "online", "version": VERSION, "write_enabled": ALLOW_WRITE}

@mcp.tool()
def current_time() -> str:
    """Gio hien tai cua may chu (ISO 8601)."""
    return datetime.now().astimezone().isoformat()

# ---- File ----
@mcp.tool()
def list_directory(path: str = ".") -> list[str]:
    """Liet ke mot thu muc."""
    return sorted(x.name + ("/" if x.is_dir() else "") for x in _path(path).iterdir() if not SECRET.search(x.name))[:500]

@mcp.tool()
def directory_tree(path: str = ".", max_files: int = 300) -> list[str]:
    """Cay file (bo qua .git, node_modules...)."""
    out = []
    for f in _walk(_path(path)):
        out.append(_rel(f))
        if len(out) >= min(max_files, 2000): break
    return out

@mcp.tool()
def find_files(pattern: str, path: str = ".") -> list[str]:
    """Tim file theo mau, vi du *.py."""
    out = []
    for f in _walk(_path(path)):
        if f.match(pattern):
            out.append(_rel(f))
            if len(out) >= 200: break
    return out

@mcp.tool()
def read_file_safe(path: str) -> str:
    """Doc file van ban (toi da 512 KB)."""
    return _text(_path(path))

@mcp.tool()
def write_file_safe(path: str, content: str) -> str:
    """Ghi file (chi khi MCP_ALLOW_WRITE=1)."""
    if not ALLOW_WRITE:
        raise PermissionError("Ghi file dang tat. Dat MCP_ALLOW_WRITE=1 de bat.")
    p = _path(path)
    if len(content.encode()) > MAX_BYTES: raise ValueError("Noi dung lon hon 512 KB")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"Da ghi {_rel(p)}"

@mcp.tool()
def search_in_files(text: str, path: str = ".") -> list[str]:
    """Tim chuoi trong cac file."""
    out = []
    for f in _walk(_path(path)):
        if f.stat().st_size > MAX_BYTES: continue
        for i, line in enumerate(_text(f).splitlines(), 1):
            if text in line:
                out.append(f"{_rel(f)}:{i}: {line.strip()[:200]}")
                if len(out) >= 100: return out
    return out

@mcp.tool()
def diff_files(a: str, b: str) -> str:
    """So sanh hai file."""
    return "".join(difflib.unified_diff(_text(_path(a)).splitlines(True), _text(_path(b)).splitlines(True), a, b))[:50_000]

# ---- Phan tich code ----
@mcp.tool()
def analyze_code_structure(path: str) -> dict:
    """Dem dong, liet ke ham/lop (chi tiet voi Python)."""
    p = _path(path); src = _text(p)
    res = {"file": _rel(p), "lines": len(src.splitlines())}
    if p.suffix == ".py":
        nodes = list(ast.walk(ast.parse(src)))
        res["functions"] = [n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        res["classes"] = [n.name for n in nodes if isinstance(n, ast.ClassDef)]
    return res

@mcp.tool()
def analyze_folder(path: str = ".") -> dict:
    """Thong ke so file theo duoi."""
    count: dict[str, int] = {}
    for i, f in enumerate(_walk(_path(path))):
        if i >= 5000: break
        count[f.suffix or "(khong duoi)"] = count.get(f.suffix or "(khong duoi)", 0) + 1
    return count

# ---- Git (chi doc) ----
def _git(*args: str) -> str:
    if not (ROOT / ".git").is_dir():
        raise ValueError("Thu muc lam viec khong phai goc cua mot repo git")
    r = subprocess.run(["git", "-C", str(ROOT), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *args],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    return (r.stdout if r.returncode == 0 else r.stderr)[:50_000]

SAFE_PATHS = ["--", ".", ":(exclude,icase,glob)**/.env*", ":(exclude,icase,glob)**/*secret*",
              ":(exclude,icase,glob)**/*credential*", ":(exclude,glob)**/*.pem", ":(exclude,glob)**/*.key"]

@mcp.tool()
def git_status() -> str:
    """Trang thai repo."""
    return _git("status", "--short", "--branch")

@mcp.tool()
def git_log(limit: int = 20) -> str:
    """Lich su commit."""
    return _git("log", "--oneline", f"-n{max(1, min(limit, 100))}")

@mcp.tool()
def git_diff(staged: bool = False) -> str:
    """Thay doi chua commit."""
    return _git("diff", "--no-ext-diff", "--no-textconv", *(["--staged"] if staged else []), *SAFE_PATHS)

@mcp.tool()
def git_branch() -> str:
    """Cac nhanh."""
    return _git("branch", "--all")

# ---- Mang ----
def _check_url(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Chi ho tro http/https")
    for info in socket.getaddrinfo(u.hostname, u.port or 443):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise PermissionError("Khong truy cap dia chi noi bo")

class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

@mcp.tool()
def http_fetch(url: str) -> str:
    """Tai noi dung mot trang web cong khai (GET)."""
    _check_url(url)
    opener = build_opener(ProxyHandler({}), _Redirect)
    with opener.open(Request(url, headers={"User-Agent": "sieu-tri-tue"}), timeout=20) as r:
        return r.read(100_000).decode("utf-8", errors="replace")

# ---- Tien ich ----
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
       ast.USub: operator.neg, ast.UAdd: operator.pos}

@mcp.tool()
def calc(expression: str) -> float:
    """May tinh, vi du (2+3)*4."""
    def ev(n):
        if isinstance(n, ast.Constant) and type(n.value) in (int, float): return float(n.value)
        if isinstance(n, ast.UnaryOp): return OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.BinOp): return OPS[type(n.op)](ev(n.left), ev(n.right))
        raise ValueError("Bieu thuc khong hop le")
    if len(expression) > 200: raise ValueError("Bieu thuc qua dai")
    result = ev(ast.parse(expression, mode="eval").body)
    if isinstance(result, complex) or not math.isfinite(result): raise ValueError("Ket qua khong hop le")
    return result

@mcp.tool()
def hash_text(text: str, algorithm: str = "sha256") -> str:
    """Bam van ban: md5, sha1, sha256, sha512."""
    if algorithm not in {"md5", "sha1", "sha256", "sha512"}: raise ValueError("Thuat toan khong ho tro")
    return hashlib.new(algorithm, text.encode()).hexdigest()

@mcp.tool()
def base64_tool(text: str, decode: bool = False) -> str:
    """Ma hoa / giai ma base64."""
    return base64.b64decode(text).decode("utf-8", "replace") if decode else base64.b64encode(text.encode()).decode()

@mcp.tool()
def uuid_gen() -> str:
    """Tao UUID v4."""
    return str(uuid.uuid4())

# ---- HTTP + xac thuc ----
class Auth:
    """Nhan 'Authorization: Bearer <token>' tai /mcp, hoac duong dan bi mat /<token>/mcp."""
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
            # 404 (khong phai 401) de client khong tuong can dang nhap OAuth.
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b"Not found"})

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-t", "--transport", choices=["stdio", "http"], default="stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("-p", "--port", type=int, default=8000)
    a = ap.parse_args()
    if a.transport == "stdio":
        return mcp.run()
    if len(TOKEN) < 24 or not re.fullmatch(r"[A-Za-z0-9_-]+", TOKEN):
        sys.exit("Che do HTTP can MCP_AUTH_TOKEN tu 24 ky tu (chu, so, - _).")
    import uvicorn
    uvicorn.run(Auth(mcp.streamable_http_app(), TOKEN), host=a.host, port=a.port, access_log=False)

if __name__ == "__main__":
    main()
