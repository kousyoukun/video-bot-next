import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.config import Settings, load_settings  # noqa: E402
from vdl.worker.downloader import _base_opts  # noqa: E402


class PotProviderOptsTest(unittest.TestCase):
    def test_extractor_args_added_when_configured(self):
        opts = _base_opts(pot_provider_url="http://bgutil-provider:4416")
        self.assertEqual(
            opts["extractor_args"],
            {"youtubepot-bgutilhttp": {"base_url": ["http://bgutil-provider:4416"]}},
        )

    def test_extractor_args_omitted_when_empty(self):
        self.assertNotIn("extractor_args", _base_opts())
        self.assertNotIn("extractor_args", _base_opts(pot_provider_url=""))

    def test_default_pot_provider_url_empty(self):
        self.assertEqual(Settings().download.pot_provider_url, "")

    def test_settings_load_pot_provider_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.toml")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('[download]\npot_provider_url = "http://bgutil-provider:4416"\n')
            settings = load_settings(path)
            self.assertEqual(
                settings.download.pot_provider_url, "http://bgutil-provider:4416"
            )


if __name__ == "__main__":
    unittest.main()
