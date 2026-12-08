import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import emoji
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, inspect, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth import require_admin_session
from model import (
    Duel, HintCrash, HintEmojik, HintHit, HintPixel, ResultControl, Trying,
    UpdateTime, User, Word, WordFact, WordStat, get_session,
)

router = APIRouter()


class MoveWordRequest(BaseModel):
    word_id: int
    new_order: int
    include_words: bool = False


class UpcomingWordHints(BaseModel):
    pixel: bool
    pixel_original: bool
    hit: bool
    crash: bool
    emojik: bool


class UpcomingWordFact(BaseModel):
    text: bool
    photo: bool


class UpcomingWord(BaseModel):
    id: int
    word: str
    current: bool
    launch_date: date | None
    context: list[str]
    hints: UpcomingWordHints
    fact: UpcomingWordFact


class UpcomingWordsResponse(BaseModel):
    words: list[UpcomingWord]


def _read_array(value: str | None) -> list:
    try:
        items = json.loads(value or "[]")
    except json.JSONDecodeError:
        return []
    return items if isinstance(items, list) else []


def _nonempty_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _forecast_launch_dates(
    now: datetime, current_date: date | None, hour: int | None, count: int
) -> list[date | None]:
    if current_date is None or hour is None or not 0 <= hour < 24:
        return [None] * count

    day = timedelta(days=1)
    next_launch = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if next_launch <= now:
        next_launch += day

    earliest_date = current_date + day
    # After Sunday's rotation the stored hour is already shifted. If it
    # wrapped past midnight, the bot's extra day moves the next launch to Tuesday.
    if current_date.weekday() == 6 and hour < 3:
        earliest_date += day

    launch_date = max(next_launch.date(), earliest_date)
    dates = []
    for _ in range(count):
        dates.append(launch_date)
        if launch_date.weekday() == 6:
            hour = (hour + 3) % 24
            if hour < 3:
                launch_date += day
        launch_date += day

    return dates


async def _word_ids_with_hit(session: AsyncSession, word_ids: list[int]) -> set[int]:
    connection = await session.connection()
    has_hit_table = await connection.run_sync(
        lambda conn: inspect(conn).has_table(HintHit.__tablename__)
    )
    if not has_hit_table:
        return set()

    rows = await session.execute(
        select(HintHit.word_id, HintHit.link).where(HintHit.word_id.in_(word_ids))
    )
    return {word_id for word_id, audio in rows if _nonempty_text(audio)}


def _upcoming_word(word: Word, launch_date: date | None, has_hit: bool) -> UpcomingWord:
    context = _read_array(word.context)
    emojik_present = any(
        _nonempty_text(context_word) and _nonempty_text(hint_value)
        for hint in word.emojik
        for context_word, hint_value in zip(context[1:11], _read_array(hint.list_emoji))
    )
    fact_texts = (
        _nonempty_text(fact.fact) for fact in word.facts if fact.type == "text"
    )

    return UpcomingWord(
        id=word.id,
        word=word.word,
        current=bool(word.current),
        launch_date=launch_date,
        context=[item for item in context[:30] if isinstance(item, str)],
        hints=UpcomingWordHints(
            pixel=any(_nonempty_text(hint.pixel) for hint in word.pixel),
            pixel_original=any(_nonempty_text(hint.picture) for hint in word.pixel),
            hit=has_hit,
            crash=any(_nonempty_text(hint.text) for hint in word.crash),
            emojik=emojik_present,
        ),
        fact=UpcomingWordFact(
            text=any(value and not emoji.is_emoji(value) for value in fact_texts),
            photo=any(fact.type == "photo" and _nonempty_text(fact.fact) for fact in word.facts),
        ),
    )


def _build_fact_icons(word: Word) -> str:
    types = {fact.type for fact in word.facts}
    text_fact = next((fact.fact for fact in word.facts if fact.type == 'text'), '')

    fact_icon = '🤖' if text_fact == '🤖' else ('📜' if text_fact else '')
    photo_icon = '🖼' if 'photo' in types else ''
    pixel_icon = '🖌' if word.pixel else ''

    return ''.join([fact_icon, photo_icon, pixel_icon])


@router.get("/")
async def get_words():
    async with get_session() as session:
        result = await session.execute(select(Word.id, Word.word))
        words = result.all()

        result_u = await session.execute(select(User))
        users = result_u.scalars().all()
    return {"words": [{"id": word_id, "word": word} for word_id, word in words],
            "users": [{"id": user.id, "username": user.username, "tg_id": user.tg_id} for user in users]}


@router.get("/upcoming", dependencies=[Depends(require_admin_session)])
async def get_upcoming_words(response: Response) -> UpcomingWordsResponse:
    response.headers["Cache-Control"] = "no-store"

    async with get_session() as session:
        words = (await session.scalars(
            select(Word)
            .options(
                selectinload(Word.facts),
                selectinload(Word.pixel),
                selectinload(Word.crash),
                selectinload(Word.emojik),
            )
            .where(Word.played.is_(False), or_(Word.current.is_(True), Word.order > 0))
            .order_by(Word.current.is_(True).desc(), Word.order, Word.id)
            .limit(30)
        )).all()
        if not words:
            return UpcomingWordsResponse(words=[])

        hit_ids = await _word_ids_with_hit(session, [word.id for word in words])
        current_word = words[0] if words[0].current else None
        upcoming_words = words[1:] if current_word else words
        current_date = current_word.date_play if current_word else None
        update_time = await session.get(UpdateTime, 1) if current_date else None
        timezone = os.getenv("VCONTEXTE_BOT_TIMEZONE")
        now = datetime.now(ZoneInfo(timezone) if timezone else None)
        dates = _forecast_launch_dates(
            now, current_date, update_time.hour if update_time else None, len(upcoming_words)
        )

        payload = []
        if current_word:
            payload.append(_upcoming_word(current_word, current_date, current_word.id in hit_ids))
        payload.extend(
            _upcoming_word(word, launch_date, word.id in hit_ids)
            for word, launch_date in zip(upcoming_words, dates)
        )

    return UpcomingWordsResponse(words=payload)


@router.post("/move")
async def move_word(request: MoveWordRequest):
    async with get_session() as session:
        word = await session.get(Word, request.word_id)
        if not word:
            raise HTTPException(status_code=404, detail="Word not found")

        if not word.order or word.order == 0:
            return {"status": "skipped", "reason": "order_zero"}

        max_order_result = await session.execute(select(func.max(Word.order)).where(Word.order != 0))
        max_order = max_order_result.scalar() or 0

        if max_order == 0:
            return {"status": "skipped", "reason": "no_words"}

        new_order = max(1, min(request.new_order, max_order))
        current_order = word.order

        if new_order != current_order:
            if new_order < current_order:
                result = await session.execute(
                    select(Word)
                    .where(
                        Word.order >= new_order,
                        Word.order < current_order,
                        Word.order != 0,
                        Word.id != word.id
                    )
                    .order_by(Word.order)
                )
                for other_word in result.scalars().all():
                    other_word.order += 1
            else:
                result = await session.execute(
                    select(Word)
                    .where(
                        Word.order <= new_order,
                        Word.order > current_order,
                        Word.order != 0,
                        Word.id != word.id
                    )
                    .order_by(Word.order)
                )
                for other_word in result.scalars().all():
                    other_word.order -= 1

            word.order = new_order

        await session.flush()

        response = {"status": "success", "word": {"id": word.id, "order": word.order}}

        if request.include_words:
            result_words = await session.execute(
                select(Word)
                .options(selectinload(Word.facts), selectinload(Word.pixel))
                .where(Word.order != 0)
                .order_by(Word.order)
            )
            words = result_words.scalars().unique().all()
            response["words"] = [
                {
                    "id": item.id,
                    "word": item.word,
                    "order": item.order,
                    "fact": _build_fact_icons(item)
                }
                for item in words
            ]

        return response


@router.get("/{word_id}/delete-check")
async def check_delete_word(word_id: int):
    async with get_session() as session:
        word = await session.get(Word, word_id)
        if not word:
            raise HTTPException(status_code=404, detail="Word not found")

        if word.current:
            return JSONResponse(status_code=400, content={
                "can_delete": False,
                "message": "Нельзя удалить текущее слово",
            })

        if word.played or word.date_play:
            return JSONResponse(status_code=400, content={
                "can_delete": False,
                "message": "Слово уже сыграно и не может быть удалено",
            })

        tryings_count = await session.scalar(
            select(func.count()).select_from(Trying).where(Trying.word_id == word_id)
        )
        if tryings_count and tryings_count > 0:
            return JSONResponse(status_code=400, content={
                "can_delete": False,
                "message": "Слово уже использовалось в попытках и не может быть удалено",
            })

        return {"can_delete": True, "confirmation": f"Точно удалить слово '{word.word}' вместе с контекстом?"}


@router.delete("/{word_id}/delete")
async def delete_word(word_id: int):
    async with get_session() as session:
        word = await session.get(Word, word_id)
        if not word:
            raise HTTPException(status_code=404, detail="Word not found")

        if word.current:
            raise HTTPException(status_code=400, detail="Нельзя удалить текущее слово")

        if word.played or word.date_play:
            raise HTTPException(status_code=400, detail="Слово уже сыграно и не может быть удалено")

        tryings_count = await session.scalar(
            select(func.count()).select_from(Trying).where(Trying.word_id == word_id)
        )
        if tryings_count and tryings_count > 0:
            raise HTTPException(status_code=400, detail="Слово уже использовалось в попытках и не может быть удалено")

        deleted_order = word.order or 0

        await session.execute(delete(WordFact).where(WordFact.word_id == word_id))
        await session.execute(delete(WordStat).where(WordStat.word_id == word_id))
        await session.execute(delete(HintPixel).where(HintPixel.word_id == word_id))
        await session.execute(delete(HintCrash).where(HintCrash.word_id == word_id))
        await session.execute(delete(HintEmojik).where(HintEmojik.word_id == word_id))
        await session.execute(delete(ResultControl).where(ResultControl.word_id == word_id))
        await session.execute(delete(Duel).where(Duel.word_id == word_id))

        await session.delete(word)

        if deleted_order > 0:
            await session.execute(
                update(Word)
                .where(Word.order > deleted_order)
                .values(order=Word.order - 1)
            )

            ordered_words = await session.execute(
                select(Word).where(Word.order > 0).order_by(Word.order)
            )
            for index, ordered_word in enumerate(ordered_words.scalars().all(), start=1):
                if ordered_word.order != index:
                    ordered_word.order = index

    return {"message": f"Слово '{word.word}' удалено"}
