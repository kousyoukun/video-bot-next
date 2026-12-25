import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.core.quality import (  # noqa: E402
    next_candidate,
    pick_initial_candidate,
    rank_candidates,
)

GB = 1024 ** 3

FORMATS = [
    {
        "format_id": "137",
        "height": 1080,
        "vcodec": "avc1",
        "acodec": "none",
        "tbr": 4500,
        "filesize": int(1.0 * GB),
    },
    {
        "format_id": "136",
        "height": 720,
        "vcodec": "avc1",
        "acodec": "none",
        "tbr": 2500,
        "filesize": int(0.5 * GB),
    },
    {
        "format_id": "135",
        "height": 480,
        "vcodec": "avc1",
        "acodec": "none",
        "tbr": 1200,
        "filesize": int(0.2 * GB),
    },
    {
        "format_id": "140",
        "height": None,
        "vcodec": "none",
        "acodec": "mp4a",
        "abr": 128,
        "filesize": int(0.05 * GB),
    },
    {
        "format_id": "18",
        "height": 360,
        "vcodec": "avc1",
        "acodec": "mp4a",
        "tbr": 500,
        "filesize": int(0.1 * GB),
    },
]


class QualityTest(unittest.TestCase):
    def test_rank_default_max_orders_high_to_low(self):
        cands = rank_candidates(FORMATS, "max")
        self.assertEqual(cands[0].format_selector, "137+140")
        self.assertEqual(cands[0].estimated_size, int(1.05 * GB))
        self.assertEqual([c.height for c in cands], [1080, 720, 480, 360])
        self.assertEqual(cands[-1].format_selector, "18")

    def test_quality_cap_filters_higher_formats(self):
        cands = rank_candidates(FORMATS, "720p")
        self.assertTrue(all((c.height or 0) <= 720 for c in cands))
        self.assertEqual(cands[0].format_selector, "136+140")

    def test_pick_initial_fits_highest(self):
        cands = rank_candidates(FORMATS, "max")
        cand, downgraded = pick_initial_candidate(cands, 2 * GB)
        self.assertIsNotNone(cand)
        self.assertEqual(cand.format_selector, "137+140")
        self.assertFalse(downgraded)

    def test_pick_initial_downgrades_when_over_2gb(self):
        cands = rank_candidates(FORMATS, "max")
        cand, downgraded = pick_initial_candidate(cands, int(0.6 * GB))
        self.assertIsNotNone(cand)
        self.assertEqual(cand.format_selector, "136+140")
        self.assertTrue(downgraded)

    def test_pick_initial_returns_none_when_all_oversize(self):
        cands = rank_candidates(FORMATS, "max")
        cand, downgraded = pick_initial_candidate(cands, int(0.01 * GB))
        self.assertIsNone(cand)
        self.assertTrue(downgraded)

    def test_unknown_size_candidate_is_allowed(self):
        formats = [
            {
                "format_id": "137",
                "height": 1080,
                "vcodec": "avc1",
                "acodec": "none",
                "tbr": 4500,
            }
        ]
        cands = rank_candidates(formats, "max")
        self.assertIsNone(cands[0].estimated_size)
        cand, downgraded = pick_initial_candidate(cands, 2 * GB)
        self.assertIsNotNone(cand)
        self.assertFalse(downgraded)

    def test_next_candidate_walks_down(self):
        cands = rank_candidates(FORMATS, "max")
        nxt = next_candidate(cands, cands[0])
        self.assertEqual(nxt.format_selector, "136+140")
        last = next_candidate(cands, cands[-1])
        self.assertIsNone(last)

    def test_fallback_when_no_formats(self):
        cands = rank_candidates([], "1080p")
        self.assertEqual(len(cands), 1)
        self.assertIn("height<=1080", cands[0].format_selector)


if __name__ == "__main__":
    unittest.main()
