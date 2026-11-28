# -*- coding: utf-8 -*-
import unittest

from cli.hls import (
    Variant,
    parse_master,
    parse_master_subtitles,
    parse_media_playlist,
    parse_quality,
    select_variant,
)

MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,CODECS="avc1.42e01e,mp4a.40.2"
v360/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2800000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2"
https://cdn.example/v720/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,CODECS="avc1.640028,mp4a.40.2"
v1080/index.m3u8
"""


class MasterPlaylistTests(unittest.TestCase):
    def test_parses_variants_and_relative_urls(self):
        variants = parse_master(MASTER, "https://example.com/media/master.m3u8")
        self.assertEqual(len(variants), 3)
        self.assertEqual([v.height for v in variants], [360, 720, 1080])
        self.assertEqual(variants[0].url, "https://example.com/media/v360/index.m3u8")
        self.assertEqual(variants[1].url, "https://cdn.example/v720/index.m3u8")
        self.assertEqual(variants[2].width, 1920)
        self.assertEqual(variants[2].bandwidth, 5000000)
        self.assertIn("avc1.640028", variants[2].codecs)

    def test_select_best(self):
        variants = parse_master(MASTER, "https://example.com/master.m3u8")
        self.assertEqual(select_variant(variants, "best").height, 1080)

    def test_select_exact(self):
        variants = parse_master(MASTER, "https://example.com/master.m3u8")
        self.assertEqual(select_variant(variants, "720p").height, 720)
        self.assertEqual(select_variant(variants, "720").height, 720)

    def test_select_at_most(self):
        variants = parse_master(MASTER, "https://example.com/master.m3u8")
        self.assertEqual(select_variant(variants, "<=720").height, 720)
        self.assertEqual(select_variant(variants, "≤480").height, 360)

    def test_select_lower_fallback(self):
        variants = [Variant(url="https://x/a", height=360), Variant(url="https://x/b", height=720)]
        self.assertEqual(select_variant(variants, "1080p").height, 720)

    def test_quality_parser(self):
        self.assertEqual(parse_quality("best"), ("best", None))
        self.assertEqual(parse_quality("1080p"), ("exact", 1080))
        self.assertEqual(parse_quality("<=720"), ("max", 720))

    def test_media_playlist(self):
        text = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\na.ts\n#EXTINF:4.5,\nb.ts\n#EXT-X-ENDLIST\n"
        duration, segments, live = parse_media_playlist(text)
        self.assertEqual(segments, 2)
        self.assertAlmostEqual(duration, 10.5)
        self.assertFalse(live)

    def test_media_playlist_live(self):
        text = "#EXTM3U\n#EXTINF:6.0,\na.ts\n"
        _duration, _segments, live = parse_media_playlist(text)
        self.assertTrue(live)

    def test_parses_master_subtitles(self):
        text = (
            '#EXTM3U\n'
            '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Tiếng Việt",LANGUAGE="vi",DEFAULT=YES,URI="subs/vi.m3u8"\n'
            '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",DEFAULT=NO,URI="https://cdn.example/en.vtt"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\n720.m3u8\n'
        )
        subs = parse_master_subtitles(text, "https://cdn.example/hls/master.m3u8")
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs[0].url, "https://cdn.example/hls/subs/vi.m3u8")
        self.assertEqual(subs[0].lang, "vi")
        self.assertTrue(subs[0].default)
        self.assertEqual(subs[1].url, "https://cdn.example/en.vtt")
        self.assertEqual(subs[1].lang, "en")


if __name__ == "__main__":
    unittest.main()
