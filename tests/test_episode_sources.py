from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from episode_sources import TEXT_LIMIT, load_source


DAY = "2025-12-04"
TITLE = "Morning Information Synopsis: December 4, 2025"
TOPICS = [
    {"topic_id": "T1", "canonical_title": "Transit opens", "evidence": [
        {"source_id": 1, "contribution": "A new line opened."},
    ]},
    {"topic_id": "T2", "canonical_title": "Museum opens", "evidence": [
        {"source_id": 1, "contribution": "Visitors entered a new wing."},
    ]},
]
SYNOPSIS = f"""# {TITLE}

## Daily Dashboard
![Weather](/private/manual/dashboard.png)
| Unstamped stock | +21% |

## What Matters Today

#### Transit opens
The new line opened.

#### Museum opens
Visitors entered a new wing.

## Skipped / Low Signal
Skipped marketing promotion.
"""


def write_json(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


class NewsletterSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.edition = self.root / DAY
        self.runs = self.edition / ".morning-runs"
        self.runs.mkdir(parents=True)
        self.synopsis = self.edition / f"{DAY}-morning-synopsis.md"
        self.topic_map = self.edition / f"{DAY}-morning-topic-map.json"
        self.latest = self.edition / ".morning-status.json"
        self.context = self.root / "context.json"
        self.config = {"newsletter_dir": str(self.root)}
        self.synopsis.write_text(SYNOPSIS, encoding="utf-8")
        self.write_topics(TOPICS)

    def write_topics(self, topics):
        write_json(self.topic_map, {"topics": topics, "skipped": [
            {"source_id": 3, "reason": "Skipped marketing promotion."},
        ]})

    def write_receipt(self, run_id="expected-run", *, latest=False, **overrides):
        artifacts = []
        for path in (self.synopsis, self.topic_map):
            raw = path.read_bytes()
            artifacts.append({"path": str(path), "bytes": len(raw), "sha256": sha256(raw).hexdigest()})
        receipt = {"schema_version": 1, "incident_id": "newsletter-morning", "run_id": run_id,
                   "date": DAY, "status": "generated", "stage": "complete", "artifacts": artifacts,
                   "delivery": {"status": "skipped", "reason": "generate_only"}, **overrides}
        run = self.runs / run_id
        run.mkdir(exist_ok=True)
        write_json(run / "status.json", receipt)
        if latest:
            write_json(self.latest, receipt)
        return receipt

    def load(self):
        return load_source(self.config, DAY, "newsletter")

    def test_prior_matching_complete_run_survives_a_blocked_retry(self):
        self.write_receipt(status="accepted", delivery={"status": "accepted"}, updated_at=100)
        self.write_receipt("blocked-retry", latest=True, status="blocked", stage="delivery_reconciliation",
                           updated_at=200)
        packet = self.load()
        self.assertEqual(packet["date"], DAY)
        self.assertEqual(packet["title"], TITLE)
        self.assertEqual(packet["provenance"]["run_id"], "expected-run")
        self.assertEqual(packet["provenance"]["receipt_status"], "accepted")
        self.assertEqual(packet["provenance"]["synopsis_sha256"], sha256(self.synopsis.read_bytes()).hexdigest())
        self.assertEqual(packet["topics"], TOPICS)
        self.assertEqual(packet["context"], {"weather": {"status": "unavailable"},
                                             "markets": {"status": "unavailable"}})
        self.assertNotIn("Unstamped stock", packet["text"])
        self.assertNotIn("Skipped marketing promotion", json.dumps(packet))
        self.assertNotIn("/private", json.dumps(packet))

    def test_latest_pointer_alone_cannot_establish_a_run(self):
        self.write_receipt(latest=True)
        (self.runs / "expected-run" / "status.json").unlink()
        with self.assertRaisesRegex(ValueError, "no complete morning newsletter run"):
            self.load()

    def test_rejects_run_status_skipped_or_wrong_receipt_date(self):
        for overrides in ({"status": "skipped"}, {"date": "2025-12-03"}, {"stage": "generation"}):
            with self.subTest(overrides=overrides):
                self.write_receipt(latest=True, **overrides)
                with self.assertRaisesRegex(ValueError, "no complete morning newsletter run"):
                    self.load()

    def test_rejects_hash_size_and_path_mismatches(self):
        original = self.write_receipt(latest=True)
        for field, mismatched in (("sha256", "0" * 64), ("bytes", 1), ("path", str(self.root / self.synopsis.name))):
            with self.subTest(field=field):
                receipt = deepcopy(original)
                receipt["artifacts"][0][field] = mismatched
                write_json(self.runs / "expected-run" / "status.json", receipt)
                with self.assertRaisesRegex(ValueError, "no complete morning newsletter run"):
                    self.load()
        self.write_receipt()
        raw = self.topic_map.read_bytes()
        self.topic_map.write_bytes(raw.replace(b"T1", b"T9"))
        with self.assertRaisesRegex(ValueError, "no complete morning newsletter run"):
            self.load()

    def test_rejects_symlinked_source_and_run_receipt(self):
        self.write_receipt(latest=True)
        status = self.runs / "expected-run" / "status.json"
        status.unlink()
        status.symlink_to(self.latest)
        with self.assertRaisesRegex(ValueError, "no complete morning newsletter run"):
            self.load()
        real = self.root / "outside.md"
        self.synopsis.rename(real)
        self.synopsis.symlink_to(real)
        with self.assertRaisesRegex(ValueError, "could not be read safely"):
            self.load()

    def test_rejects_duplicate_topics_and_missing_editorial_headings(self):
        for key, duplicate in (("topic_id", "t1"), ("canonical_title", "Transit-opens!")):
            with self.subTest(key=key):
                topics = deepcopy(TOPICS)
                topics[1][key] = duplicate
                self.write_topics(topics)
                self.write_receipt()
                with self.assertRaisesRegex(ValueError, "duplicate or invalid newsletter topic"):
                    self.load()
        self.write_topics(TOPICS)
        self.synopsis.write_text(SYNOPSIS.replace("#### Museum opens", "#### Market closes"), encoding="utf-8")
        self.write_receipt()
        with self.assertRaisesRegex(ValueError, "headings do not match"):
            self.load()

    def test_accepts_punctuation_differences_between_verified_topic_titles_and_headings(self):
        topics = deepcopy(TOPICS)
        topics[0]["canonical_title"] = "Transit opens — where it goes"
        self.write_topics(topics)
        self.synopsis.write_text(SYNOPSIS.replace("#### Transit opens", "#### Transit opens - where it goes"),
                                 encoding="utf-8")
        self.write_receipt()
        self.assertEqual(self.load()["topics"], topics)

    def test_context_keeps_timestamp_source_and_market_session(self):
        self.write_receipt(latest=True)
        self.config["newsletter_context"] = str(self.context)
        weather = {"kind": "forecast", "summary": "Expect rain in Seattle with a high near 48.",
                   "as_of": "2025-12-04T07:00:00-08:00",
                   "source": "National Weather Service"}
        markets = {"summary": "The S&P 500 closed higher.", "as_of": "2025-12-03T21:00:00Z",
                   "source": "https://example.com/quote", "session": "reported_close"}
        write_json(self.context, {"date": DAY, "weather": weather, "markets": markets})
        packet = self.load()
        self.assertEqual(packet["context"], {"weather": {"status": "available", **weather},
                                             "markets": {"status": "available", **markets,
                                                         "session_date": "2025-12-03"}})
        self.assertEqual(packet["provenance"]["context_sha256"], sha256(self.context.read_bytes()).hexdigest())
        markets.update(session="premarket", as_of="2025-12-04T08:15:00-05:00")
        write_json(self.context, {"date": DAY, "markets": markets})
        packet = self.load()
        self.assertEqual(packet["context"]["markets"]["session"], "premarket")
        self.assertEqual(packet["context"]["weather"], {"status": "unavailable"})

    def test_forecast_issued_the_evening_before_is_used_but_not_the_morning_before(self):
        self.write_receipt(latest=True)
        self.config["newsletter_context"] = str(self.context)
        weather = {"kind": "forecast", "summary": "Expect rain in Seattle with a high near 48.",
                   "as_of": "2025-12-03T23:50:36-08:00", "source": "National Weather Service"}
        write_json(self.context, {"date": DAY, "weather": weather})
        self.assertEqual(self.load()["context"]["weather"], {"status": "available", **weather})
        write_json(self.context, {"date": DAY, "weather": {**weather, "as_of": "2025-12-03T07:30:00-08:00"}})
        with self.assertRaisesRegex(ValueError, "another edition date"):
            self.load()

    def test_market_lead_is_bound_to_context_and_rejects_invalid_source(self):
        self.write_receipt()
        self.config["newsletter_context"] = str(self.context)
        lead = {"summary": "Chip shares fell after a broker downgraded Example Memory.",
                "source": "https://example.com/chip-shares"}
        markets = {"summary": "Stocks fell.", "source": "Fixture market feed", "session": "intraday",
                   "as_of": "2025-12-04T11:22:00-05:00", "lead": lead}
        write_json(self.context, {"date": DAY, "markets": markets})
        packet = self.load()
        self.assertEqual(packet["context"]["markets"]["lead"], lead)
        self.assertEqual(packet["provenance"]["context_sha256"], sha256(self.context.read_bytes()).hexdigest())
        markets["lead"] = {**lead, "source": "/private/no"}
        write_json(self.context, {"date": DAY, "markets": markets})
        with self.assertRaisesRegex(ValueError, "market lead source"):
            self.load()

    def test_market_analysis_selects_a_lead_before_the_context_is_pinned(self):
        self.write_receipt()
        self.config["newsletter_context"] = str(self.context)
        source = "https://example.com/snapshot"
        at = "2025-12-04T11:22:00-05:00"
        markets = {"summary": "Stocks fell.", "source": source, "session": "intraday", "as_of": at,
                   "analysis": {"as_of": at, "benchmark": {"name": "Nasdaq Composite", "move_pct": -1.5},
                                "movers": [
                                    {"name": name, "move_pct": move, "sector": "Chip stocks", "source": source}
                                    for name, move in (("Chip A", -5), ("Chip B", -8), ("Chip C", -2.6))
                                ] + [{"name": "Separate stock", "move_pct": -10.6, "source": source}]}}
        write_json(self.context, {"date": DAY, "markets": markets})
        packet = self.load()
        lead = packet["context"]["markets"]["lead"]
        self.assertIn("Chip stocks", lead["summary"])
        self.assertNotIn("Separate stock", lead["summary"])
        self.assertEqual(packet["provenance"]["context_sha256"], sha256(self.context.read_bytes()).hexdigest())

        markets["analysis"]["as_of"] = "2025-12-04T09:45:00-05:00"
        write_json(self.context, {"date": DAY, "markets": markets})
        with self.assertRaises(ValueError):
            self.load()

    def test_weather_observations_are_unavailable_as_forecasts(self):
        self.write_receipt()
        self.config["newsletter_context"] = str(self.context)
        observation = {"summary": "It is raining at the airport.", "source": "Weather station",
                       "as_of": "2025-12-04T07:00:00-08:00"}
        for weather in (observation, {**observation, "kind": "observation"},
                        {**observation, "kind": "observation", "as_of": "2025-12-03T18:00:00-08:00"}):
            with self.subTest(weather=weather):
                write_json(self.context, {"date": DAY, "weather": weather})
                packet = self.load()
                self.assertEqual(packet["context"]["weather"], {"status": "unavailable"})
                self.assertNotIn("airport", json.dumps(packet))
                self.assertEqual(packet["provenance"]["context_sha256"],
                                 sha256(self.context.read_bytes()).hexdigest())

    def test_market_sessions_use_edition_day_and_eastern_time(self):
        self.write_receipt()
        self.config["newsletter_context"] = str(self.context)
        fields = {"summary": "Broad stocks were lower after a large chipmaker fell.",
                  "source": "Fixture market feed"}
        for session, as_of, valid in (
            ("premarket", "2025-12-04T03:59:59-05:00", False),
            ("premarket", "2025-12-04T09:29:59-05:00", True),
            ("premarket", "2025-12-04T09:30:00-05:00", False),
            ("intraday", "2025-12-04T14:29:59Z", False),
            ("intraday", "2025-12-04T14:30:00Z", True),
            ("intraday", "2025-12-04T08:02:00-08:00", True),
            ("intraday", "2025-12-04T15:59:59-05:00", True),
            ("intraday", "2025-12-04T16:00:00-05:00", False),
            ("intraday", "2025-12-03T11:02:00-05:00", False),
        ):
            with self.subTest(session=session, as_of=as_of):
                markets = {**fields, "session": session, "as_of": as_of}
                write_json(self.context, {"date": DAY, "markets": markets})
                if valid:
                    self.assertEqual(self.load()["context"]["markets"],
                                     {"status": "available", "session_date": DAY, **markets})
                else:
                    with self.assertRaises(ValueError):
                        self.load()

    def test_rejects_context_for_the_wrong_date_or_market_session(self):
        self.write_receipt()
        self.config["newsletter_context"] = str(self.context)
        fields = {"summary": "Fixture summary", "source": "Fixture source"}
        for data in (
            {"date": "2025-12-05"},
            {"date": DAY, "weather": {**fields, "kind": "forecast", "as_of": "2025-12-03T19:59:00Z"}},
            {"date": DAY, "weather": {**fields, "as_of": "2035-12-04T07:00:00-08:00"}},
            {"date": DAY, "weather": {**fields, "as_of": "2025-12-04T09:00:00"}},
            {"date": DAY, "markets": {**fields, "as_of": "2025-12-04T11:00:00-05:00", "session": "reported_close"}},
            {"date": DAY, "markets": {**fields, "as_of": "2025-12-03T08:00:00-05:00", "session": "premarket"}},
            {"date": DAY, "markets": {**fields, "as_of": "2025-11-26T16:00:00-05:00", "session": "reported_close"}},
            {"date": DAY, "weather": {**fields, "as_of": "2025-12-04T07:00:00Z", "source": "/private/source"}},
        ):
            with self.subTest(data=data):
                write_json(self.context, data)
                with self.assertRaises(ValueError):
                    self.load()

    def test_alternative_run_scan_is_bounded(self):
        self.write_receipt()
        self.write_receipt("blocked-retry", latest=True, status="blocked")
        with patch("episode_sources.RUN_SCAN_LIMIT", 1), self.assertRaisesRegex(ValueError, "too many newsletter runs?"):
            self.load()


class DocumentSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def load(self, name, raw, **config):
        path = self.root / name
        path.write_bytes(raw)
        return load_source({"document_path": path, **config}, DAY, "document")

    def test_exact_bytes_and_path_free_metadata(self):
        raw = "\ufeff# Study notes\r\nA new observation.\r\n".encode()
        for suffix in ("md", "txt"):
            with self.subTest(suffix=suffix):
                packet = self.load(f"sensitive filename.{suffix}", raw)
                self.assertEqual(packet["title"], "Document episode")
                self.assertEqual(packet["text"], raw.decode("utf-8-sig"))
                self.assertEqual(packet["topics"], [])
                self.assertEqual(packet["provenance"], {"input_sha256": sha256(raw).hexdigest(),
                                                        "extraction": "utf-8-text-v1"})
                self.assertNotIn("sensitive filename", json.dumps(packet))

    def test_invalid_or_unsafe_documents_are_held(self):
        for suffix, raw in (("docx", b"text"), ("md", b"\xff"), ("txt", b"   "),
                            ("txt", b"x" * (TEXT_LIMIT + 1))):
            with self.subTest(suffix=suffix, size=len(raw)), self.assertRaises(ValueError):
                self.load(f"input.{suffix}", raw)
        outside = self.root / "outside.txt"
        outside.write_bytes(b"sensitive document")
        symlink = self.root / "link.txt"
        symlink.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "could not be read safely"):
            load_source({"document_path": symlink}, DAY, "document")
        with self.assertRaises(FileNotFoundError):
            load_source({"document_path": self.root / "absent.txt"}, DAY, "document")

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "pypdf is required for PDF inputs")
    def test_pdf_text_is_extracted_and_fingerprinted(self):
        from io import BytesIO
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        page = writer.add_blank_page(width=200, height=200)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                                NameObject("/Subtype"): NameObject("/Type1"),
                                                NameObject("/BaseFont"): NameObject("/Helvetica")}),
        })})
        contents = DecodedStreamObject()
        contents.set_data(b"BT /F1 12 Tf 10 10 Td (A new PDF observation.) Tj ET")
        page[NameObject("/Contents")] = contents
        output = BytesIO()
        writer.write(output)
        raw = output.getvalue()
        packet = self.load("private.pdf", raw, document_title="Provided title")
        self.assertEqual(packet["title"], "Provided title")
        self.assertIn("Page 1\nA new PDF observation.", packet["text"])
        self.assertEqual(packet["provenance"]["input_sha256"], sha256(raw).hexdigest())
        self.assertRegex(packet["provenance"]["extraction"], r"^pypdf/.+/page-text-v1$")


if __name__ == "__main__":
    unittest.main()
