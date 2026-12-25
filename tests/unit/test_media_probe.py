import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.worker.downloader import probe_media_metadata  # noqa: E402
from vdl.worker.uploader import build_video_attributes  # noqa: E402


class VideoAttributesTest(unittest.TestCase):
    def test_build_attributes_uses_real_dimensions(self):
        attrs = build_video_attributes(1920, 1080, 641.4)
        self.assertIsNotNone(attrs)
        self.assertEqual(len(attrs), 1)
        video = attrs[0]
        self.assertEqual(video.w, 1920)
        self.assertEqual(video.h, 1080)
        self.assertEqual(video.duration, 641)
        self.assertTrue(video.supports_streaming)

    def test_build_attributes_returns_none_without_dimensions(self):
        self.assertIsNone(build_video_attributes(0, 0, 10))
        self.assertIsNone(build_video_attributes(None, 1080, 10))

    def test_telethon_uses_explicit_attributes_over_square_fallback(self):
        from telethon import utils
        from telethon.tl import types

        tmp = tempfile.mktemp(suffix=".mp4")
        try:
            with open(tmp, "wb") as fh:
                fh.write(b"0" * 64)
            attrs = build_video_attributes(1280, 720, 95)
            result, _mime = utils.get_attributes(
                tmp, attributes=attrs, supports_streaming=True
            )
            video = next(
                a for a in result if isinstance(a, types.DocumentAttributeVideo)
            )
            self.assertEqual((video.w, video.h, video.duration), (1280, 720, 95))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "ffmpeg/ffprobe not available",
)
class MediaProbeTest(unittest.TestCase):
    def test_probe_media_metadata_reads_16_9_dimensions(self):
        tmpdir = tempfile.mkdtemp(prefix="vdl_probe_")
        path = os.path.join(tmpdir, "sample.mp4")
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=size=320x180:rate=10",
                    "-t",
                    "1",
                    "-pix_fmt",
                    "yuv420p",
                    path,
                ],
                check=True,
                timeout=30,
            )
            meta = probe_media_metadata(path)
            self.assertEqual(meta.get("width"), 320)
            self.assertEqual(meta.get("height"), 180)
            self.assertAlmostEqual(meta.get("duration"), 1.0, delta=0.2)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_probe_missing_file_returns_empty(self):
        self.assertEqual(probe_media_metadata("/tmp/does-not-exist-vdl.mp4"), {})


if __name__ == "__main__":
    unittest.main()
