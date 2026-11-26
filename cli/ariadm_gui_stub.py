#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deprecated stub for ariadm-gui (v2.1 migration notice)."""

import sys


def main() -> int:
    print(
        "AriaDM Desktop GUI (ariadm-gui) đã ngừng phát triển từ phiên bản 2.1.\n"
        "Toàn bộ giao diện quản lý đã được chuyển vào WebExtension (app.html).\n"
        "Hãy mở trình duyệt → bấm biểu tượng AriaDM → 'Mở AriaDM', và chạy daemon:\n"
        "  python3 daemon/server.py"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
