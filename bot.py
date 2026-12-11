import asyncio
import logging
import sqlite3
import time
from keep_alive import keep_alive
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiohttp import ClientSession, ClientTimeout

import config

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

BTN_STOCK, BTN_REQ, BTN_CONTACT = "📦 Остатки", "📝 Заявка на требования", "💬 Связаться с ответственным"
MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=BTN_STOCK), KeyboardButton(text=BTN_REQ)],
              [KeyboardButton(text=BTN_CONTACT)]],
    resize_keyboard=True,
)


# ---------- МойСклад ----------
class MoySklad:
    BASE = "https://api.moysklad.ru/api/remap/1.2"

    def __init__(self, token: str):
        self.headers = {"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip"}
        self.cache, self.ts = [], 0.0

    async def stock(self):
        if self.cache and time.time() - self.ts < 60:
            return self.cache
        rows, offset = [], 0
        async with ClientSession(headers=self.headers, timeout=ClientTimeout(total=30)) as s:
            while True:
                async with s.get(
                    f"{self.BASE}/report/stock/all",
                    params={"limit": 1000, "offset": offset, "stockMode": "all"},
                ) as r:
                    r.raise_for_status()
                    data = await r.json()
                part = data.get("rows", [])
                rows += part
                if len(part) < 1000:
                    break
                offset += 1000
        self.cache = [
            {
                "name": x.get("name", "?"),
                "code": x.get("code", ""),
                "article": x.get("article", ""),
                "stock": x.get("stock", 0),
                "reserve": x.get("reserve", 0),
                "uom": (x.get("uom") or {}).get("name", "шт"),
            }
            for x in rows
        ]
        self.ts = time.time()
        return self.cache

    async def search(self, q: str):
        q = q.lower().strip()
        return [
            i for i in await self.stock()
            if q in i["name"].lower() or q in i["code"].lower() or q in i["article"].lower()
        ]


def fmt_qty(v):
    return str(int(v)) if float(v).is_integer() else f"{v:.2f}"


def line(i):
    res = f" (резерв {fmt_qty(i['reserve'])})" if i["reserve"] else ""
    return f"• {i['name']} — <b>{fmt_qty(i['stock'])} {i['uom']}</b>{res}"


ms = MoySklad(config.MOYSKLAD_TOKEN)


# ---------- База данных ----------
db = sqlite3.connect(config.DB_PATH)
db.executescript("""
CREATE TABLE IF NOT EXISTS users(
  user_id INT PRIMARY KEY,
  req_name TEXT,
  req_position TEXT,
  req_phone TEXT
);
CREATE TABLE IF NOT EXISTS requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INT,
  user_name TEXT,
  req_name TEXT,
  req_position TEXT,
  req_phone TEXT,
  item TEXT,
  qty TEXT,
  comment TEXT,
  status TEXT DEFAULT 'new',
  created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS relay(chat_id INT, msg_id INT, user_id INT, PRIMARY KEY(chat_id, msg_id));
CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, val TEXT);
INSERT OR IGNORE INTO config(key, val) VALUES('group_id', '-1004409241307');
""")
db.commit()


def get_group_id() -> int:
    row = db.execute("SELECT val FROM config WHERE key='group_id'").fetchone()
    return int(row[0]) if row else -1004409241307


def set_group_id(gid: int):
    db.execute("INSERT OR REPLACE INTO config(key, val) VALUES('group_id', ?)", (str(gid),))
    db.commit()


def get_user_profile(uid: int):
    return db.execute("SELECT req_name, req_position, req_phone FROM users WHERE user_id=?", (uid,)).fetchone()


def save_user_profile(uid: int, name: str, position: str, phone: str):
    db.execute(
        "INSERT OR REPLACE INTO users(user_id, req_name, req_position, req_phone) VALUES(?,?,?,?)",
        (uid, name, position, phone),
    )
    db.commit()


# ---------- FSM и роутер ----------
class S(StatesGroup):
    stock_search = State()
    register_all = State()
    req_q = State()
    req_pick = State()
    req_qty = State()
    req_comment = State()
    contact = State()


router = Router()


def allowed(uid: int) -> bool:
    return not config.ALLOWED or uid in config.ALLOWED or uid in config.RESPONSIBLE


def uname(u) -> str:
    return f"{u.full_name}" + (f" (@{u.username})" if u.username else "")


@router.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    if not allowed(m.from_user.id):
        return await m.answer(f"Нет доступа. Ваш ID: {m.from_user.id} — передайте его ответственному.")
    await m.answer("Привет! Я бот для управления складом.", reply_markup=MENU)


@router.message(Command("cancel"))
async def cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Отменено.", reply_markup=MENU)


@router.message(Command("id"))
async def my_id(m: Message):
    if m.chat.type in {"group", "supergroup"}:
        set_group_id(m.chat.id)
        await m.answer(
            f"🤖 <b>Бот привязан к этой группе!</b>\n"
            f"ID группы: <code>{m.chat.id}</code>\n"
            f"Теперь все заявки на закуп будут приходить сюда!"
        )
    else:
        await m.answer(
            f"Ваш личный Telegram ID: <code>{m.from_user.id}</code>\n"
            f"ID привязанной группы для заявок: <code>{get_group_id()}</code>"
        )


# ----- Поиск остатков -----
@router.message(F.text == BTN_STOCK)
async def stock_menu(m: Message, state: FSMContext):
    if not allowed(m.from_user.id):
        return
    await state.set_state(S.stock_search)
    kb = InlineKeyboardBuilder()
    kb.button(text="📦 Показать весь склад", callback_data="view_all_stock")
    await m.answer(
        "🔎 <b>Просмотр остатков:</b>\n\nВведите название товара для поиска или нажмите кнопку ниже:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(S.stock_search, F.data == "view_all_stock")
async def stock_show_all(c: CallbackQuery, state: FSMContext):
    await c.answer("Загружаю весь склад...")
    await state.clear()
    try:
        items = await ms.stock()
        if not items:
            return await c.message.answer("На складе пока нет товаров.")
        summary = "\n".join(line(i) for i in items[:45])
        text = f"📦 <b>Остатки товаров (всего: {len(items)}):</b>\n\n{summary}"
        if len(items) > 45:
            text += f"\n\nПоказано 45 из {len(items)} товаров."
        await c.message.answer(text)
    except Exception as e:
        await c.message.answer(f"Ошибка при загрузке остатков: {e}")


@router.message(S.stock_search, F.text)
async def stock_by_query(m: Message, state: FSMContext):
    query = m.text.strip()
    if len(query) < 2:
        return await m.answer("Запрос слишком короткий (минимум 2 символа):")
    await state.clear()
    try:
        found = await ms.search(query)
        if not found:
            return await m.answer(f"❌ Товар «{query}» не найден.", reply_markup=MENU)
        summary = "\n".join(line(i) for i in found[:40])
        text = f"🔍 <b>Результаты поиска ({len(found)}):</b>\n\n{summary}"
        if len(found) > 40:
            text += f"\n\nПоказано 40 из {len(found)} товаров."
        await m.answer(text, reply_markup=MENU)
    except Exception as e:
        await m.answer(f"Ошибка поиска: {e}", reply_markup=MENU)


# ----- Заявка на требования -----
@router.message(F.text == BTN_REQ)
async def req_start(m: Message, state: FSMContext):
    if not allowed(m.from_user.id):
        return
    profile = get_user_profile(m.from_user.id)
    if profile:
        name, pos, phone = profile
        await state.update_data(req_name=name, req_position=pos, req_phone=phone)
        await state.set_state(S.req_q)
        await m.answer(
            f"📋 <b>Профиль найден:</b> {name} ({pos}, {phone})\n"
            f"Какую позицию вы хотите запросить со склада? (Введите название)"
        )
    else:
        await state.set_state(S.register_all)
        await m.answer(
            "👋 Похоже, это ваш первый запрос! Для регистрации введите данные через запятую.\n\n"
            "<b>Формат:</b> Имя Фамилия, Должность, Номер телефона\n"
            "<i>Пример: Иван Иванов, Электрик, +79998887766</i>"
        )


@router.message(S.register_all, F.text)
async def req_register_all(m: Message, state: FSMContext):
    parts = [p.strip() for p in m.text.split(",")]
    if len(parts) < 3:
        return await m.answer(
            "❌ Неверный формат. Введите Имя, Должность и Телефон через запятую.\n"
            "Пример: Иван Иванов, Мастер, +79991234567"
        )
    name, position, phone = parts[0], parts[1], ", ".join(parts[2:])
    save_user_profile(m.from_user.id, name, position, phone)
    await state.update_data(req_name=name, req_position=position, req_phone=phone)
    await state.set_state(S.req_q)
    await m.answer(f"✅ Профиль сохранён! Приветствуем, {name} ({position}).\n\nКакой товар хотите получить со склада?")


@router.message(S.req_q, F.text)
async def req_search(m: Message, state: FSMContext):
    try:
        found = (await ms.search(m.text))[:8]
    except Exception:
        logger.exception("Ошибка получения данных из МоегоСклада")
        found = []
    await state.update_data(manual=m.text, found=[i["name"] for i in found])
    kb = InlineKeyboardBuilder()
    for idx, i in enumerate(found):
        kb.button(text=f"{i['name'][:40]} · {fmt_qty(i['stock'])} {i['uom']}", callback_data=f"pick:{idx}")
    kb.button(text=f"✍️ Своё: «{m.text[:30]}»", callback_data="pick:manual")
    kb.adjust(1)
    await state.set_state(S.req_pick)
    await m.answer("Выберите позицию:", reply_markup=kb.as_markup())


@router.callback_query(S.req_pick, F.data.startswith("pick:"))
async def req_pick(c: CallbackQuery, state: FSMContext):
    d = await state.get_data()
    key = c.data.split(":")[1]
    item = d["manual"] if key == "manual" else d["found"][int(key)]
    await state.update_data(item=item)
    await state.set_state(S.req_qty)
    await c.message.edit_text(f"Позиция: <b>{item}</b>")
    await c.message.answer("Сколько нужно? Введите количество:")
    await c.answer()


@router.message(S.req_qty, F.text)
async def req_qty(m: Message, state: FSMContext):
    await state.update_data(qty=m.text.strip())
    await state.set_state(S.req_comment)
    await m.answer("Комментарий? Или отправьте «-»:")


@router.message(S.req_comment, F.text)
async def req_done(m: Message, state: FSMContext, bot: Bot):
    d = await state.get_data()
    comment = "" if m.text.strip() == "-" else m.text.strip()

    cur = db.execute(
        "INSERT INTO requests(user_id,user_name,req_name,req_position,req_phone,item,qty,comment) VALUES(?,?,?,?,?,?,?,?)",
        (m.from_user.id, uname(m.from_user), d["req_name"], d["req_position"], d["req_phone"], d["item"], d["qty"], comment),
    )
    db.commit()
    rid = cur.lastrowid
    await state.clear()

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Принять", callback_data=f"req:ok:{rid}")
    kb.button(text="❌ Отклонить", callback_data=f"req:no:{rid}")
    kb.adjust(2)

    text = (
        f"📝 <b>Заявка на требования №{rid}</b>\n"
        f"<b>ФИО:</b> {d['req_name']}\n"
        f"<b>Должность:</b> {d['req_position']}\n"
        f"<b>Телефон:</b> {d['req_phone']}\n"
        f"<b>Товар:</b> <b>{d['item']}</b>\n"
        f"<b>Количество:</b> {d['qty']}\n"
        f"<b>Комментарий:</b> {comment or '—'}"
    )

    target_group = get_group_id()
    try:
        await bot.send_message(target_group, text, reply_markup=kb.as_markup())
        await m.answer(f"✅ Заявка №{rid} успешно отправлена в группу!", reply_markup=MENU)
    except Exception:
        logger.exception("Ошибка отправки заявки в группу")
        await m.answer(
            f"⚠️ <b>Заявка №{rid} сохранена, но не отправлена в группу</b> (ID: {target_group}).\n"
            f"Добавьте бота в группу, выдайте права администратора и отправьте в ней <code>/id</code>.",
            reply_markup=MENU,
        )


@router.callback_query(F.data.startswith("req:"))
async def req_decide(c: CallbackQuery, bot: Bot):
    if c.from_user.id not in config.RESPONSIBLE:
        return await c.answer("Вы не являетесь ответственным лицом!", show_alert=True)
    _, act, rid = c.data.split(":")
    row = db.execute("SELECT user_id,item,status FROM requests WHERE id=?", (rid,)).fetchone()
    if not row or row[2] != "new":
        return await c.answer("Заявка уже обработана", show_alert=True)

    status = "approved" if act == "ok" else "rejected"
    label = "✅ принята" if act == "ok" else "❌ отклонена"
    db.execute("UPDATE requests SET status=? WHERE id=?", (status, rid))
    db.commit()

    await c.message.edit_text(c.message.html_text + f"\n\n<b>Статус: {label}</b> ({c.from_user.full_name})")
    try:
        await bot.send_message(row[0], f"Ваша заявка №{rid} ({row[1]}) {label}.")
    except Exception:
        pass
    await c.answer()


@router.message(Command("requests"))
async def list_requests(m: Message):
    if m.from_user.id in config.RESPONSIBLE:
        rows = db.execute("SELECT id,item,qty,user_name FROM requests WHERE status='new' ORDER BY id").fetchall()
    else:
        rows = db.execute(
            "SELECT id,item,qty,status FROM requests WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (m.from_user.id,),
        ).fetchall()
    if not rows:
        return await m.answer("Заявок нет.")
    await m.answer("\n".join(f"№{r[0]} · {r[1]} × {r[2]} · {r[3]}" for r in rows))


# ----- Связь с ответственным -----
@router.message(F.text == BTN_CONTACT)
async def contact_start(m: Message, state: FSMContext):
    if not allowed(m.from_user.id):
        return
    await state.set_state(S.contact)
    await m.answer("Напишите сообщение ответственным (/cancel — отмена):")


@router.message(S.contact)
async def contact_send(m: Message, state: FSMContext, bot: Bot):
    await state.clear()
    ok = False
    for rid in config.RESPONSIBLE:
        try:
            head = await bot.send_message(rid, f"💬 Сообщение от {uname(m.from_user)}.\nОтветьте реплаем на это сообщение.")
            copy = await m.copy_to(rid)
            for mid in (head.message_id, copy.message_id):
                db.execute("INSERT OR REPLACE INTO relay VALUES(?,?,?)", (rid, mid, m.from_user.id))
            db.commit()
            ok = True
        except Exception:
            logger.exception("Не удалось переслать сообщение админу %s", rid)
    await m.answer("Отправлено ✅ Ответ придёт в этот чат." if ok else "Ошибка отправки.", reply_markup=MENU)


@router.message(F.reply_to_message, F.from_user.id.in_(config.RESPONSIBLE))
async def responsible_reply(m: Message, bot: Bot):
    row = db.execute(
        "SELECT user_id FROM relay WHERE chat_id=? AND msg_id=?",
        (m.chat.id, m.reply_to_message.message_id),
    ).fetchone()
    if not row:
        return
    await bot.send_message(row[0], "💬 Ответ ответственного:")
    await m.copy_to(row[0])
    await m.answer("Доставлено ✅")


# ----- Фоновый планировщик остатков -----
async def check_low_stock_loop(bot: Bot):
    while True:
        try:
            await asyncio.sleep(config.CHECK_INTERVAL_SECONDS)
            items = await ms.stock()
            low_items = [i for i in items if i["stock"] <= config.LOW_STOCK_THRESHOLD]
            if not low_items:
                continue

            summary = "\n".join(line(i) for i in low_items[:100])
            text = f"🚨 <b>Автопроверка! Низкий остаток товаров (≤ {config.LOW_STOCK_THRESHOLD}):</b>\n\n{summary}"
            if len(low_items) > 100:
                text += f"\n\nПоказано 100 из {len(low_items)} товаров."

            for rid in config.RESPONSIBLE:
                try:
                    await bot.send_message(rid, text)
                except Exception:
                    logger.exception("Не удалось отправить отчёт админу %s", rid)
        except Exception:
            logger.exception("Ошибка планировщика остатков")
            await asyncio.sleep(60)


# ----- Точка входа -----
async def main():
    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    asyncio.create_task(check_low_stock_loop(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")
