# -*- coding: utf-8 -*-
import os
import unittest

from cli.engine_router import build_plan, find_aria2c, parse_progress_line
from cli.hls import Variant


class PlanTests(unittest.TestCase):
    def test_hls_uses_fragments_not_aria2c(self):
        plan = build_plan(
            Variant(url="https://cdn.example/master.m3u8", kind="hls", height=1080),
            title="Movie", dest_dir="/tmp/ariadm-test", connections=16,
            referer="https://example.com/watch",
        )
        self.assertIn("-N", plan.argv)
        self.assertEqual(plan.argv[plan.argv.index("-N") + 1], "16")
        self.assertIn("--hls-prefer-native", plan.argv)
        self.assertNotIn("--downloader", plan.argv)
        self.assertIn("--referer", plan.argv)
        self.assertEqual(plan.engine, "yt-dlp-hls-native")

    def test_dash_uses_fragments(self):
        plan = build_plan(
            Variant(url="https://cdn.example/manifest.mpd", kind="dash"),
            dest_dir="/tmp/ariadm-test",
        )
        self.assertIn("-N", plan.argv)
        self.assertNotIn("--downloader", plan.argv)

    def test_direct_file_uses_aria2c_when_available(self):
        plan = build_plan(
            Variant(url="https://cdn.example/movie.mp4", kind="file", ext="mp4"),
            dest_dir="/tmp/ariadm-test", connections=16,
        )
        if find_aria2c():
            self.assertIn("--downloader", plan.argv)
            self.assertEqual(plan.argv[plan.argv.index("--downloader") + 1], "aria2c")
            self.assertIn("-x16", " ".join(plan.argv))
            self.assertEqual(plan.engine, "yt-dlp-aria2c")
        else:
            self.assertIn("-N", plan.argv)

    def test_direct_non_video_uses_aria2c_standalone(self):
        plan = build_plan(
            Variant(url="https://cdn.example/archive.zip", kind="file", ext="zip"),
            dest_dir="/tmp/ariadm-test", connections=16,
        )
        if find_aria2c():
            self.assertTrue(os.path.basename(plan.argv[0]).lower().removesuffix(".exe") == "aria2c")
            self.assertEqual(plan.engine, "aria2c")
            self.assertIn("-x16", plan.argv)
            self.assertIn("-s16", plan.argv)
            self.assertIn("-k1M", plan.argv)
        else:
            self.assertIn("-N", plan.argv)

    def test_youtube_adds_remote_components_and_format(self):
        plan = build_plan(
            Variant(url="https://www.youtube.com/watch?v=abc", kind="ytdlp",
                    height=1080, format_id="137"),
            dest_dir="/tmp/ariadm-test",
        )
        self.assertIn("--remote-components", plan.argv)
        self.assertIn("ejs:github", plan.argv)
        self.assertIn("-f", plan.argv)
        self.assertEqual(plan.argv[plan.argv.index("-f") + 1],
                         "137+bestaudio/137/best")

    def test_magnet_uses_aria2c(self):
        plan = build_plan(
            Variant(url="magnet:?xt=urn:btih:abc&dn=Test", kind="torrent"),
            dest_dir="/tmp/ariadm-test",
        )
        self.assertTrue(os.path.basename(plan.argv[0]).lower().removesuffix(".exe") == "aria2c")
        self.assertEqual(plan.engine, "aria2c")
        self.assertIn("--seed-time=0", plan.argv)
        self.assertIn("-d", plan.argv)

    def test_argv_is_a_list_and_never_a_shell_string(self):
        plan = build_plan(
            Variant(url="https://cdn.example/master.m3u8", kind="hls"),
            dest_dir="/tmp/ariadm-test",
        )
        self.assertIsInstance(plan.argv, list)
        self.assertTrue(all(isinstance(arg, str) for arg in plan.argv))
        self.assertFalse(any(arg == "shell=True" for arg in plan.argv))
        self.assertTrue(os.path.basename(plan.argv[0]).lower().removesuffix(".exe") == "yt-dlp")

    def test_output_sanitised(self):
        plan = build_plan(
            Variant(url="https://cdn.example/master.m3u8", kind="hls"),
            title="../../evil", dest_dir="/tmp/ariadm-test",
        )
        self.assertNotIn("..", plan.output_template)
        self.assertNotIn("..", os.path.basename(plan.output_template))

    def test_user_agent_sanitized_and_skipped_for_magnet(self):
        plan = build_plan(
            Variant(url="https://cdn.example/master.m3u8", kind="hls"),
            dest_dir="/tmp/ariadm-test",
            user_agent="Mozilla/5.0\r\nX-Inject: 1",
        )
        self.assertIn("--user-agent", plan.argv)
        ua_val = plan.argv[plan.argv.index("--user-agent") + 1]
        self.assertNotIn("\r", ua_val)
        self.assertNotIn("\n", ua_val)

        too_long = build_plan(
            Variant(url="https://cdn.example/master.m3u8", kind="hls"),
            dest_dir="/tmp/ariadm-test",
            user_agent="A" * 600,
        )
        self.assertNotIn("--user-agent", too_long.argv)

        magnet_plan = build_plan(
            Variant(url="magnet:?xt=urn:btih:abc&dn=Test", kind="torrent"),
            dest_dir="/tmp/ariadm-test",
            user_agent="Mozilla/5.0",
        )
        self.assertNotIn("--user-agent", magnet_plan.argv)

    def test_parse_progress_http_and_torrent_lines(self):
        http_line = "[#2089b0 12.0MiB/100.0MiB(12%) CN:16 DL:4.5MiB/s ETA:19s]"
        torrent_line = "[#a1b2c3 6.0MiB/100.0MiB(6%) CN:8 SD:3 UL:128KiB/s DL:1.2MiB/s ETA:1m18s]"
        p1 = parse_progress_line(http_line)
        p2 = parse_progress_line(torrent_line)
        self.assertIsNotNone(p1)
        self.assertEqual(p1["pct"], 12.0)
        self.assertEqual(p1["size"], "100.0MiB")
        self.assertEqual(p1["speed"], "4.5MiB/s")
        self.assertEqual(p1["eta"], "19s")

        self.assertIsNotNone(p2)
        self.assertEqual(p2["pct"], 6.0)
        self.assertEqual(p2["size"], "100.0MiB")
        self.assertEqual(p2["speed"], "1.2MiB/s")
        self.assertEqual(p2["eta"], "1m18s")


if __name__ == "__main__":
    unittest.main()
