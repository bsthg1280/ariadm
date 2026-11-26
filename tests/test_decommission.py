# -*- coding: utf-8 -*-
"""Decommission verification tests (FR-20)."""

import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class DecommissionTests(unittest.TestCase):
    def test_legacy_gui_and_preview_removed(self):
        self.assertFalse((REPO_ROOT / "gui" / "ariadm_gui.py").exists())
        self.assertFalse((REPO_ROOT / "preview" / "index.html").exists())

    def test_install_sh_has_no_gui_desktop_entry(self):
        content = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("gui/ariadm_gui.py", content)
        self.assertNotIn("[Desktop Entry]", content)
        self.assertIn("Load unpacked", content)

    def test_gui_stub_exits_zero_with_migration_notice(self):
        res = subprocess.run(
            [sys.executable, str(REPO_ROOT / "cli" / "ariadm_gui_stub.py")],
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res.returncode, 0)
        self.assertIn("WebExtension", res.stdout)


if __name__ == "__main__":
    unittest.main()
