"""Load bounded, traceable local inputs for newsletter and document episodes."""

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from market_lead import select_market_lead


TEXT_LIMIT = 150_000
PDF_LIMIT = 20_000_000
PDF_PAGE_LIMIT = 200
RECEIPT_LIMIT = 32_000
RUN_SCAN_LIMIT = 128
DAILY_BRIEFING_FORMAT = "daily-briefing-v1"
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
OBSERVATION_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})"
)
PACIFIC = ZoneInfo("America/Los_Angeles")
# The weather service often last updates the day's forecast the evening before.
FORECAST_PREVIOUS_DAY_FROM = time(12)
EASTERN = ZoneInfo("America/New_York")


@contextmanager
def _directory(path, parent=None):
    handle = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield handle
    finally:
        os.close(handle)


def _read(directory, name, limit, label):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError(f"{label} must be a regular file within the size limit")
        payload = stream.read(limit + 1)
    if not payload or len(payload) > limit:
        raise ValueError(f"{label} is empty or exceeds the size limit")
    return payload


def _configured_path(config, key):
    value = config.get(key)
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError(f"configure {key} for this source")
    return Path(value)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _text(raw, label):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{label} must contain UTF-8 text") from None
    if not text.strip() or "\0" in text:
        raise ValueError(f"{label} must contain nonempty text")
    return text


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _json(raw, label):
    try:
        data = json.loads(_text(raw, label), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ValueError(f"{label} must contain an unambiguous JSON object") from None
    if not isinstance(data, dict):
        raise ValueError(f"{label} must contain a JSON object")
    return data


def _string(value, limit, label):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit or not value.isprintable():
        raise ValueError(f"invalid {label}")
    return value.strip()


def _matching_receipt(receipt, run_id, day, roots, fingerprints):
    version = receipt.get("schema_version")
    if (type(version) is not int or version != 1 or receipt.get("incident_id") != "newsletter-morning"
            or receipt.get("run_id") != run_id or receipt.get("date") != day
            or receipt.get("stage") != "complete" or receipt.get("status") not in ("generated", "accepted")):
        return False
    artifacts = receipt.get("artifacts")
    if not isinstance(artifacts, list) or any(not isinstance(row, dict) for row in artifacts):
        return False
    for name, (size, digest) in fingerprints.items():
        names = {str(root / day / name) for root in roots}
        matches = [row for row in artifacts if isinstance(row.get("path"), str) and row["path"] in names]
        if len(matches) != 1 or type(matches[0].get("bytes")) is not int:
            return False
        if (matches[0]["bytes"], matches[0].get("sha256")) != (size, digest):
            return False
    return True


def _receipt(edition, day, roots, fingerprints):
    try:
        latest = _json(_read(edition, ".morning-status.json", RECEIPT_LIMIT, "latest newsletter status"), "latest newsletter status")
    except (OSError, ValueError):
        latest = {}
    latest_id = latest.get("run_id")

    def matching_run(runs, run_id):
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            return None
        try:
            with _directory(run_id, runs) as run:
                raw = _read(run, "status.json", RECEIPT_LIMIT, "newsletter run status")
            receipt = _json(raw, "newsletter run status")
        except (OSError, ValueError):
            return None
        if _matching_receipt(receipt, run_id, day, roots, fingerprints):
            return receipt, _sha(raw)
        return None

    with _directory(".morning-runs", edition) as runs:
        if isinstance(latest_id, str) and _matching_receipt(latest, latest_id, day, roots, fingerprints):
            match = matching_run(runs, latest_id)
            if match:
                return match
        candidates = []
        with os.scandir(runs) as entries:
            for index, entry in enumerate(entries):
                if index >= RUN_SCAN_LIMIT:
                    raise ValueError("too many newsletter run candidates to verify the edition")
                match = matching_run(runs, entry.name)
                if match:
                    stamp = match[0].get("updated_at")
                    when = stamp if type(stamp) is int or (type(stamp) is float and math.isfinite(stamp)) else 0
                    candidates.append((when, entry.name, match))
    if not candidates:
        raise ValueError("no complete morning newsletter run matches the synopsis and topic map")
    return max(candidates)[2]


def _normalized_title(title):
    return re.sub(r"[^\w]+", " ", title.casefold()).strip()


def _topics(topic_raw, day):
    topic_map = _json(topic_raw, "newsletter topic map")
    if topic_map.get("date", day) != day:
        raise ValueError("newsletter topic map belongs to another date")
    topics = topic_map.get("topics")
    if not isinstance(topics, list) or not 1 <= len(topics) <= 18:
        raise ValueError("invalid newsletter topic count")
    if not isinstance(topic_map.get("skipped", []), list):
        raise ValueError("invalid newsletter skipped entries")
    ids, titles = set(), set()
    result = []
    for topic in topics:
        if not isinstance(topic, dict):
            raise ValueError("invalid newsletter topic")
        topic_id = _string(topic.get("topic_id"), 64, "newsletter topic ID")
        title = _string(topic.get("canonical_title"), 400, "newsletter topic title")
        normalized_title = _normalized_title(title)
        if not RUN_ID.fullmatch(topic_id) or not normalized_title or topic_id.casefold() in ids or normalized_title in titles:
            raise ValueError("duplicate or invalid newsletter topic ID or title")
        ids.add(topic_id.casefold())
        titles.add(normalized_title)
        evidence = topic.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("newsletter topic has no evidence")
        source_ids, contributions = set(), []
        for row in evidence:
            if not isinstance(row, dict):
                raise ValueError("invalid newsletter evidence")
            source_id = row.get("source_id")
            if type(source_id) is not int or source_id <= 0 or source_id in source_ids:
                raise ValueError("duplicate or invalid newsletter evidence source ID")
            source_ids.add(source_id)
            contribution = _string(row.get("contribution"), 4_000, "newsletter evidence contribution")
            contributions.append({"source_id": source_id, "contribution": contribution})
        result.append({"topic_id": topic_id, "canonical_title": title, "evidence": contributions})
    return result


def _editorial_text(raw, day, topics):
    lines = _text(raw, "newsletter synopsis").splitlines()
    title = f"Morning Information Synopsis: {day.strftime('%B')} {day.day}, {day.year}"
    if lines[0].strip() != f"# {title}":
        raise ValueError("newsletter synopsis heading does not match the edition date")
    kept = []
    excluded = False
    for line in lines:
        if line.startswith("## "):
            excluded = line.removeprefix("## ").strip().casefold() in {"daily dashboard", "skipped / low signal"}
        if not excluded:
            kept.append(line)
    headings = sorted(_normalized_title(line.removeprefix("#### ")) for line in kept if line.startswith("#### "))
    if headings != sorted(_normalized_title(topic["canonical_title"]) for topic in topics):
        raise ValueError("newsletter synopsis headings do not match the verified topic map")
    return title, "\n".join(kept).strip()


def _context_source(value, name):
    source = _string(value, 250, f"{name} source")
    parsed_source = urlsplit(source)
    if (parsed_source.scheme or "/" in source or "\\" in source) and (
        parsed_source.scheme != "https" or not parsed_source.hostname or parsed_source.username is not None
    ):
        raise ValueError(f"{name} source must be a provider name or an HTTPS URL")
    return source


def _context_entry(row, name, day, now, *, legacy):
    if row is None:
        return {"status": "unavailable"}
    if not isinstance(row, dict):
        raise ValueError(f"invalid newsletter {name} entry")
    summary = _string(row.get("summary"), 700, f"{name} summary")
    source = _context_source(row.get("source"), name)
    timestamp = _string(row.get("as_of"), 40, f"{name} observation timestamp")
    if not OBSERVATION_TIME.fullmatch(timestamp):
        raise ValueError(f"{name} observation timestamp must include its timezone")
    observed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if observed > now:
        raise ValueError(f"{name} observation timestamp is in the future")
    result = {"status": "available", "summary": summary, "as_of": timestamp, "source": source}
    if name == "weather":
        kind = row.get("kind")
        if not legacy and kind in (None, "observation"):
            return {"status": "unavailable"}
        issued = observed.astimezone(PACIFIC)
        evening_before = (not legacy and kind == "forecast" and issued.date() == day - timedelta(days=1)
                          and issued.time() >= FORECAST_PREVIOUS_DAY_FROM)
        if issued.date() != day and not evening_before:
            raise ValueError("weather observation belongs to another edition date")
        if legacy:
            return result
        if kind != "forecast":
            raise ValueError("weather kind must be forecast or observation")
        return {**result, "kind": kind}
    session = row.get("session")
    eastern = observed.astimezone(EASTERN)
    age = (day - eastern.date()).days
    if session == "premarket":
        valid = age == 0 and time(4) <= eastern.time() < time(9, 30)
    elif session == "intraday" and not legacy:
        valid = age == 0 and time(9, 30) <= eastern.time() < time(16)
    elif session == "reported_close":
        valid = 0 <= age <= 4 and eastern.time() >= time(13)
    else:
        raise ValueError("markets require a reported_close, premarket, or intraday session")
    if not valid or eastern.weekday() >= 5:
        raise ValueError("markets observation does not match the stated session and edition date")
    if not legacy and "lead" in row:
        lead = row["lead"]
        if not isinstance(lead, dict) or lead.keys() != {"summary", "source"}:
            raise ValueError("market lead requires summary and source")
        result["lead"] = {"summary": _string(lead["summary"], 400, "market lead summary"),
                          "source": _context_source(lead["source"], "market lead")}
    elif not legacy and "analysis" in row:
        lead = select_market_lead(row["analysis"], as_of=timestamp, source=source, validate_source=_context_source)
        if lead is not None:
            result["lead"] = lead
    return {**result, "session": session, "session_date": eastern.date().isoformat()}


def _context(config, day, *, legacy):
    if config.get("newsletter_context") is None:
        return {name: {"status": "unavailable"} for name in ("weather", "markets")}, {}
    path = _configured_path(config, "newsletter_context")
    raw = _read(None, path, 16_000, "newsletter context")
    data = _json(raw, "newsletter context")
    now = datetime.now(timezone.utc)
    if data.get("date") != day.isoformat() or day > now.astimezone(PACIFIC).date():
        raise ValueError("newsletter context does not match the edition date")
    context = {name: _context_entry(data.get(name), name, day, now, legacy=legacy)
               for name in ("weather", "markets")}
    return context, {"context_sha256": _sha(raw)}


def _newsletter(config, day, *, legacy):
    root = _configured_path(config, "newsletter_dir")
    edition_date = day.isoformat()
    synopsis = f"{edition_date}-morning-synopsis.md"
    topic_map = f"{edition_date}-morning-topic-map.json"
    with _directory(root) as data_root, _directory(edition_date, data_root) as edition:
        synopsis_raw = _read(edition, synopsis, TEXT_LIMIT, "newsletter synopsis")
        topic_raw = _read(edition, topic_map, TEXT_LIMIT, "newsletter topic map")
        synopsis_hash, topic_hash = _sha(synopsis_raw), _sha(topic_raw)
        fingerprints = {synopsis: (len(synopsis_raw), synopsis_hash), topic_map: (len(topic_raw), topic_hash)}
        receipt, receipt_hash = _receipt(edition, edition_date, {root.absolute(), root.resolve()}, fingerprints)
    topics = _topics(topic_raw, edition_date)
    title, text = _editorial_text(synopsis_raw, day, topics)
    context, context_proof = _context(config, day, legacy=legacy)
    opening = {} if legacy else {"opening_format": DAILY_BRIEFING_FORMAT}
    return {**opening, "title": title, "text": text, "topics": topics, "context": context,
            "provenance": {"run_id": receipt["run_id"], "receipt_status": receipt["status"],
                           "receipt_sha256": receipt_hash, "synopsis_sha256": synopsis_hash,
                           "topic_map_sha256": topic_hash, **context_proof}}


def _extract_pdf(raw):
    try:
        from pypdf import PdfReader, __version__
    except ImportError:
        raise ValueError("install pypdf in the podcast Python to read a PDF document") from None
    try:
        reader = PdfReader(BytesIO(raw))
        if reader.is_encrypted or not 1 <= len(reader.pages) <= PDF_PAGE_LIMIT:
            raise ValueError("PDF must be unencrypted and within the page limit")
        blocks, used = [], 0
        for number, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or "").replace("\0", "").strip()
            if not text:
                continue
            block = f"Page {number}\n{text}"
            used += len(block.encode("utf-8")) + 2
            if used > TEXT_LIMIT:
                raise ValueError("PDF text exceeds the extraction limit")
            blocks.append(block)
    except (OSError, ValueError, RecursionError, TypeError) as error:
        raise ValueError(f"cannot extract document PDF ({type(error).__name__})") from None
    except Exception:
        # PDF parsers use multiple format-specific exception classes.
        raise ValueError("cannot extract document PDF") from None
    if not blocks:
        raise ValueError("PDF document contains no extractable text")
    return "\n\n".join(blocks), f"pypdf/{__version__}/page-text-v1"


def _document(config):
    path = _configured_path(config, "document_path")
    extension = path.suffix.lower()
    if extension not in (".txt", ".md", ".pdf"):
        raise ValueError("document input must be a .txt, .md, or .pdf file")
    raw = _read(None, path, PDF_LIMIT if extension == ".pdf" else TEXT_LIMIT, "document input")
    if extension == ".pdf":
        text, extraction = _extract_pdf(raw)
    else:
        text, extraction = _text(raw, "document input"), "utf-8-text-v1"
    title = _string(config.get("document_title", "Document episode"), 200, "document title")
    return {"title": title, "text": text, "topics": [],
            "provenance": {"input_sha256": _sha(raw), "extraction": extraction}}


def load_source(config: dict, day: str, profile: str, *, legacy_newsletter: bool = False) -> dict:
    """Return a verified source packet without dispatching writers or publishing."""
    if not isinstance(day, str):
        raise ValueError("source date must be YYYY-MM-DD")
    parsed = date.fromisoformat(day)
    if parsed.isoformat() != day:
        raise ValueError("source date must be YYYY-MM-DD")
    try:
        if profile == "newsletter":
            source = _newsletter(config, parsed, legacy=legacy_newsletter)
        elif profile == "document":
            source = _document(config)
        else:
            raise ValueError("unknown episode source profile")
    except FileNotFoundError:
        raise FileNotFoundError(f"{profile} source inputs are missing") from None
    except OSError:
        raise ValueError(f"{profile} source inputs could not be read safely") from None
    return {"profile": profile, "date": day, **source}
