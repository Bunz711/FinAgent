"""Session-protected search of operator-imported public reports."""
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from src.storage.postgres import get_engine
from src.storage.retrieval import search

router = APIRouter(prefix="/api/v1/filings")


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid")
    codes: list[str] = Field(min_length=1, max_length=4)
    report_year: int = Field(ge=1000, le=9999)
    query: str = Field(min_length=1, max_length=240)
    as_of: date | None = None
    limit: int = Field(default=5, ge=1, le=10)


@router.post("/search")
def lookup(request: Request, body: Search):
    if request.state.owner is None:
        raise HTTPException(404, "账号模式未启用")
    try:
        results = search(get_engine(), **body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"scope": "as_of" if body.as_of else "archive", "as_of": body.as_of, "results": results}
