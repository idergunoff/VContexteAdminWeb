import datetime
import calendar
import json

from fastapi import FastAPI, Request, Form, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles

from agent_api import AGENT_API_PREFIX, router as agent_router
from auth import authenticate_user, create_access_token

from pydantic import BaseModel
from typing import List
import pickle

from sqlalchemy.exc import MultipleResultsFound

from control.func_control_ai import get_update_list_trying_train, add_trying_to_model, rm_trying_from_model, \
    auto_add_trying, train_model, save_new_model
from word import router as word_router

from model import *
from duel import router as duel_router
from func import (get_versions_main, get_versions_tt, get_trying_by_word, get_first_word_by_user,
                  check_word_facts, get_dict_fact)
from graph import graph_vers_plotly, draw_graph_user, draw_graph_word, draw_distr_trying, draw_distr_ai_trying, draw_graph_ai_trying
from control.control_ai import check_control_al

app = FastAPI()

app.include_router(word_router, prefix="/word", tags=["Word"])
app.include_router(duel_router, prefix="/duel", tags=["Duel"])
app.include_router(agent_router)

# Подключение статики и шаблонизатора
templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")



# Эта функция будет выполнена при запуске приложения
@app.on_event("startup")
async def load_model():
    with open('control/control_model.pkl', 'rb') as f:
        app.state.control_model = pickle.load(f)  # Загружаем модель и сохраняем в app.state


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if request.method == "GET" and path in ("/word/upcoming", "/word/upcoming/"):
        return await call_next(request)
    if path.startswith("/") and not path.startswith(("/login", f"{AGENT_API_PREFIX}/")):
        token = request.cookies.get("access_token")
        if not token:
            return RedirectResponse("/login")
    response = await call_next(request)
    return response


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return templates.TemplateResponse("login.html", {"request": request})


@app.post("/login")
async def login_action(
        request: Request,
        username: str = Form(),
        password: str = Form()
):
    user = authenticate_user(username, password)
    if not user:
        return templates.TemplateResponse("login.html", {"error": "Неверное имя пользователя или пароль", "request": request})
    access_token = create_access_token(data={"sub": user["username"]})
    response = RedirectResponse(url="/admin", status_code=303)
    response.set_cookie(key="access_token", value=f"Bearer {access_token}", httponly=True, max_age=3600)
    return response



@app.post("/token")
async def get_token(form_data: OAuth2PasswordRequestForm = Depends()):
    user = authenticate_user(form_data.username, form_data.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    access_token = create_access_token({"sub": user["username"]})
    return {"access_token": access_token, "token_type": "bearer"}


@app.get("/logout")
async def logout_page():
    response = RedirectResponse(url="/login")
    response.delete_cookie(key="access_token")
    return response


@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    token = request.cookies.get("access_token")
    print(f"Токен: {token}")  # Печать токена в терминал
    if not token:
        return RedirectResponse(url="/login")

    dict_result = {}
    async with get_session() as session:
        result_w = await session.execute(select(Word.id, Word.word, Word.date_play).order_by(Word.date_play))
        words = result_w.all()

        result_cw = await session.execute(select(Word).filter_by(current=True))
        curr_word = result_cw.scalar_one_or_none()

    month_map = {}
    for w in words:
        try:
            date_play = w[2]
            if not date_play:
                continue
            month_key = datetime.date(date_play.year, date_play.month, 1)
            month_map[month_key] = date_play.strftime("%m %Y")
        except AttributeError:
            continue

    word_month = ["---", "new"]
    word_month.extend(
        month_map[key] for key in sorted(month_map.keys(), reverse=True)
    )

    if curr_word:
        dict_all = await get_trying_by_word(curr_word.id, 'uid')

        dict_all["word_month"] = word_month


        return templates.TemplateResponse("dashboard.html", {"request": request, "dict_all": dict_all})


@app.get("/ai_trying", response_class=HTMLResponse)
async def ai_trying_page(request: Request):
    async with get_session() as session:
        result = await session.execute(
            select(
                Word.id,
                Word.word,
                Word.played,
                func.count(AITrying.id).label("ai_count"),
            )
            .join(AITrying, AITrying.word_id == Word.id)
            .group_by(Word.id, Word.word, Word.played)
        )
        words = result.all()

    word_list = [
        {"id": word_id, "word": word, "played": played, "ai_count": ai_count}
        for word_id, word, played, ai_count in words
    ]
    word_list = sorted(word_list, key=lambda item: (item["word"] or "").lower())

    return templates.TemplateResponse(
        "dashboard_ai_trying.html",
        {"request": request, "dict_all": {"word_list": word_list}}
    )


@app.get("/ai_trying/word/{word_id}")
async def get_ai_trying_word(word_id: str):
    word_id = int(word_id)
    async with get_session() as session:
        result_w = await session.execute(select(Word).filter_by(id=word_id))
        word = result_w.scalars().first()

        if not word:
            raise HTTPException(status_code=404, detail="Word not found")

        result_ai = await session.execute(
            select(AITrying)
            .filter_by(word_id=word_id)
            .order_by(AITrying.id)
        )
        ai_entries = result_ai.scalars().all()

    entries = []
    for entry in ai_entries:
        try:
            idx_list = json.loads(entry.idx) if entry.idx else []
        except json.JSONDecodeError:
            idx_list = []
        entries.append({"id": entry.id, "idx": idx_list})

    try:
        context = json.loads(word.context) if word.context else []
    except json.JSONDecodeError:
        context = []

    return JSONResponse(content={
        "word": {
            "id": word.id,
            "word": word.word,
            "context": context
        },
        "entries": entries
    })


@app.delete("/ai_trying/{ai_trying_id}")
async def delete_ai_trying(ai_trying_id: int):
    async with get_session() as session:
        result = await session.execute(select(AITrying).filter_by(id=ai_trying_id))
        ai_trying = result.scalars().first()

        if not ai_trying:
            raise HTTPException(status_code=404, detail="AITrying not found")

        await session.delete(ai_trying)

    return {"message": f"Запись AITrying {ai_trying_id} удалена"}


@app.delete("/ai_trying/{ai_trying_id}/idx/{position}")
async def delete_ai_trying_idx(ai_trying_id: int, position: int):
    if position <= 0:
        raise HTTPException(status_code=400, detail="Позиция должна быть больше 0")

    async with get_session() as session:
        result = await session.execute(select(AITrying).filter_by(id=ai_trying_id))
        ai_trying = result.scalars().first()

        if not ai_trying:
            raise HTTPException(status_code=404, detail="AITrying not found")

        try:
            idx_list = json.loads(ai_trying.idx) if ai_trying.idx else []
        except json.JSONDecodeError:
            idx_list = []

        if not isinstance(idx_list, list):
            idx_list = []

        if position > len(idx_list):
            raise HTTPException(status_code=400, detail=f"Позиция выходит за пределы списка: {len(idx_list)}")

        removed_idx = idx_list.pop(position - 1)
        ai_trying.idx = json.dumps(idx_list, ensure_ascii=False)

    return {
        "message": f"Индекс {removed_idx} удален из позиции {position}",
        "idx": idx_list
    }


@app.get("/versions/{trying_id}")
async def get_user_versions(trying_id: str, version_sort: str, version_type: str):
    # async with get_session() as session:
    #
    #     result = await session.execute(select(Version).filter_by(trying_id=int(trying_id)).order_by(Version.date_version))
    #     versions = result.scalars().all()
    #
    #     result_u = await session.execute(select(User).join(Trying).filter(Trying.id == int(trying_id)))
    #     user = result_u.scalar_one()
    #
    #     result_h = await session.execute(select(Version).join(Hint).filter(Version.trying_id == int(trying_id)))
    #     hints = result_h.scalars().all()
    #
    #     result_ha = await session.execute(select(Version).join(HintMainVers).filter(
    #         Version.trying_id == int(trying_id), HintMainVers.hint_type == "allusion"))
    #     hints_allusion = result_ha.scalars().all()
    #
    #     result_hc = await session.execute(select(Version).join(HintMainVers).filter(
    #         Version.trying_id == int(trying_id), HintMainVers.hint_type == "center"))
    #     hints_center = result_hc.scalars().all()
    #
    #     result_hw = await session.execute(select(HintMainWord).filter(HintMainWord.trying_id == int(trying_id)))
    #     hints_word = result_hw.scalars().all()
    #
    #     list_vers_hint = [hint.id for hint in hints]
    #     list_hint_allusion = [hint.id for hint in hints_allusion]
    #     list_hint_center = [hint.id for hint in hints_center]
    #
    # versions_data = [{
    #     "text": f'{n+1}. {version.text} {version.date_version.strftime("%H:%M:%S")} ✏️️{version.index}'
    #             f'{" 🧿" if version.id in list_vers_hint else ""}'
    #             f'{" 💎" if version.id in list_hint_allusion else ""}'
    #             f'{" 🌎" if version.id in list_hint_center else ""}',
    #     "date_version": version.date_version if version_sort == "time" else version.index,
    #     "bg_color": get_bg_color(version.index)
    # } for n, version in enumerate(versions)]
    #
    # versions_data += [{
    #     "text": f'{"🖼️ " if hint.hint_type == "pixel" else ""}'
    #             f'{"🦎 " if hint.hint_type == "tail" else ""}'
    #             f'{"📏 " if hint.hint_type == "metr" else ""}'
    #             f'{hint.hint_type.upper()} {hint.date_hint.strftime("%H:%M:%S")}',
    #     "date_version": hint.date_hint if version_sort == "time" else -1,
    #     "bg_color": '#ffffff'
    # } for hint in hints_word]
    #
    # versions_data = sorted(versions_data, key=lambda x: x['date_version'])
    # result = [{k: v for k, v in item.items() if k != 'date_version'} for item in versions_data]
    content = await get_versions_main(trying_id, version_sort) if version_type == "main" else await get_versions_tt(trying_id, version_sort)
    return JSONResponse(content=content)


@app.get("/month_word/{month}")
async def get_month_word(month: str):
    async with get_session() as session:
        if month == "---":
            pass
        elif month == "new":
            result = await session.execute(select(Word.id, Word.word, Word.order).filter(Word.order != 0).order_by(Word.order))
            words = result.all()

            return JSONResponse(content={"words":
                                             [{"id": word[0],
                                               "word": word[1],
                                               "order": word[2],
                                               "fact": await check_word_facts(word[0])
                                               } for word in words]})
        else:
            date_month = datetime.datetime.strptime(month, "%m %Y")
            _, last_day = calendar.monthrange(date_month.year, date_month.month)
            result = await session.execute(select(Word.id, Word.word, Word.date_play).filter(
                Word.date_play >= datetime.datetime(year=date_month.year, month=date_month.month, day=1),
                Word.date_play <= datetime.datetime(year=date_month.year, month=date_month.month, day=last_day)
            ).order_by(Word.date_play))
            words = result.all()

            return JSONResponse(content={"words":
                                             [{"id": word[0],
                                               "word": word[1],
                                               "order": word[2].strftime("%d.%m.%Y"),
                                               "fact": await check_word_facts(word[0])
                                               } for word in words]})


@app.get("/word/{word_id}")
async def get_word(word_id: str):
    word_id = int(word_id)
    async with get_session() as session:
        result_w = await session.execute(select(Word).filter_by(id=word_id))
        word = result_w.scalars().first()

        return JSONResponse(content={"id": word.id, "word": word.word, "context": json.loads(word.context), "order": word.order})


@app.get("/trying/{word_id}")
async def get_trying(word_id: str, trying_sort: str, get_context: int):
    word_id = int(word_id)

    dict_all = await get_trying_by_word(word_id, trying_sort)
    if get_context:
        async with get_session() as session:
            result_w = await session.execute(select(Word).filter_by(id=word_id))
            word = result_w.scalars().first()

        dict_word = {"id": word.id, "word": word.word, "context": json.loads(word.context), "order": word.order}
        dict_all["word_context"] = dict_word
    return JSONResponse(dict_all)


@app.post("/trying/skip/{trying_id}")
async def skip_trying(trying_id: int):
    try:
        async with get_session() as session:
            result = await session.execute(select(Trying).filter_by(id=trying_id))
            trying = result.scalars().first()
            if not trying:
                raise HTTPException(status_code=404, detail="Trying not found")

            # Переключаем флаг skip
            trying.skip = not trying.skip
            color = '#ffbfbf' if trying.skip else '#bfffbf'

        return {"message": f"Trying {trying_id} updated successfully", "skip": trying.skip, "trying_id": trying_id, "color": color}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/user_alpha/{trying_id}")
async def set_user_alpha(trying_id):
    try:
        async with get_session() as session:
            result = await session.execute(select(Trying).filter_by(id=int(trying_id)))
            trying = result.scalar_one_or_none()

            if trying:
                result_ua = await session.execute(select(UserAlpha).filter_by(user_id=trying.user_id))
                user_alpha = result_ua.scalar_one_or_none()
                if user_alpha:
                    await session.delete(user_alpha)
                else:
                    user_alpha = UserAlpha(user_id=trying.user_id)
                    session.add(user_alpha)

        return {"message": f"User id {trying.user_id} updated successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class UserTransactionCreate(BaseModel):
    amount: int




@app.post("/user_transaction/{trying_id}")
async def create_user_transaction(trying_id: int, payload: UserTransactionCreate):
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be greater than 0")

    async with get_session() as session:
        result_t = await session.execute(select(Trying).filter_by(id=trying_id))
        trying = result_t.scalar_one_or_none()

        if not trying:
            raise HTTPException(status_code=404, detail="Trying not found")

        result_uc = await session.execute(select(UserCoin).filter_by(user_id=trying.user_id))
        user_coin = result_uc.scalar_one_or_none()

        if not user_coin:
            user_coin = UserCoin(user_id=trying.user_id, coin=0)
            session.add(user_coin)
            await session.flush()

        user_coin.coin += payload.amount

        trans = UserTransaction(
            user_id=trying.user_id,
            amount=payload.amount,
            description='admin add neurons',
            date_trans=datetime.datetime.now()
        )
        session.add(trans)

        return {
            "message": "Transaction created",
            "user_id": trying.user_id,
            "trying_id": trying_id,
            "amount": payload.amount,
            "balance": user_coin.coin
        }


class WordContextUpdate(BaseModel):
    order: List[dict]


class WordContextDelete(BaseModel):
    index: int


class WordContextMove(BaseModel):
    from_index: int
    to_index: int


class WordContextEdit(BaseModel):
    index: int
    word: str


@app.post("/update-context/{word_id}")
async def update_context(word_id: int, context: WordContextUpdate):
    new_context = [i["word_text"].split('. ')[1] for i in context.order]
    word_id = int(word_id)
    async with get_session() as session:
        result = await session.execute(select(Word).filter_by(id=word_id))
        word = result.scalars().first()
        if not word:
            raise HTTPException(status_code=404, detail="Word not found")

        word.context = json.dumps(new_context)

    return {"message": f"Word {word_id} updated successfully", "context": new_context}


@app.post("/delete-context/{word_id}")
async def delete_context_item(word_id: int, payload: WordContextDelete):
    word_id = int(word_id)
    async with get_session() as session:
        word = await session.get(Word, word_id)
        if not word:
            raise HTTPException(status_code=404, detail="Word not found")

        context_list = json.loads(word.context)

        if payload.index < 0 or payload.index >= len(context_list):
            raise HTTPException(status_code=400, detail="Context index out of range")

        removed_item = context_list.pop(payload.index)
        word.context = json.dumps(context_list)

    return {
        "message": f"Context item {payload.index} removed from word {word_id}",
        "removed": removed_item,
        "context": context_list,
    }


@app.post("/edit-context/{word_id}")
async def edit_context_item(word_id: int, payload: WordContextEdit):
    word_id = int(word_id)
    async with get_session() as session:
        word = await session.get(Word, word_id)
        if not word:
            raise HTTPException(status_code=404, detail="Word not found")

        context_list = json.loads(word.context)

        if payload.index < 0 or payload.index >= len(context_list):
            raise HTTPException(status_code=400, detail="Context index out of range")

        edited_item = payload.word.strip()
        if not edited_item:
            raise HTTPException(status_code=400, detail="Context word cannot be empty")

        previous_item = context_list[payload.index]
        context_list[payload.index] = edited_item
        word.context = json.dumps(context_list)

    return {
        "message": f"Context item {payload.index} edited for word {word_id}",
        "previous": previous_item,
        "edited": edited_item,
        "context": context_list,
    }

@app.post("/move-context/{word_id}")
async def move_context_item(word_id: int, payload: WordContextMove):
    word_id = int(word_id)
    async with get_session() as session:
        word = await session.get(Word, word_id)
        if not word:
            raise HTTPException(status_code=404, detail="Word not found")

        context_list = json.loads(word.context)

        if payload.from_index < 0 or payload.from_index >= len(context_list):
            raise HTTPException(status_code=400, detail="Source context index out of range")

        if payload.to_index < 0 or payload.to_index >= len(context_list):
            raise HTTPException(status_code=400, detail="Target context index out of range")

        moved_item = context_list.pop(payload.from_index)
        context_list.insert(payload.to_index, moved_item)
        word.context = json.dumps(context_list)

    return {
        "message": f"Context item moved from {payload.from_index} to {payload.to_index} for word {word_id}",
        "moved": moved_item,
        "context": context_list,
    }

@app.get("/trying/control_ai/{trying_id}")
async def get_control_ai(trying_id):
    async with get_session() as session:
        result_t = await session.execute(select(Trying).filter_by(id=int(trying_id)))
        trying = result_t.scalar_one()

        if not trying.done:
            return {'text': '😴'}

        try:
            result_rc = await session.execute(select(ResultControl).filter_by(trying_id=trying.id))
            result_control = result_rc.scalar_one_or_none()
        except MultipleResultsFound:
            result_rc = await session.execute(select(ResultControl).filter_by(trying_id=trying.id))
            result_control = result_rc.scalars().all()
            for rc in result_control:
                await session.delete(rc)
            await session.flush()
            result_control = 0

        if not result_control:
            result_control = ResultControl(trying_id=trying.id, word_id=trying.word_id)
            session.add(result_control)
            await session.commit()

        if result_control.done:
            if result_control.result:
                dict_result = {'text': f'❤️ {str(round(result_control.probability, 3))}'}
            else:
                dict_result = {'text': f'☠️ {str(round(result_control.probability, 3))}'}

        else:
            model = app.state.control_model  # Получаем уже загруженную модель из app.state

            mark, prob = await check_control_al(trying, model)

            result_control.done = True
            result_control.result = mark
            result_control.probability = prob[0]

            dict_result = {'text': f'❤️ {str(round(prob[0], 3))}/{str(round(prob[1], 3))}'} if mark else {'text': f'☠️ {str(round(prob[0], 3))}/{str(round(prob[1], 3))}'}

    return dict_result


@app.get("/get_word_id_by_trying_id/{trying_id}")
async def get_word_id_by_trying_id(trying_id):
    async with get_session() as session:
        result_t = await session.execute(select(Trying).filter_by(id=int(trying_id)))
        trying = result_t.scalar_one()

    return {"word_id": trying.word_id}


@app.get("/graph_vers/{trying_id}")
async def get_graph_vers(trying_id):
    async with get_session() as session:
        result_t = await session.execute(select(Trying).filter_by(id=int(trying_id)))
        trying = result_t.scalar_one()

    chart_html = await graph_vers_plotly(trying)
    return HTMLResponse(content=chart_html, status_code=200)


@app.get("/graph_trying/{trying_id}")
async def get_graph_trying(trying_id):
    async with get_session() as session:
        result_t = await session.execute(select(Trying).filter_by(id=int(trying_id)))
        trying = result_t.scalar_one()

    chart_html = await draw_graph_user(trying.user_id)
    return HTMLResponse(content=chart_html, status_code=200)


@app.get("/graph_word/{word_id}")
async def get_graph_word(word_id):
    chart_html = await draw_graph_word(int(word_id))
    return HTMLResponse(content=chart_html, status_code=200)




@app.get("/graph_distr_trying/{word_id}")
async def get_graph_distr_trying(word_id):
    chart_html = await draw_distr_trying(int(word_id))
    return HTMLResponse(content=chart_html, status_code=200)


@app.get("/graph_distr_ai_trying/{word_id}")
async def get_graph_distr_ai_trying(word_id):
    chart_html = await draw_distr_ai_trying(int(word_id))
    return HTMLResponse(content=chart_html, status_code=200)


@app.get("/graph_ai_trying/{ai_trying_id}")
async def get_graph_ai_trying(ai_trying_id):
    chart_html = await draw_graph_ai_trying(int(ai_trying_id))
    return HTMLResponse(content=chart_html, status_code=200)



@app.get("/first_word/{trying_id}")
async def get_first_word(trying_id):
    async with get_session() as session:
        result_t = await session.execute(select(Trying).filter_by(id=int(trying_id)))
        trying = result_t.scalar_one()

        data = await get_first_word_by_user(trying.user_id)
        return data


@app.get("/reset_ai/{word_id}")
async def get_reset_ai(word_id):
    async with get_session() as session:
        result = await session.execute(select(ResultControl).filter_by(word_id=int(word_id)))
        result_controls = result.scalars().all()

        for rc in result_controls:
            rc.done = False

    return {"message": f"ResultControl {word_id} reset successfully"}


@app.get("/word_fact/{word_id}")
async def get_word_fact(request: Request, word_id):

    dict_fact = await get_dict_fact(word_id)

    return templates.TemplateResponse("word_fact.html", {"request": request, "dict_fact": dict_fact})

######### CONTROL AI ##########

@app.get("/control_ai/update_list")
async def update_list_control_ai():
    return await get_update_list_trying_train()


@app.get("/control_ai/add_trying_true/{trying_id}")
async def add_trying_true(trying_id):
    msg = await add_trying_to_model(True, int(trying_id))
    return {"message": msg}


@app.get("/control_ai/add_trying_false/{trying_id}")
async def add_trying_false(trying_id):
    msg = await add_trying_to_model(False, int(trying_id))
    return {"message": msg}


@app.get("/control_ai/rm_trying/{trying_id}")
async def rm_trying(trying_id):
    msg = await rm_trying_from_model(int(trying_id))
    return {"message": msg}


@app.get("/control_ai/auto_add_trying_true/{count}")
async def auto_add_trying_true(count):
    msg = await auto_add_trying(True, int(count))
    return {"message": msg}


@app.get("/control_ai/auto_add_trying_false/{count}")
async def auto_add_trying_false(count):
    msg = await auto_add_trying(False, int(count))
    return {"message": msg}


@app.get("/control_ai/training")
async def training():
    data = await train_model()
    return HTMLResponse(content=data, status_code=200)


@app.get("/control_ai/save_model")
async def save_model():
    data = await save_new_model()

    with open('control/control_model.pkl', 'rb') as f:
        app.state.control_model = pickle.load(f)

    return {"message": data}
