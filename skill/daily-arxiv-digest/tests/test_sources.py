import importlib.util
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / "scripts" / "arxiv_digest.py"
SPEC = importlib.util.spec_from_file_location("arxiv_digest_sources", SCRIPT)
digest = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = digest
SPEC.loader.exec_module(digest)
import sources


RSS_ITEM = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
 xmlns:arxiv="http://arxiv.org/schemas/atom"
 xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <lastBuildDate>Mon, 14 Sep 2026 05:00:00 +0000</lastBuildDate>
    <skipDays><day>Saturday</day><day>Sunday</day></skipDays>
    <item>
      <title>Industrial Recommendation from Daily Feeds</title>
      <link>https://arxiv.org/abs/2609.12345</link>
      <description>arXiv:2609.12345v1 Announce Type: new
Abstract: We study a production recommender system.</description>
      <guid isPermaLink="false">oai:arXiv.org:2609.12345v1</guid>
      <category>cs.IR</category>
      <pubDate>Mon, 14 Sep 2026 05:00:00 +0000</pubDate>
      <arxiv:announce_type>new</arxiv:announce_type>
      <dc:creator>Alice Zhang, Bo Li</dc:creator>
    </item>
  </channel>
</rss>
"""

EMPTY_ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
 xmlns:arxiv="http://arxiv.org/schemas/atom"></feed>
"""


class RssParsingTests(unittest.TestCase):
    def test_capture_preserves_rss_metadata_without_state(self):
        with tempfile.TemporaryDirectory() as td, patch.object(sources, "request_bytes", return_value=(RSS_ITEM, digest.RSS_URL, "rss")) as request:
            path = digest.capture(Path(td))
            batch = digest.load_json(path, {})
            paper = batch["papers"][0]
            self.assertEqual(RSS_ITEM, path.with_name("rss.xml").read_bytes())
            self.assertEqual("2609.12345v1", paper["versioned_id"])
            self.assertEqual("We study a production recommender system.", paper["abstract"])
            self.assertEqual(["Alice Zhang", "Bo Li"], paper["authors"])
            request.assert_called_once_with(digest.RSS_URL, attempts=2)

    def test_backfill_uses_api_only_and_records_successful_empty_window(self):
        with tempfile.TemporaryDirectory() as td, patch.object(sources, "request_bytes", return_value=(EMPTY_ATOM, digest.API_ENDPOINTS[0], "atom")) as request:
            path = digest.backfill(Path(td), datetime(2026,9,10,tzinfo=timezone.utc), datetime(2026,9,14,tzinfo=timezone.utc))
            history = digest.load_json(path, {})
            self.assertEqual([], history["papers"])
            self.assertEqual([digest.API_ENDPOINTS[0]], history["sources"])
            self.assertEqual(1, len(history["source_paths"]))
            self.assertEqual(digest.API_ENDPOINTS[0], request.call_args.args[0])

    def test_dated_empty_rss_is_saved_without_api(self):
        item = RSS_ITEM[RSS_ITEM.index(b"    <item>"):RSS_ITEM.index(b"    </item>") + 12]
        feed = RSS_ITEM.replace(item, b"").replace(b"<channel>", b"<channel><pubDate>Mon, 14 Sep 2026 05:00:00 +0000</pubDate>")
        with tempfile.TemporaryDirectory() as td, patch.object(sources, "request_bytes", return_value=(feed, digest.RSS_URL, "rss")) as request:
            path = digest.capture(Path(td))
            self.assertEqual([], digest.load_json(path, {})["papers"])
            request.assert_called_once()


if __name__ == "__main__":
    unittest.main()

