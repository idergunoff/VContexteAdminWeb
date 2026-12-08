import json
from datetime import date

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from model import Word, get_session

AGENT_API_PREFIX = "/api/v1/agent"
router = APIRouter(prefix=AGENT_API_PREFIX, tags=["Agent"])


class WordSummary(BaseModel):
    id: int
    word: str | None
    date_play: date | None


class WordList(BaseModel):
    words: list[WordSummary]
    next_after_id: int | None


class WordFactData(BaseModel):
    id: int
    type: str | None
    text: str | None


class PixelHint(BaseModel):
    id: int
    has_pixel: bool
    has_picture: bool


class WordHints(BaseModel):
    pixel: list[PixelHint]
    crash: list[str]
    emojik: list[list[str]] = Field(description="Each list follows context positions 1 through 10 (zero-based).")


class WordDetails(WordSummary):
    context: list[str]
    order: int | None
    current: bool | None
    played: bool | None
    hard: bool | None
    facts: list[WordFactData]
    has_photo: bool
    hints: WordHints


@router.get("/words", response_model=WordList)
async def list_agent_words(
    word: str | None = Query(None, description="Exact spelling as stored in the database."),
    after_id: int | None = Query(None, ge=0),
    limit: int = Query(50, ge=1, le=100),
):
    query = select(Word.id, Word.word, Word.date_play).order_by(Word.id).limit(limit + 1)
    if word is not None:
        query = query.where(Word.word == word)
    if after_id is not None:
        query = query.where(Word.id > after_id)

    async with get_session() as session:
        rows = (await session.execute(query)).mappings().all()
        page = rows[:limit]
        return {"words": page, "next_after_id": page[-1]["id"] if len(rows) > limit else None}


@router.get("/words/{word_id}", response_model=WordDetails)
async def get_agent_word(word_id: int):
    async with get_session() as session:
        word = await session.get(
            Word, word_id, options=[
                selectinload(Word.facts), selectinload(Word.pixel),
                selectinload(Word.crash), selectinload(Word.emojik),
            ],
        )
        if word is None:
            raise HTTPException(404, "Word not found")

        return {
            "id": word.id,
            "word": word.word,
            "date_play": word.date_play,
            "context": json.loads(word.context or "[]") or [],
            "order": word.order,
            "current": word.current,
            "played": word.played,
            "hard": word.hard,
            "facts": [
                {"id": fact.id, "type": fact.type, "text": fact.fact}
                for fact in sorted(word.facts, key=lambda fact: fact.id) if fact.type != "photo"
            ],
            "has_photo": any(fact.type == "photo" and fact.fact for fact in word.facts),
            "hints": {
                "pixel": [
                    {
                        "id": hint.id,
                        "has_pixel": bool(hint.pixel),
                        "has_picture": bool(hint.picture),
                    }
                    for hint in sorted(word.pixel, key=lambda hint: hint.id)
                ],
                "crash": [hint.text for hint in sorted(word.crash, key=lambda hint: hint.id) if hint.text],
                "emojik": [
                    json.loads(hint.list_emoji) or []
                    for hint in sorted(word.emojik, key=lambda hint: hint.id) if hint.list_emoji
                ],
            },
        }
