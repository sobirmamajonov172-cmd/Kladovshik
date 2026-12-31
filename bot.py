import asyncio
import logging
import sqlite3
import time
from html import escape
import os
from aiohttp import web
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

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
BTN_STOCK, BTN_REQ, BTN_CONTACT = '📦 Остатки', '📝 Заявка на требования', '💬 Связаться с ответственным'
MENU = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_STOCK), KeyboardButton(text=BTN_REQ)], [KeyboardButton(text=BTN_CONTACT)]], resize_keyboard=True)

class MoySklad:
    BASE = 'https://api.moysklad.ru/api/remap/1.2'
    def __init__(self, token):
        self.headers = {'Authorization': f'Bearer {token}', 'Accept-Encoding': 'gzip'}
        self.cache, self.ts = [], 0
    async def stock(self):
        if self.cache and time.time()-self.ts < 60:
            return self.cache
        rows, offset = [], 0
        async with ClientSession(headers=self.headers, timeout=ClientTimeout(total=30)) as s:
            while True:
                async with s.get(f'{self.BASE}/report/stock/all', params={'limit':1000,'offset':offset,'stockMode':'all'}) as r:
                    r.raise_for_status()
                    part = (await r.json()).get('rows', [])
                rows.extend(part)
                if len(part)<1000: break
                offset += 1000
        self.cache = [dict(name=x.get('name') or '?', code=x.get('code') or '', article=x.get('article') or '', stock=x.get('stock') or 0, reserve=x.get('reserve') or 0, uom=(x.get('uom') or {}).get('name','шт')) for x in rows]
        self.ts = time.time()
        return self.cache
    async def search(self,q):
        q=q.lower().strip()
        return [i for i in await self.stock() if any(q in str(i[k]).lower() for k in ('name','code','article'))]
ms=MoySklad(config.MOYSKLAD_TOKEN)
def fmt_qty(v): return f'{float(v):g}'
def line(i):
    return f"• {i['name']} — {fmt_qty(i['stock'])} {i['uom']}" + (f" (резерв {fmt_qty(i['reserve'])})" if i['reserve'] else '')
async def send_lines(send, heading, lines, **kwargs):
    text=heading
    for row in lines:
        row=str(row)[:3000]
        if len(text)+len(row)>3500:
            await send(text, parse_mode=None, **kwargs)
            await asyncio.sleep(0.4)
            text=''
        text += '\n'+row
    if text: await send(text, parse_mode=None, **kwargs)

db=sqlite3.connect(config.DB_PATH)
db.executescript('''CREATE TABLE IF NOT EXISTS users(user_id INT PRIMARY KEY,req_name TEXT,req_position TEXT,req_phone TEXT);
CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INT,user_name TEXT,req_name TEXT,req_position TEXT,req_phone TEXT,item TEXT,qty TEXT,comment TEXT,status TEXT DEFAULT 'new',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS relay(chat_id INT,msg_id INT,user_id INT,PRIMARY KEY(chat_id,msg_id));
CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY,val TEXT);
INSERT OR IGNORE INTO config VALUES('group_id','-1004409241307');''')
db.commit()
def get_group_id(): return int(db.execute("SELECT val FROM config WHERE key='group_id'").fetchone()[0])
def allowed(uid): return not config.ALLOWED or uid in config.ALLOWED or uid in config.RESPONSIBLE
def uname(u): return u.full_name + (f' (@{u.username})' if u.username else '')
class S(StatesGroup):
    stock_search=State(); register_all=State(); req_q=State(); req_pick=State(); req_qty=State(); req_comment=State(); contact=State()
router=Router()
# Restrict all handlers except /id and /start, which explain access.
from aiogram import BaseMiddleware
class Access(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if event.from_user is None:
            return
        if allowed(event.from_user.id) or (isinstance(event,Message) and (event.text or '').split(' ')[0].split('@')[0] in ('/start','/id')):
            return await handler(event,data)
        if isinstance(event,CallbackQuery): await event.answer('Нет доступа',show_alert=True)
        elif event.chat.type=='private': await event.answer('Нет доступа')
router.message.outer_middleware(Access()); router.callback_query.outer_middleware(Access())
@router.message(CommandStart())
async def start(m:Message,state:FSMContext):
    await state.clear()
    if not allowed(m.from_user.id): return await m.answer(f'Нет доступа. Ваш ID: {m.from_user.id}')
    await m.answer('Диспетчер Петрович. Выберите действие:',reply_markup=MENU)
@router.message(Command('cancel'))
async def cancel(m:Message,state:FSMContext):
    await state.clear(); await m.answer('Отменено.',reply_markup=MENU)
@router.message(Command('id'))
async def my_id(m:Message):
    if m.chat.type in ('group','supergroup') and m.from_user.id in config.RESPONSIBLE:
        db.execute("INSERT OR REPLACE INTO config VALUES('group_id',?)",(str(m.chat.id),)); db.commit()
        await m.answer(f'Группа заявок привязана: {m.chat.id}')
    else: await m.answer(f'Ваш ID: {m.from_user.id}')
@router.message(Command('requests'))
async def list_requests(m:Message):
    if m.from_user.id in config.RESPONSIBLE:
        rows=db.execute("SELECT id,item,qty,user_name FROM requests WHERE status='new' ORDER BY id").fetchall()
    else: rows=db.execute('SELECT id,item,qty,status FROM requests WHERE user_id=? ORDER BY id DESC LIMIT 10',(m.from_user.id,)).fetchall()
    await send_lines(m.answer,'Заявки:' if rows else 'Заявок нет.',(f'№{r[0]} · {r[1]} × {r[2]} · {r[3]}' for r in rows))
@router.message(F.text==BTN_STOCK)
async def stock_menu(m:Message,state:FSMContext):
    await state.clear(); await state.set_state(S.stock_search)
    kb=InlineKeyboardBuilder(); kb.button(text='Показать весь склад',callback_data='view_all_stock')
    await m.answer('Введите название, код или артикул товара:',reply_markup=kb.as_markup())
@router.callback_query(S.stock_search,F.data=='view_all_stock')
async def stock_show_all(c:CallbackQuery,state:FSMContext):
    await c.answer(); await state.clear()
    try:
        items=await ms.stock(); await send_lines(c.message.answer,f'Остатки: {len(items)} товаров',map(line,items))
    except Exception: logger.exception('Ошибка остатков'); await c.message.answer('Не удалось загрузить остатки.')
@router.message(F.text==BTN_REQ)
async def req_start(m:Message,state:FSMContext):
    await state.clear()
    p=db.execute('SELECT req_name,req_position,req_phone FROM users WHERE user_id=?',(m.from_user.id,)).fetchone()
    if p:
        await state.update_data(req_name=p[0],req_position=p[1],req_phone=p[2]); await state.set_state(S.req_q)
        await m.answer('Какой товар нужен?')
    else:
        await state.set_state(S.register_all); await m.answer('Введите ФИО, должность, телефон через запятую.')
@router.message(F.text==BTN_CONTACT)
async def contact_start(m:Message,state:FSMContext):
    await state.clear(); await state.set_state(S.contact); await m.answer('Напишите сообщение ответственному (/cancel — отмена).')
@router.message(F.reply_to_message,F.from_user.id.in_(config.RESPONSIBLE))
async def responsible_reply(m:Message,bot:Bot):
    row=db.execute('SELECT user_id FROM relay WHERE chat_id=? AND msg_id=?',(m.chat.id,m.reply_to_message.message_id)).fetchone()
    if not row:
        from aiogram.dispatcher.event.bases import SkipHandler
        raise SkipHandler
    try:
        await bot.send_message(row[0],'💬 Ответ ответственного:'); await m.copy_to(row[0]); await m.answer('Доставлено ✅')
    except Exception: logger.exception('Ошибка ответа'); await m.answer('Не удалось доставить ответ.')
@router.message(S.stock_search,F.text)
async def stock_by_query(m:Message,state:FSMContext):
    if len(m.text.strip())<2: return await m.answer('Минимум 2 символа.')
    await state.clear()
    try:
        items=await ms.search(m.text); await send_lines(m.answer,f'Найдено: {len(items)}',map(line,items),reply_markup=MENU)
    except Exception: logger.exception('Ошибка поиска'); await m.answer('Ошибка поиска.',reply_markup=MENU)
@router.message(S.register_all,F.text)
async def register(m:Message,state:FSMContext):
    p=[x.strip() for x in m.text.split(',',2)]
    if len(p)!=3 or not all(p): return await m.answer('Введите ФИО, должность, телефон через запятую.')
    db.execute('INSERT OR REPLACE INTO users VALUES(?,?,?,?)',(m.from_user.id,*p)); db.commit()
    await state.update_data(req_name=p[0],req_position=p[1],req_phone=p[2]); await state.set_state(S.req_q); await m.answer('Профиль сохранён. Какой товар нужен?')
@router.message(S.req_q,F.text)
async def req_search(m:Message,state:FSMContext):
    try: found=(await ms.search(m.text))[:8]
    except Exception: logger.exception('Ошибка поиска'); found=[]
    await state.update_data(manual=m.text,found=[i['name'] for i in found]); kb=InlineKeyboardBuilder()
    for n,i in enumerate(found): kb.button(text=line(i)[:64],callback_data=f'pick:{n}')
    kb.button(text=f'Свой вариант: {m.text[:30]}',callback_data='pick:manual'); kb.adjust(1)
    await state.set_state(S.req_pick); await m.answer('Выберите позицию:',reply_markup=kb.as_markup())
@router.callback_query(S.req_pick,F.data.startswith('pick:'))
async def req_pick(c:CallbackQuery,state:FSMContext):
    d=await state.get_data(); key=c.data.split(':')[1]
    try: item=d['manual'] if key=='manual' else d['found'][int(key)]
    except (KeyError,ValueError,IndexError): return await c.answer('Выбор устарел',show_alert=True)
    await state.update_data(item=item); await state.set_state(S.req_qty); await c.message.edit_text(f'Позиция: {escape(item)}'); await c.message.answer('Введите количество:'); await c.answer()
@router.message(S.req_qty,F.text)
async def req_qty(m:Message,state:FSMContext):
    await state.update_data(qty=m.text.strip()); await state.set_state(S.req_comment); await m.answer('Комментарий или «-»:')
@router.message(S.req_comment,F.text)
async def req_done(m:Message,state:FSMContext,bot:Bot):
    d=await state.get_data(); comment='' if m.text.strip()=='-' else m.text.strip()
    cur=db.execute('INSERT INTO requests(user_id,user_name,req_name,req_position,req_phone,item,qty,comment) VALUES(?,?,?,?,?,?,?,?)',(m.from_user.id,uname(m.from_user),d['req_name'],d['req_position'],d['req_phone'],d['item'],d['qty'],comment)); db.commit(); rid=cur.lastrowid; await state.clear()
    kb=InlineKeyboardBuilder(); kb.button(text='✅ Принять',callback_data=f'req:ok:{rid}'); kb.button(text='❌ Отклонить',callback_data=f'req:no:{rid}'); kb.adjust(2)
    text=f"Заявка №{rid}\nФИО: {d['req_name']}\nДолжность: {d['req_position']}\nТелефон: {d['req_phone']}\nТовар: {d['item']}\nКоличество: {d['qty']}\nКомментарий: {comment or '—'}"
    try:
        await bot.send_message(get_group_id(),text,parse_mode=None,reply_markup=kb.as_markup()); await m.answer(f'Заявка №{rid} отправлена.',reply_markup=MENU)
    except Exception: logger.exception('Ошибка отправки заявки'); await m.answer(f'Заявка №{rid} сохранена, но не отправлена в группу.',reply_markup=MENU)
@router.callback_query(F.data.startswith('req:'))
async def req_decide(c:CallbackQuery,bot:Bot):
    if c.from_user.id not in config.RESPONSIBLE: return await c.answer('Нет доступа',show_alert=True)
    _,act,rid=c.data.split(':'); row=db.execute('SELECT user_id,item,status FROM requests WHERE id=?',(rid,)).fetchone()
    if not row or row[2]!='new' or act not in ('ok','no'): return await c.answer('Заявка уже обработана или недоступна',show_alert=True)
    status,label=('approved','принята') if act=='ok' else ('rejected','отклонена')
    db.execute('UPDATE requests SET status=? WHERE id=?',(status,rid)); db.commit(); await c.answer(label)
    try: await c.message.edit_text((c.message.text or '')+f'\n\nСтатус: {label} ({c.from_user.full_name})',parse_mode=None)
    except Exception: logger.exception('Ошибка обновления сообщения')
    try: await bot.send_message(row[0],f'Ваша заявка №{rid} ({row[1]}) {label}.',parse_mode=None)
    except Exception: logger.exception('Ошибка уведомления')
@router.message(S.contact)
async def contact_send(m:Message,state:FSMContext,bot:Bot):
    await state.clear(); ok=False
    for rid in config.RESPONSIBLE:
        try:
            head=await bot.send_message(rid,f'Сообщение от {uname(m.from_user)}. Ответьте на это сообщение.',parse_mode=None); copy=await m.copy_to(rid)
            for mid in (head.message_id,copy.message_id): db.execute('INSERT OR REPLACE INTO relay VALUES(?,?,?)',(rid,mid,m.from_user.id))
            db.commit(); ok=True
        except Exception: logger.exception('Ошибка пересылки')
    await m.answer('Отправлено ✅ Ответ придёт в этот чат.' if ok else 'Ошибка отправки.',reply_markup=MENU)
@router.callback_query()
async def stale_button(c:CallbackQuery):
    await c.answer('Кнопка устарела, начните заново из меню.',show_alert=True)
async def check_low_stock_loop(bot):
    notified=set()  # товары, о которых уже сообщили: повторно не пишем, пока остаток не восстановится
    while True:
        await asyncio.sleep(config.CHECK_INTERVAL_SECONDS)
        try:
            low=[i for i in await ms.stock() if float(i['stock'])<=config.LOW_STOCK_THRESHOLD]
            keys={(i['name'],i['code']) for i in low}
            items=[i for i in low if (i['name'],i['code']) not in notified]
            notified=keys
            if not items: continue
            for rid in config.RESPONSIBLE:
                try: await send_lines(lambda text,**kw:bot.send_message(rid,text,**kw),'🚨 Низкий остаток товаров',map(line,items[:100]))
                except Exception: logger.exception('Ошибка уведомления об остатках')
        except Exception: logger.exception('Ошибка планировщика')
async def keep_alive():
    async def health(request):
        return web.Response(text="Kladovshik is running")
    app = web.Application()
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(config.PORT)).start()
    logger.info("HTTP server started")
    return runner

async def main():
    bot=Bot(config.BOT_TOKEN,default=DefaultBotProperties(parse_mode='HTML')); dp=Dispatcher(storage=MemoryStorage()); dp.include_router(router)
    runner=await keep_alive() if config.PORT else None; task=None
    try:
        await bot.delete_webhook(drop_pending_updates=False); task=asyncio.create_task(check_low_stock_loop(bot)); await dp.start_polling(bot)
    finally:
        if task:
            task.cancel(); await asyncio.gather(task,return_exceptions=True)
        if runner: await runner.cleanup()
        await bot.session.close(); db.close()
if __name__=='__main__': asyncio.run(main())
