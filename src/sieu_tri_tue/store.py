"""Lưu bền Project Memory + checkpoint vào Postgres khi có DATABASE_URL.

Đĩa của host miễn phí bị xoá khi deploy/ngủ: khởi động thì chép từ DB ra file,
mỗi lần ghi file thì chép ngược vào DB. Không có DATABASE_URL thì không làm gì.
"""
from __future__ import annotations
import os
from pathlib import Path

URL = os.getenv("DATABASE_URL", "").strip()


def _connect():
    import psycopg
    conn = psycopg.connect(URL, connect_timeout=15)
    conn.execute("CREATE TABLE IF NOT EXISTS stt_files ("
                 "kind text, name text, body text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(), "
                 "PRIMARY KEY (kind, name))")
    return conn


def save(kind: str, path: Path) -> None:
    if not URL:
        return
    try:
        with _connect() as conn:
            conn.execute("INSERT INTO stt_files (kind, name, body) VALUES (%s, %s, %s) "
                         "ON CONFLICT (kind, name) DO UPDATE SET body = EXCLUDED.body, updated_at = now()",
                         (kind, path.name, path.read_text(encoding="utf-8")))
    except Exception as e:  # không đưa chuỗi kết nối (có mật khẩu) ra ngoài
        raise RuntimeError(f"Đã ghi file nhưng CHƯA lưu được vào database ({type(e).__name__})") from None


def restore(folders: dict) -> int:
    """Lỗi ở đây phải làm server dừng: chạy tiếp với bộ nhớ rỗng sẽ ghi đè mất dữ liệu trong DB."""
    if not URL:
        return 0
    with _connect() as conn:
        rows = conn.execute("SELECT kind, name, body, extract(epoch FROM updated_at) FROM stt_files").fetchall()
    for kind, name, body, at in rows:
        if kind in folders and Path(name).name == name:
            p = folders[kind] / name
            p.write_text(body, encoding="utf-8")
            os.utime(p, (float(at), float(at)))
    return len(rows)
