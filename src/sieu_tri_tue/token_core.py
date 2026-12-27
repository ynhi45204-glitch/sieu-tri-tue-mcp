"""
Token Core v5 - Maximum Compression Engine
Tối ưu cực đại cho Claude Sonnet (và Grok)
"""

from __future__ import annotations
import hashlib, json, time, os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

# ============================================================
# Cấu hình tối ưu cho Sonnet
# ============================================================
# Sonnet context lớn nhưng đắt → nén sớm và mạnh
DEFAULT_MAX_TOKENS = 200_000          # Claude Sonnet 4 / tương đương
WARN_RATIO = 0.45                     # Cảnh báo sớm hơn bình thường
CRITICAL_RATIO = 0.65                 # Nén mạnh từ 65%
AGGRESSIVE_RATIO = 0.55               # Chế độ aggressive
MIN_RECENT_MESSAGES = 3               # Giữ ít tin nhắn gần nhất hơn
SUMMARY_THRESHOLD = 800               # Token bắt đầu tóm tắt sớm
MAX_SUMMARY_CHARS = 600               # Summary cực ngắn

CACHE_DIR = Path(os.getenv("STT_CACHE") or Path(__file__).parent.parent.parent / "data" / "cache")
MEMORY_DIR = Path(os.getenv("STT_MEMORY") or Path(__file__).parent.parent.parent / "data" / "memory")
CHECKPOINT_DIR = Path(os.getenv("STT_CHECKPOINT") or Path(__file__).parent.parent.parent / "data" / "checkpoints")

for d in (CACHE_DIR, MEMORY_DIR, CHECKPOINT_DIR):
    d.mkdir(parents=True, exist_ok=True)

TTL = 14 * 24 * 3600  # 14 ngày

if __package__:
    from . import store
else:
    from sieu_tri_tue import store
store.restore({"memory": MEMORY_DIR, "checkpoint": CHECKPOINT_DIR})


def write_json(path: Path, data: Any) -> None:
    """Ghi qua file tạm rồi đổi tên, tránh hỏng file khi bị tắt ngang."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


@contextmanager
def locked(folder: Path):
    """Khoá liên tiến trình, để 2 server ghi cùng lúc không mất mục nào."""
    with open(folder / ".lock", "a+b") as fh:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def estimate_tokens(text: str) -> int:
    """Heuristic tối ưu cho tiếng Việt + code (thực tế ~2.8-3.5 char/token)."""
    if not text:
        return 0
    return max(1, len(text) // 3)


def make_token_report(
    original: int = 0,
    current: int = 0,
    saved: int = 0,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    extra: str = "",
) -> Dict[str, Any]:
    """
    Báo cáo token BẮT BUỘC – luôn trả về trong mọi tool liên quan context.
    AI phải nhìn thấy và có thể nhắc lại trong tin nhắn.
    """
    saved = saved or max(0, original - current)
    percent = round((saved / original) * 100, 1) if original else 0
    usage = round((current / max_tokens) * 100, 1) if max_tokens else 0

    report = {
        "original_tokens": original,
        "current_tokens": current,
        "saved_tokens": saved,
        "saved_percent": percent,
        "usage_percent": usage,
        "max_tokens": max_tokens,
        "status": "critical" if usage >= 65 else ("warning" if usage >= 45 else "ok"),
    }
    # Chuỗi ngắn để AI có thể copy vào tin nhắn
    report["display"] = (
        f"📊 Token: {current}/{max_tokens} ({usage}%) | "
        f"Đã tiết kiệm: {saved} token ({percent}%)"
        + (f" | {extra}" if extra else "")
    )
    return report


def content_hash(content: Union[str, bytes]) -> str:
    if isinstance(content, str):
        content = content.encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def short_ref(h: str) -> str:
    return h[:12]


def messages_to_text(messages: List[Dict[str, Any]]) -> str:
    parts = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                c.get("text", str(c)) if isinstance(c, dict) else str(c) for c in content
            )
        parts.append(f"{role}: {content}")
    return "\n".join(parts)


def ultra_summary(text: str, max_chars: int = MAX_SUMMARY_CHARS) -> str:
    """Tóm tắt cực ngắn – ưu tiên giữ đầu + cuối + các dòng quan trọng."""
    text = text.strip()
    if len(text) <= max_chars:
        return text

    lines = text.splitlines()
    if len(lines) <= 8:
        return text[:max_chars] + "…"

    # Giữ 3 dòng đầu + 3 dòng cuối + các dòng chứa từ khóa quan trọng
    important_keywords = ("def ", "class ", "error", "exception", "return", "import", "todo", "fixme", "bug", "fix")
    important = [l for l in lines[3:-3] if any(k in l.lower() for k in important_keywords)][:4]

    head = "\n".join(lines[:3])
    tail = "\n".join(lines[-3:])
    mid = "\n".join(important) if important else "…"

    result = f"{head}\n{mid}\n{tail}"
    if len(result) > max_chars:
        result = result[:max_chars] + "…"
    return result


# ============================================================
# Cache Store (Hash + Reversible + Diff-aware ready)
# ============================================================

class MaxCache:
    def __init__(self):
        self.dir = CACHE_DIR
        self.index_file = self.dir / "index.json"
        self._index: Dict[str, Dict] = self._load()

    def _load(self) -> Dict:
        if self.index_file.exists():
            try:
                return json.loads(self.index_file.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save(self):
        write_json(self.index_file, self._index)

    def _expired(self, e: Dict) -> bool:
        return not e.get("pinned") and time.time() - e.get("created_at", 0) > TTL

    def get(self, key: str) -> Optional[Dict]:
        e = self._index.get(key)
        if e and not self._expired(e):
            return e
        for h, e in self._index.items():
            if short_ref(h) == key and not self._expired(e):
                return e
        return None

    def set(self, content: str, summary: str = "", meta: Optional[Dict] = None, kind: str = "text") -> Dict:
        h = content_hash(content)
        ref = short_ref(h)
        ot = estimate_tokens(content)
        st = estimate_tokens(summary) if summary else 0

        entry = {
            "hash": h, "ref": ref, "kind": kind,
            "summary": summary,
            "original_tokens": ot, "summary_tokens": st,
            "saved_percent": round((1 - st / ot) * 100, 1) if ot else 0,
            "created_at": time.time(),
            "meta": meta or {},
        }
        (self.dir / f"{h}.content").write_text(content, encoding="utf-8")
        with locked(self.dir):
            self._index = self._load()  # gộp thay đổi của tiến trình khác
            if self._index.get(h, {}).get("pinned"):
                entry["pinned"] = True
            self._index[h] = entry
            self._save()
        return {
            "ref": ref, "hash": h, "summary": summary,
            "original_tokens": ot, "summary_tokens": st,
            "saved_percent": entry["saved_percent"], "kind": kind,
        }

    def retrieve(self, ref: str) -> Optional[str]:
        e = self.get(ref)
        if not e:
            return None
        p = self.dir / f"{e['hash']}.content"
        return p.read_text(encoding="utf-8") if p.exists() else None

    def pin(self, ref: str) -> None:
        """Ref được checkpoint giữ thì không hết hạn."""
        with locked(self.dir):
            self._index = self._load()
            for h, e in self._index.items():
                if short_ref(h) == ref:
                    e["pinned"] = True
            self._save()

    def purge(self) -> int:
        with locked(self.dir):
            self._index = self._load()
            dead = [h for h, e in self._index.items() if self._expired(e)]
            for h in dead:
                (self.dir / f"{h}.content").unlink(missing_ok=True)
                del self._index[h]
            self._save()
        return len(dead)

    def stats(self) -> Dict:
        valid = {k: v for k, v in self._index.items() if not self._expired(v)}
        ot = sum(e.get("original_tokens", 0) for e in valid.values())
        st = sum(e.get("summary_tokens", 0) for e in valid.values())
        return {
            "entries": len(valid),
            "original_tokens": ot,
            "summary_tokens": st,
            "saved_tokens": ot - st,
            "saved_percent": round((1 - st / ot) * 100, 1) if ot else 0,
        }


cache = MaxCache()


# ============================================================
# Semantic Project Memory
# ============================================================

class ProjectMemory:
    """Lưu quyết định, convention, kiến trúc – thay thế lịch sử dài."""

    def __init__(self):
        self.file = MEMORY_DIR / "project_memory.json"
        self.data: Dict[str, Any] = self._load()

    def _load(self) -> Dict:
        if self.file.exists():
            try:
                return json.loads(self.file.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                # Giữ lại bản hỏng, không để lần lưu sau ghi đè mất
                os.replace(self.file, self.file.with_name(f"project_memory.corrupt-{time.time_ns()}.json"))
        return {"decisions": [], "conventions": [], "architecture": [], "bugs": [], "notes": []}

    def _save(self):
        write_json(self.file, self.data)
        store.save("memory", self.file)

    def add(self, category: str, content: str, tags: Optional[List[str]] = None):
        with locked(MEMORY_DIR):
            return self._add(category, content, tags)

    def _add(self, category: str, content: str, tags: Optional[List[str]] = None):
        self.data = self._load()
        if category not in self.data:
            self.data[category] = []
        entry = {
            "id": short_ref(content_hash(content + str(time.time()))),
            "content": content,
            "tags": tags or [],
            "created_at": time.time(),
        }
        self.data[category].append(entry)
        # Giữ tối đa 50 entry mỗi loại để không phình
        self.data[category] = self.data[category][-50:]
        self._save()
        return entry

    def search(self, query: str, limit: int = 8) -> List[Dict]:
        self.data = self._load()
        q = query.lower()
        results = []
        for cat, items in self.data.items():
            for item in items:
                if q in item["content"].lower() or any(q in t.lower() for t in item.get("tags", [])):
                    results.append({**item, "category": cat})
        results.sort(key=lambda r: r.get("created_at", 0), reverse=True)
        return results[:max(0, limit)]

    def get_summary(self, max_tokens: int = 1200) -> str:
        """Tạo bản tóm tắt memory cực ngắn để inject vào context."""
        self.data = self._load()
        cats = ("architecture", "decisions", "conventions", "bugs", "notes")
        picked = {c: self.data.get(c, [])[-5:] for c in cats}

        def render() -> str:
            return "\n".join(
                "\n".join([f"## {c.upper()}"] + [f"- {it['content'][:180]}" for it in picked[c]])
                for c in cats if picked[c])

        # Quá dài: bỏ dần mục CŨ nhất của nhóm đông nhất (ưu tiên bỏ notes trước)
        while estimate_tokens(render()) > max_tokens:
            big = max(reversed(cats), key=lambda c: len(picked[c]))
            if len(picked[big]) <= 1:
                break
            picked[big] = picked[big][1:]
        return render()[:max(0, max_tokens) * 3]

    def stats(self) -> Dict:
        self.data = self._load()
        return {k: len(v) for k, v in self.data.items()}


memory = ProjectMemory()


# ============================================================
# Aggressive Compression Engine
# ============================================================

def aggressive_compress(
    messages: List[Dict[str, Any]],
    max_tokens: int = DEFAULT_MAX_TOKENS,
    mode: str = "aggressive",  # normal | aggressive | ultra
) -> Dict[str, Any]:
    """
    Nén cực mạnh cho Sonnet.
    mode=ultra → giữ ít nhất có thể + ưu tiên Project Memory.
    LUÔN trả về token_report để AI báo cáo.
    """
    if not messages:
        report = make_token_report(0, 0, 0, max_tokens)
        return {"messages": [], "refs": [], "strategy": "none", "token_report": report,
                "display": report["display"], "original_tokens": 0, "new_tokens": 0, "saved_percent": 0}

    original = estimate_tokens(messages_to_text(messages))
    if mode not in ("normal", "aggressive", "ultra"):
        mode = "aggressive"
    ratio = {"normal": CRITICAL_RATIO, "aggressive": AGGRESSIVE_RATIO, "ultra": 0.40}[mode]
    limit = int(max_tokens * ratio)

    system = [m for m in messages if m.get("role") == "system"]
    others = [m for m in messages if m.get("role") != "system"]

    # Bỏ khối do lần nén trước chèn vào, tránh nhân đôi
    system = [m for m in system if not str(m.get("content", "")).startswith("[PROJECT MEMORY")]
    history = [m for m in system if str(m.get("content", "")).startswith("[LỊCH SỬ ĐÃ NÉN")]
    system = [m for m in system if m not in history]

    keep_n = MIN_RECENT_MESSAGES if mode != "ultra" else 2
    recent = others[-keep_n:] if len(others) > keep_n else others
    old = others[:-keep_n] if len(others) > keep_n else []

    refs = []
    new_msgs = system[:]

    # Inject Project Memory (thay thế rất nhiều lịch sử)
    mem_summary = memory.get_summary(max_tokens=900)
    if mem_summary:
        new_msgs.append({
            "role": "system",
            "content": f"[PROJECT MEMORY – quan trọng hơn lịch sử cũ]\n{mem_summary}"
        })

    old_text = messages_to_text(history + old)
    if old and len(old_text) <= MAX_SUMMARY_CHARS:
        new_msgs += history + old  # quá ngắn, "nén" chỉ làm phình thêm
    elif old:
        summary = ultra_summary(old_text, max_chars=500)
        result = cache.set(
            content=old_text,
            summary=summary,
            meta={"type": "conversation", "count": len(old)},
            kind="conversation",
        )
        refs.append(result["ref"])
        new_msgs.append({
            "role": "system",
            "content": f"[LỊCH SỬ ĐÃ NÉN – ref={result['ref']} | {len(old)} tin]\n{summary}"
        })
    else:
        new_msgs += history

    new_msgs.extend(recent)
    # Vẫn vượt giới hạn: nén tiếp các tin gần đây (chừa tin mới nhất)
    for i in range(len(new_msgs) - len(recent), len(new_msgs) - 1):
        if estimate_tokens(messages_to_text(new_msgs)) <= limit:
            break
        full = messages_to_text([new_msgs[i]])
        if len(full) <= MAX_SUMMARY_CHARS:
            continue
        result = cache.set(full, ultra_summary(full), meta={"type": "message"}, kind="conversation")
        refs.append(result["ref"])
        new_msgs[i] = {**new_msgs[i], "content": f"[TIN ĐÃ NÉN – ref={result['ref']}]\n{result['summary']}"}
    new_tokens = estimate_tokens(messages_to_text(new_msgs))
    report = make_token_report(original, new_tokens, max_tokens=max_tokens, extra=f"mode={mode}")

    return {
        "messages": new_msgs,
        "refs": refs,
        "original_tokens": original,
        "new_tokens": new_tokens,
        "saved_percent": report["saved_percent"],
        "strategy": f"aggressive-{mode}",
        "memory_injected": bool(mem_summary),
        "over_limit": new_tokens > limit,
        "token_report": report,          # ← BẮT BUỘC
        "display": report["display"],   # ← AI có thể copy nguyên câu này
        "note": "Dùng retrieve_content(ref) nếu cần chi tiết cũ. Project Memory đã được ưu tiên.",
    }


def check_and_suggest(messages: List[Dict[str, Any]], max_tokens: int = DEFAULT_MAX_TOKENS) -> Dict:
    """Proactive check – khuyến nghị mạnh + LUÔN báo token."""
    tokens = estimate_tokens(messages_to_text(messages))
    ratio = tokens / max_tokens if max_tokens else 0
    report = make_token_report(original=tokens, current=tokens, max_tokens=max_tokens)

    if ratio >= CRITICAL_RATIO:
        action = "critical"
        tool = "aggressive_compress"
        msg = "Context đang nguy hiểm. Nên gọi aggressive_compress(mode='ultra') ngay."
    elif ratio >= AGGRESSIVE_RATIO:
        action = "aggressive"
        tool = "aggressive_compress"
        msg = "Nên nén ngay với mode='aggressive'."
    elif ratio >= WARN_RATIO:
        action = "warning"
        tool = "aggressive_compress"
        msg = "Nên cân nhắc nén sớm để giữ headroom."
    else:
        action = "ok"
        tool = None
        msg = "Context còn tốt."

    return {
        "tokens": tokens,
        "max_tokens": max_tokens,
        "usage_percent": report["usage_percent"],
        "action": action,
        "recommended_tool": tool,
        "suggestion": msg,
        "token_report": report,       # ← BẮT BUỘC
        "display": report["display"], # ← AI copy câu này vào tin nhắn
    }
