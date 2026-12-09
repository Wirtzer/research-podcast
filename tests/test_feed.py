from datetime import date, datetime
import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import feed
import podcast

PACIFIC = ZoneInfo("America/Los_Angeles")
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
BASE = "https://podcast-host.example/briefing"


def ready_day(output, day, audio, *, receipt_sha=None):
    ready = output / "newsletter" / day.isoformat() / "ready"
    ready.mkdir(parents=True)
    (ready / "episode.mp3").write_bytes(audio)
    digest = receipt_sha or hashlib.sha256(audio).hexdigest()
    (ready / "receipt.json").write_text(json.dumps({"mp3_sha256": digest, "duration_seconds": 485.3}))
    (ready / "script.txt").write_text("Speaker One: I'm Zoey.\nSpeaker Two: And I'm Easton.\n"
                                      "Speaker One: It's Wednesday. And this is your Daily Briefing. Chips & AI <today>.\n")
    return digest


def fake_verify(held_days=()):
    """Stand in for podcast.verify: pass the receipt through unless the day is held."""
    def verify(ready, day, *, scope):
        assert scope == {"profile": "newsletter"}
        if day in held_days:
            raise podcast.Held("audit stopped")
        receipt = json.loads((ready / "receipt.json").read_bytes())
        if hashlib.sha256((ready / "episode.mp3").read_bytes()).hexdigest() != receipt["mp3_sha256"]:
            raise podcast.Held("published episode bytes differ from their receipt")
        return receipt
    return verify


class PublishTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.output = root / "episodes"
        self.podcast_config = {"profile": "newsletter", "output_dir": str(self.output)}
        self.config = feed.load_config(json.dumps({"podcast_config": "/unused", "feed_dir": str(root / "feed"),
                                                   "base_url": BASE + "/"}).encode())
        self.now = datetime(2026, 12, 10, 7, 30, tzinfo=PACIFIC)

    def episodes(self, today, held=()):
        return feed.verified_episodes(self.podcast_config, today, 14, PACIFIC, "fallback", verify=fake_verify(held))

    def channel(self):
        return ElementTree.parse(self.config["feed_dir"] / "feed.xml").getroot().find("channel")

    def test_only_verified_days_are_published_newest_first(self):
        ready_day(self.output, date(2026, 12, 10), b"new-audio")
        ready_day(self.output, date(2026, 12, 8), b"old-audio")
        ready_day(self.output, date(2026, 12, 9), b"held-audio")
        ready_day(self.output, date(2026, 12, 7), b"bytes", receipt_sha="0" * 64)
        episodes = self.episodes(date(2026, 12, 10), held={"2026-12-09"})
        self.assertEqual([episode["date"] for episode in episodes], [date(2026, 12, 10), date(2026, 12, 8)])
        self.assertEqual(feed.publish(self.config, episodes, self.now), ["2026-12-08.mp3", "2026-12-10.mp3"])
        items = self.channel().findall("item")
        self.assertEqual(items[0].findtext("title"), "Daily Briefing: Thursday, December 10")
        self.assertEqual(items[0].findtext("description"), "Chips & AI <today>.")
        enclosure = items[0].find("enclosure")
        self.assertEqual(enclosure.get("url"), f"{BASE}/episodes/2026-12-10.mp3")
        self.assertEqual(enclosure.get("length"), str(len(b"new-audio")))
        self.assertEqual(items[0].findtext(ITUNES + "duration"), "485")
        self.assertEqual(self.channel().findtext(ITUNES + "block"), "Yes")

    def test_published_episode_stays_when_later_checks_fail_but_not_when_its_copy_breaks(self):
        ready_day(self.output, date(2026, 12, 10), b"audio")
        first = self.episodes(date(2026, 12, 10))
        feed.publish(self.config, first, self.now)
        later = datetime(2026, 12, 11, 7, 30, tzinfo=PACIFIC)
        self.assertEqual(feed.publish(self.config, [], later), ["2026-12-10.mp3"])
        self.assertEqual(self.channel().find("item").findtext("pubDate"), feed.format_datetime(first[0]["published"]))
        (self.config["feed_dir"] / "episodes" / "2026-12-10.mp3").write_bytes(b"corrupt")
        self.assertEqual(feed.publish(self.config, [], later), [])

    def test_episodes_older_than_the_window_are_removed_but_other_files_kept(self):
        episodes = self.config["feed_dir"] / "episodes"
        episodes.mkdir(parents=True)
        (episodes / "2026-11-01.mp3").write_bytes(b"old")
        (episodes / "notes.txt").write_bytes(b"keep")
        feed.publish(self.config, [], self.now)
        self.assertFalse((episodes / "2026-11-01.mp3").exists())
        self.assertTrue((episodes / "notes.txt").exists())

    def test_config_requires_https_base_url(self):
        for change in ({"base_url": "http://host/briefing"}, {"base_url": ""}, {"keep_days": 0},
                       {"path_prefix": "briefing"}):
            raw = {"podcast_config": "/c.json", "feed_dir": "/f", "base_url": BASE, **change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                feed.load_config(json.dumps(raw).encode())


class CommandTests(unittest.TestCase):
    def test_bad_podcast_config_exits_with_a_message_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            for podcast_config in (None, {"profile": "newsletter"}, {"profile": "weekly", "output_dir": "/x"}):
                target = root / "podcast.json"
                if podcast_config is not None:
                    target.write_text(json.dumps(podcast_config))
                config = root / "feed.json"
                config.write_text(json.dumps({"podcast_config": str(target), "feed_dir": str(root / "feed"),
                                              "base_url": BASE}))
                run = subprocess.run([sys.executable, feed.__file__, "publish", str(config)],
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn("podcast_config:", run.stderr)
                self.assertNotIn("Traceback", run.stderr)


class ServerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.feed = Path(scratch.name)
        (self.feed / "episodes").mkdir()
        self.audio = bytes(range(256)) * 40
        (self.feed / "episodes" / "2026-12-10.mp3").write_bytes(self.audio)
        (self.feed / "feed.xml").write_text("<rss/>")
        (self.feed / "secret.txt").write_text("no")
        self.server = feed.ThreadingHTTPServer(("127.0.0.1", 0), feed.handler_for(self.feed, "/briefing"))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path, headers=None, method="GET"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response, body

    def test_feed_and_episode_are_served_with_or_without_the_path_prefix(self):
        for path in ("/feed.xml", "/briefing/feed.xml"):
            self.assertEqual(self.get(path)[1], b"<rss/>")
        response, body = self.get("/briefing/episodes/2026-12-10.mp3")
        self.assertEqual((response.status, response.getheader("Content-Type"), body), (200, "audio/mpeg", self.audio))

    def test_byte_ranges_return_partial_content(self):
        response, body = self.get("/episodes/2026-12-10.mp3", {"Range": "bytes=100-199"})
        self.assertEqual((response.status, body), (206, self.audio[100:200]))
        self.assertEqual(response.getheader("Content-Range"), f"bytes 100-199/{len(self.audio)}")
        self.assertEqual(self.get("/episodes/2026-12-10.mp3", {"Range": "bytes=-10"})[1], self.audio[-10:])
        self.assertEqual(self.get("/episodes/2026-12-10.mp3", {"Range": f"bytes={len(self.audio)}-"})[0].status, 416)
        for header in ("bytes=0-1,5-6", "items=0-5"):
            self.assertEqual(self.get("/episodes/2026-12-10.mp3", {"Range": header})[0].status, 200, header)
        response, body = self.get("/episodes/2026-12-10.mp3", method="HEAD")
        self.assertEqual((response.status, body, response.getheader("Content-Length")), (200, b"", str(len(self.audio))))

    def test_anything_outside_the_allowlist_is_not_found(self):
        for path in ("/secret.txt", "/../feed.xml", "/episodes/../secret.txt", "/briefing/episodes/x.mp3", "/"):
            self.assertEqual(self.get(path)[0].status, 404, path)


if __name__ == "__main__":
    unittest.main()
