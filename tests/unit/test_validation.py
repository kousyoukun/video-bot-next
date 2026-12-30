import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.config import parse_size  # noqa: E402
from vdl.core.validation import (  # noqa: E402
    detect_platform,
    is_private_host,
    normalize_cookie_content,
    normalize_platform_name,
    parse_quality,
    validate_cookie_content,
    validate_download_url,
)


class UrlValidationTest(unittest.TestCase):
    def test_platform_detection(self):
        self.assertEqual(detect_platform("https://www.youtube.com/watch?v=abc"), "youtube")
        self.assertEqual(detect_platform("https://youtu.be/abc"), "youtube")
        self.assertEqual(detect_platform("https://x.com/user/status/1"), "x")
        self.assertEqual(detect_platform("https://twitter.com/user/status/1"), "x")
        self.assertEqual(detect_platform("https://vimeo.com/123"), "vimeo.com")
        self.assertEqual(detect_platform("https://www.bilibili.com/video/BV1"), "bilibili.com")
        self.assertIsNone(detect_platform("not a url"))

    def test_validate_url_ok(self):
        platform, error = validate_download_url("https://www.youtube.com/watch?v=abc")
        self.assertEqual(platform, "youtube")
        self.assertIsNone(error)
        platform, error = validate_download_url("https://vimeo.com/123")
        self.assertEqual(platform, "vimeo.com")
        self.assertIsNone(error)

    def test_reject_private_and_invalid_scheme(self):
        _, err = validate_download_url("http://127.0.0.1/video")
        self.assertIsNotNone(err)
        _, err = validate_download_url("http://localhost/video")
        self.assertIsNotNone(err)
        _, err = validate_download_url("ftp://youtube.com/watch?v=1")
        self.assertIsNotNone(err)

    def test_optional_whitelist(self):
        _, err = validate_download_url("https://vimeo.com/123", ("youtube", "x"))
        self.assertIsNotNone(err)
        platform, err = validate_download_url(
            "https://www.youtube.com/watch?v=abc", ("youtube", "x")
        )
        self.assertEqual(platform, "youtube")
        self.assertIsNone(err)
        platform, err = validate_download_url(
            "https://player.vimeo.com/video/1", ("vimeo.com",)
        )
        self.assertEqual(platform, "player.vimeo.com")
        self.assertIsNone(err)

    def test_normalize_platform_name(self):
        self.assertEqual(normalize_platform_name("YouTube"), "youtube")
        self.assertEqual(normalize_platform_name(" https://www.BiLiBiLi.com/video "), "bilibili.com")
        self.assertEqual(normalize_platform_name("bilibili.com."), "bilibili.com")
        self.assertIsNone(normalize_platform_name(""))
        self.assertIsNone(normalize_platform_name("../evil"))

    def test_private_host_detection(self):
        self.assertTrue(is_private_host("192.168.1.10"))
        self.assertTrue(is_private_host("::1"))
        self.assertFalse(is_private_host("youtube.com"))


class CookieValidationTest(unittest.TestCase):
    def test_valid_netscape_cookie(self):
        content = (
            "# Netscape HTTP Cookie File\n"
            ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n"
        )
        self.assertIsNone(validate_cookie_content(content, 1024))

    def test_reject_empty_or_invalid(self):
        self.assertIsNotNone(validate_cookie_content("", 1024))
        self.assertIsNotNone(validate_cookie_content("hello world", 1024))
        self.assertIsNotNone(validate_cookie_content("a\tb\tc", 1024))

    def test_reject_oversize(self):
        content = "# Netscape HTTP Cookie File\n" + "a\tb\tc\td\te\tf\tg\n" * 100
        self.assertIsNotNone(validate_cookie_content(content, 64))

    def test_reject_header_without_valid_rows(self):
        content = "# Netscape HTTP Cookie File\n.youtube.com TRUE / TRUE 0 SID abc\n"
        self.assertIsNotNone(validate_cookie_content(content, 1024))

    def test_normalize_space_separated_rows(self):
        content = (
            "# Netscape HTTP Cookie File\n"
            ".youtube.com TRUE / TRUE 0 SID abc\n"
            ".youtube.com TRUE / TRUE 0 HSID def\n"
        )
        normalized = normalize_cookie_content(content)
        self.assertIsNone(validate_cookie_content(normalized, 1024))
        self.assertIn(".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc", normalized)


class PresetTest(unittest.TestCase):
    def test_parse_quality(self):
        self.assertIsNone(parse_quality("max"))
        self.assertEqual(parse_quality("1080p"), 1080)
        self.assertEqual(parse_quality("360P"), 360)
        with self.assertRaises(ValueError):
            parse_quality("999p")

    def test_parse_size(self):
        self.assertEqual(parse_size("512K"), 512 * 1024)
        self.assertEqual(parse_size("2G"), 2 * 1024 ** 3)
        self.assertEqual(parse_size("1048576"), 1048576)
        with self.assertRaises(ValueError):
            parse_size("abc")


if __name__ == "__main__":
    unittest.main()
