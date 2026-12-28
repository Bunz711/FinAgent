"""Operator-only ingestion of public financial reports. No remote URL fetching."""
import argparse
import hashlib
import io
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pdfplumber
from sqlalchemy import text

from src.storage.postgres import get_engine


def extract(data):
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            yield (page.extract_text() or "").replace("\x00", "")
            page.close()


def ingest(engine, data: bytes, *, code, report_year, kind, revision, source_url, disclosed_on=None):
    """An explicit revision orders corrections independently of ingestion order."""
    url = urlsplit(source_url)
    if url.scheme != "https" or not url.hostname or url.fragment or url.username:
        raise ValueError("Expected public HTTPS URL without a page fragment")
    args = dict(code=code, report_year=report_year, kind=kind, revision=revision,
                source_url=source_url, disclosed_on=disclosed_on, sha256=hashlib.sha256(data).hexdigest())
    pages = list(extract(data))
    if not any(body.strip() for body in pages):
        raise ValueError("No extractable text. OCR required.")
    with engine.begin() as db:
        saved = db.scalar(text("""
            INSERT INTO filings(id,code,report_year,kind,revision,source_url,disclosed_on,sha256,page_count)
            VALUES (:id,:code,:report_year,:kind,:revision,:source_url,:disclosed_on,:sha256,:count)
            ON CONFLICT DO NOTHING RETURNING id
        """), dict(args, id=uuid4(), count=len(pages)))
        if not saved:
            existing = db.scalar(text("""
                SELECT id FROM filings WHERE code=:code AND report_year=:report_year AND kind=:kind
                AND revision=:revision AND sha256=:sha256 AND source_url=:source_url
                AND disclosed_on IS NOT DISTINCT FROM CAST(:disclosed_on AS date)
            """), args)
            if not existing:
                raise ValueError("Conflicting filing revision, content or metadata")
            return existing
        db.execute(text("""
            INSERT INTO filing_pages(filing_id,page,body) VALUES (:id,:page,:body)
        """), [dict(id=saved, page=i, body=body) for i, body in enumerate(pages, 1)])
        return saved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--code", required=True)
    parser.add_argument("--report-year", type=int, required=True)
    parser.add_argument("--kind", choices=["annual", "summary"], required=True)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--disclosed-on", type=date.fromisoformat)
    args = vars(parser.parse_args())
    print(ingest(get_engine(), args.pop("pdf").read_bytes(), **args))


if __name__ == "__main__":
    main()
