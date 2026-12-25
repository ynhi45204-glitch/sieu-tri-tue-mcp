#!/usr/bin/env python3
"""Lối vào cũ: python mcp_server.py ... -> chạy server 5.2 trong src/."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from sieu_tri_tue.server import main

if __name__ == "__main__":
    main()
