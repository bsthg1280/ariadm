# -*- coding: utf-8 -*-
import os
import unittest

from cli.util import (
    job_id,
    sanitize_filename,
    split_template,
    validate_url,
)


class FilenameTests(unittest.TestCase):
    def test_removes_path_separators(self):
        self.assertNotIn("/", sanitize_filename("../../etc/passwd"))
        self.assertNotIn("\\", sanitize_filename("a\\b\\c"))
        self.assertNotIn("..", sanitize_filename(".."))

    def test_strips_windows_reserved(self):
        self.assertEqual(sanitize_filename('a<b>c:d"e|f?g*h'), "abcdefgh")

    def test_limits_length(self):
        self.assertLessEqual(len(sanitize_filename("x" * 300)), 100)

    def test_empty_fallback(self):
        self.assertEqual(sanitize_filename(""), "video")
        self.assertEqual(sanitize_filename("..."), "video")

    def test_output_template(self):
        tmp_abs = os.path.abspath("/tmp")
        self.assertEqual(split_template("Phim.mp4", "/tmp", "title"), os.path.join(tmp_abs, "Phim.mp4"))
        self.assertEqual(split_template("Phim", "/tmp", "title"), os.path.join(tmp_abs, "Phim.%(ext)s"))
        self.assertEqual(split_template("%(title)s.%(ext)s", "/tmp", "title"),
                         "%(title)s.%(ext)s")


class JobIdTests(unittest.TestCase):
    def test_stable(self):
        self.assertEqual(job_id("https://x/a", "best"), job_id("https://x/a", "best"))

    def test_quality_changes_id(self):
        self.assertNotEqual(job_id("https://x/a", "best"), job_id("https://x/a", "720p"))

    def test_length(self):
        self.assertEqual(len(job_id("https://x/a")), 12)


class UrlSafetyTests(unittest.TestCase):
    def test_rejects_file_scheme(self):
        with self.assertRaises(ValueError):
            validate_url("file:///etc/passwd")

    def test_rejects_data_scheme(self):
        with self.assertRaises(ValueError):
            validate_url("data:text/html,hi")

    def test_rejects_private_by_default(self):
        with self.assertRaises(ValueError):
            validate_url("http://127.0.0.1/x")

    def test_allows_private_when_opted_in(self):
        self.assertEqual(validate_url("http://127.0.0.1/x", allow_private=True),
                         "http://127.0.0.1/x")

    def test_magnet_passthrough(self):
        url = "magnet:?xt=urn:btih:abc"
        self.assertEqual(validate_url(url), url)


if __name__ == "__main__":
    unittest.main()
