#!/usr/bin/env python3
"""Export a packet from a verified local Genie/OpenClaw research digest."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import sys


def packet(root: Path, day: str) -> dict:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ValueError("expected a dated digest")
    research = root / "workspace/data/research/arxiv-papers" / day
    record = root / "data/arxiv-digest-status" / f"{day}.json"
    manifest_path = research / "tiered-enriched-manifest.json"
    proof_before, manifest_before = record.read_bytes(), manifest_path.read_bytes()
    proof = json.loads(proof_before)
    manifest = json.loads(manifest_before)
    if (proof.get("date") != day or manifest.get("date") != day
            or proof.get("status") != "success" or proof.get("stage") != "verified-release"):
        raise ValueError("no completed research release for this date")
    validator = root / "workspace/skills/arxiv-scanner/scripts/scheduled_digest.py"
    result = subprocess.run([sys.executable, "-I", "-B", validator, "--date", day,
                             "--validate-only", "--publish-only"],
                            capture_output=True, check=True, timeout=90)
    verified = json.loads(result.stdout)
    if (verified != proof["verification"] or verified.get("verified") is not True
            or verified.get("date") != day or record.read_bytes() != proof_before
            or manifest_path.read_bytes() != manifest_before):
        raise ValueError("research proof does not match the canonical release")
    first, = [p for p in manifest["papers"] if type(p.get("rank")) is int and p["rank"] == 1]
    paper_id = first["arxiv_id"]
    if first.get("status") != "validated" or not re.fullmatch(r"[0-9]{4}\.[0-9]{4,5}", paper_id):
        raise ValueError("rank-one paper is not a validated public arXiv paper")
    selected, = [p for p in json.loads((research / "top10-manifest.json").read_bytes()) if p.get("arxiv_id") == paper_id]
    filename = selected["pdf_filename"]
    if (selected["link"] != f"https://arxiv.org/abs/{paper_id}" or Path(filename).name != filename
            or not filename.startswith(f"{paper_id}-") or not filename.endswith(".pdf")):
        raise ValueError("rank-one citation and staged PDF name are inconsistent")
    pdf = research / filename
    if pdf.is_symlink() or research.is_symlink():
        raise ValueError("the paper file and edition must be locally staged")
    with pdf.open("rb") as stream:
        raw = stream.read(30_000_001)
    if len(raw) > 30_000_000 or hashlib.sha256(raw).hexdigest() != first["pdf_sha256"]:
        raise ValueError("rank-one PDF differs from its released fingerprint")

    from pypdf import PdfReader
    pages = PdfReader(BytesIO(raw)).pages
    extracted = []
    used = 0
    for index, page in enumerate(pages, 1):
        text = (page.extract_text() or "").replace("\0", "")
        text = text.encode("utf-8", "replace").decode()
        if not text.strip():
            continue
        block = f"\nPage {index}\n{text}"
        used += len(json.dumps(block).encode())
        if used > 150_000:
            extracted.append("\n[Remaining pages omitted from the bounded extract.]")
            break
        extracted.append(block)
    return {"date": day, "id": paper_id, "title": first["title"], "url": selected["link"],
            "text": "".join(extracted)}


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    if len(sys.argv) != 3:
        raise SystemExit("usage: digest_source.py OPENCLAW_ROOT YYYY-MM-DD")
    try:
        print(json.dumps(packet(Path(sys.argv[1]).resolve(), sys.argv[2])))
    except (ValueError, OSError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as error:
        raise SystemExit(f"research source unavailable: {type(error).__name__}") from None
