#!/usr/bin/env python3
"""Publish verified episodes to a private podcast RSS feed, and serve it.

    python3 feed.py publish feed.json   # run after each scheduled episode
    python3 feed.py serve feed.json     # keep running; put Tailscale Serve or a web server in front

Only episodes that pass `podcast.py check` (script, receipt and MP3 hashes) are added.
An episode stays listed until it leaves the window, even if a later check fails.
"""

import argparse
from datetime import date, datetime, timedelta
from email.utils import format_datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlsplit
from xml.sax.saxutils import escape, quoteattr
from zoneinfo import ZoneInfo

import podcast

EPISODE_NAME = re.compile(r"\d{4}-\d{2}-\d{2}\.mp3")
ALLOWED = re.compile(r"/(feed\.xml|episodes/\d{4}-\d{2}-\d{2}\.mp3)")
RANGE = re.compile(r"bytes=(\d*)-(\d*)")
SPEAKER = re.compile(r"^Speaker (?:One|Two):\s*")
TYPES = {".xml": "application/rss+xml; charset=utf-8", ".mp3": "audio/mpeg"}
DEFAULTS = {"title": "Daily Briefing", "description": "A two-host briefing. Private feed.",
            "author": "Research Podcast", "keep_days": 14, "timezone": "America/Los_Angeles",
            "port": 35590, "path_prefix": ""}


def load_config(raw):
    config = {**DEFAULTS, **json.loads(raw)}
    for key in ("podcast_config", "feed_dir", "base_url"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise ValueError(f"set {key}")
    base = urlsplit(config["base_url"])
    if base.scheme != "https" or not base.hostname or base.query or base.fragment:
        raise ValueError("base_url must be an https address with no query, such as https://host/briefing")
    if type(config["keep_days"]) is not int or not 1 <= config["keep_days"] <= 90:
        raise ValueError("keep_days must be 1 to 90")
    prefix = config["path_prefix"]
    if prefix and not re.fullmatch(r"(/[A-Za-z0-9._-]+)+", prefix):
        raise ValueError("path_prefix looks like /briefing")
    return {**config, "base_url": config["base_url"].rstrip("/"), "timezone": ZoneInfo(config["timezone"]),
            "feed_dir": Path(config["feed_dir"]), "podcast_config": Path(config["podcast_config"])}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def episode_text(script, fallback):
    """Use the host's preview line (the one after the show name) as the episode description."""
    lines = [SPEAKER.sub("", line).strip() for line in script.splitlines() if line.strip()]
    for line in lines:
        if "Daily Briefing" in line:
            hook = line.split("Daily Briefing", 1)[1].lstrip(". ").strip()
            if hook:
                return hook[:400]
    return fallback


def verified_episodes(podcast_config, today, keep_days, zone, fallback, verify=podcast.verify):
    """Return episodes from the window that pass the engine's check, newest first."""
    scope = podcast.episode_scope(podcast_config)
    found = []
    for back in range(keep_days):
        day = (today - timedelta(days=back)).isoformat()
        ready = podcast.episode_directory(podcast_config, day) / "ready"
        try:
            receipt = verify(ready, day, scope=scope)
            found.append({"date": date.fromisoformat(day), "mp3": ready / "episode.mp3",
                          "mp3_sha256": receipt["mp3_sha256"], "duration": receipt["duration_seconds"],
                          "published": datetime.fromtimestamp((ready / "receipt.json").stat().st_mtime, zone),
                          "text": episode_text((ready / "script.txt").read_text(), fallback)})
        except FileNotFoundError:
            continue
        except (podcast.Held, ValueError, KeyError, TypeError, OSError) as error:
            print(json.dumps({"date": day, "skipped": f"{type(error).__name__}: {error}"[:200]}), file=sys.stderr)
    return found


def item_xml(config, episode, size):
    day = episode["date"]
    title = f"{config['title']}: {day.strftime('%A, %B')} {day.day}"
    url = f"{config['base_url']}/episodes/{day.isoformat()}.mp3"
    return (f"    <item>\n"
            f"      <title>{escape(title)}</title>\n"
            f"      <description>{escape(episode['text'])}</description>\n"
            f"      <itunes:summary>{escape(episode['text'])}</itunes:summary>\n"
            f"      <pubDate>{format_datetime(episode['published'])}</pubDate>\n"
            f"      <enclosure url={quoteattr(url)} length=\"{size}\" type=\"audio/mpeg\"/>\n"
            f"      <guid isPermaLink=\"false\">episode-{day.isoformat()}-{episode['mp3_sha256'][:16]}</guid>\n"
            f"      <itunes:duration>{int(round(episode['duration']))}</itunes:duration>\n"
            f"      <itunes:episodeType>full</itunes:episodeType>\n"
            f"      <itunes:explicit>false</itunes:explicit>\n"
            f"    </item>\n")


def feed_xml(config, items, now):
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<rss version=\"2.0\" xmlns:itunes=\"http://www.itunes.com/dtds/podcast-1.0.dtd\">\n"
            "  <channel>\n"
            f"    <title>{escape(config['title'])}</title>\n"
            f"    <link>{escape(config['base_url'])}/feed.xml</link>\n"
            "    <language>en-us</language>\n"
            f"    <description>{escape(config['description'])}</description>\n"
            f"    <itunes:summary>{escape(config['description'])}</itunes:summary>\n"
            f"    <itunes:author>{escape(config['author'])}</itunes:author>\n"
            "    <itunes:type>episodic</itunes:type>\n"
            "    <itunes:explicit>false</itunes:explicit>\n"
            "    <itunes:block>Yes</itunes:block>\n"
            "    <itunes:category text=\"News\"><itunes:category text=\"Daily News\"/></itunes:category>\n"
            f"    <lastBuildDate>{format_datetime(now)}</lastBuildDate>\n"
            + "".join(items) +
            "  </channel>\n"
            "</rss>\n")


def atomic_write(path, data):
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def load_published(feed_dir):
    try:
        rows = json.loads((feed_dir / "published.json").read_bytes())
    except (FileNotFoundError, ValueError):
        return {}
    return {row["date"]: row for row in rows
            if isinstance(row, dict) and EPISODE_NAME.fullmatch(f"{row.get('date')}.mp3")}


def publish(config, episodes, now):
    """Copy new verified episodes, keep intact published ones in the window, rewrite feed.xml."""
    feed_dir = config["feed_dir"]
    episodes_dir = feed_dir / "episodes"
    episodes_dir.mkdir(parents=True, exist_ok=True)
    published = load_published(feed_dir)
    for episode in episodes:
        stamp = episode["date"].isoformat()
        target = episodes_dir / f"{stamp}.mp3"
        if not target.exists() or sha256(target) != episode["mp3_sha256"]:
            temporary = episodes_dir / f".{stamp}.mp3.tmp"
            shutil.copyfile(episode["mp3"], temporary)
            if sha256(temporary) != episode["mp3_sha256"]:
                temporary.unlink()
                continue
            os.replace(temporary, target)
        earlier = published.get(stamp, {})
        same = earlier.get("mp3_sha256") == episode["mp3_sha256"]
        published[stamp] = {"date": stamp, "mp3_sha256": episode["mp3_sha256"], "duration": episode["duration"],
                            "text": episode["text"],
                            "published": earlier["published"] if same else episode["published"].isoformat()}
    oldest = now.date() - timedelta(days=config["keep_days"] - 1)
    kept = {stamp: row for stamp, row in sorted(published.items(), reverse=True)
            if date.fromisoformat(stamp) >= oldest and (episodes_dir / f"{stamp}.mp3").is_file()
            and sha256(episodes_dir / f"{stamp}.mp3") == row["mp3_sha256"]}
    items = [item_xml(config, {**row, "date": date.fromisoformat(stamp),
                               "published": datetime.fromisoformat(row["published"])},
                      (episodes_dir / f"{stamp}.mp3").stat().st_size)
             for stamp, row in kept.items()]
    for stale in episodes_dir.iterdir():
        if EPISODE_NAME.fullmatch(stale.name) and stale.name.removesuffix(".mp3") not in kept:
            stale.unlink()
    atomic_write(feed_dir / "published.json", json.dumps(list(kept.values()), indent=1).encode())
    atomic_write(feed_dir / "feed.xml", feed_xml(config, items, now).encode())
    return sorted(f"{stamp}.mp3" for stamp in kept)


def resolve(feed_dir, raw_path, prefix):
    path = raw_path.split("?", 1)[0]
    if prefix and path.startswith(prefix + "/"):
        path = path[len(prefix):]
    if not ALLOWED.fullmatch(path):
        return None
    target = feed_dir / path.lstrip("/")
    return target if target.is_file() and not target.is_symlink() else None


def byte_range(header, size):
    """Return (start, end) inclusive, None for the whole file, or False if unsatisfiable."""
    if not header:
        return None
    match = RANGE.fullmatch(header.strip())
    if not match:
        return None
    if not match[1] and not match[2]:
        return False
    if match[1]:
        start = int(match[1])
        end = min(int(match[2]), size - 1) if match[2] else size - 1
    else:
        start, end = max(size - int(match[2]), 0), size - 1
    return (start, end) if start <= end and start < size else False


def handler_for(feed_dir, prefix=""):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PodcastFeed"
        sys_version = ""

        def do_HEAD(self):
            self.respond(body=False)

        def do_GET(self):
            self.respond(body=True)

        def respond(self, body):
            target = resolve(feed_dir, self.path, prefix)
            if target is None:
                self.send_error(404)
                return
            size = target.stat().st_size
            span = byte_range(self.headers.get("Range"), size)
            if span is False:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = span or (0, size - 1)
            self.send_response(206 if span else 200)
            self.send_header("Content-Type", TYPES[target.suffix])
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if span:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "no-cache" if target.suffix == ".xml" else "max-age=86400")
            self.end_headers()
            if not body:
                return
            with target.open("rb") as stream:
                stream.seek(start)
                remaining = end - start + 1
                while remaining:
                    block = stream.read(min(remaining, 1 << 16))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["publish", "serve"])
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    try:
        config = load_config(args.config.read_bytes())
    except (OSError, ValueError) as error:
        print(f"config: {error}", file=sys.stderr)
        return 2
    if args.action == "serve":
        server = ThreadingHTTPServer(("127.0.0.1", config["port"]), handler_for(config["feed_dir"], config["path_prefix"]))
        print(f"serving {config['feed_dir']} on http://127.0.0.1:{config['port']}{config['path_prefix']}/feed.xml",
              file=sys.stderr)
        server.serve_forever()
        return 0
    os.umask(0o077)
    try:
        podcast_config = json.loads(config["podcast_config"].read_bytes())
        podcast.episode_scope(podcast_config)
        Path(podcast_config["output_dir"])
    except (OSError, ValueError, KeyError, TypeError, podcast.Held) as error:
        print(f"podcast_config: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    now = datetime.now(config["timezone"])
    episodes = verified_episodes(podcast_config, now.date(), config["keep_days"], config["timezone"],
                                 config["description"])
    print(json.dumps({"published": publish(config, episodes, now)}))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
