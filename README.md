# Siêu Trí Tuệ MCP v5.2

MCP server giúp AI làm việc với code mà tốn ít token: chỉ đọc đúng phần cần.

## Cài và chạy

```bash
pip install -e .
export MCP_WORKSPACE=/duong/dan/project   # thư mục AI được phép đọc
python -m sieu_tri_tue.server
```

Chạy HTTP (cổng lấy từ `-p` hoặc biến `PORT`):

```bash
export MCP_AUTH_TOKEN=...   # ≥ 24 ký tự: chữ, số, _ -
python -m sieu_tri_tue.server -t http --host 0.0.0.0
```

| Biến môi trường | Ý nghĩa |
|---|---|
| `MCP_WORKSPACE` | Thư mục làm việc (mặc định: thư mục hiện tại; không nhận gốc ổ đĩa nếu không khai) |
| `MCP_ALLOW_WRITE=1` | Cho phép `write_file_safe`, `edit_file` |
| `MCP_TEST_COMMANDS` | JSON các lệnh cho `run_tests` |
| `MCP_TEST_TIMEOUT` | Giây, mặc định 120 |
| `STT_CACHE`, `STT_MEMORY`, `STT_CHECKPOINT` | Nơi lưu dữ liệu (mặc định `data/`). Trên host xoá đĩa khi deploy, trỏ vào ổ lưu bền |
| `DATABASE_URL` | Postgres để giữ Project Memory + checkpoint qua mỗi lần deploy (không lưu cache) |

```bash
export MCP_TEST_COMMANDS='{"py": ["python", "-m", "pytest", "-q"], "js": ["npm", "test"]}'
```

**Cảnh báo:** bật cùng lúc `MCP_ALLOW_WRITE=1` và `run_tests` nghĩa là AI có thể sửa file test rồi chạy nó,
tức là chạy được code bất kỳ trên máy chủ. Chỉ bật cả hai với workspace và token bạn tin.

## Tool chính

| Tool | Mục đích |
|---|---|
| `outline_file` | Tên hàm/class + số dòng (py, js, ts, tsx, cs) |
| `load_symbol` | Lấy đúng 1 hàm/class |
| `read_lines` | Đọc đúng đoạn dòng |
| `search_in_files` | Tìm, có regex, lọc đuôi file, dòng ngữ cảnh |
| `edit_file` | Thay đúng đoạn |
| `run_tests` | Chạy lệnh test khai sẵn, chỉ trả phần lỗi |
| `retrieve_content` | Lấy lại bản gốc từ `ref`, theo trang |
| `memory_add` / `memory_search` | Ghi nhớ quyết định của project |
| `create_checkpoint` / `load_checkpoint` | Lưu và mở lại phiên |

Về token: `report_tokens`, `check_context`, `aggressive_compress` chỉ tính trên dữ liệu được truyền vào.
MCP không xoá được gì khỏi context của AI, nên không bắt buộc gọi.

## Test

```bash
pip install -e . pytest
pytest -q
```

## Thay đổi ở 5.2

- Bảo mật: `git_diff` không còn lộ file nhạy cảm; chặn thêm `.ssh`, `.aws`, `.pypirc`, keystore, `.GIT`;
  `http_fetch` chặn DNS rebinding.
- Nén: không còn làm dữ liệu to hơn, không chồng bản nén cũ, `normal` khác `aggressive`.
- Dữ liệu: nhiều tiến trình ghi cùng lúc không mất mục nào, ghi file an toàn khi crash, không đổi kiểu xuống dòng, ref của checkpoint không hết hạn.
- Ít tốn token: HTML đổi thành chữ, diff/nội dung dài chia trang.
- Bỏ quy tắc bắt AI báo cáo token trong mọi tin nhắn.
