"""INTERNAL CHEATSTOP — демонстрационный Telegram-магазин.
Python 3.11+ / aiogram 3 / SQLite.
Реальные платежи НЕ подключены. Заказы и выдача работают только в демо-режиме.
"""

import asyncio
import logging
import os
import sqlite3
from pathlib import Path
from html import escape

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

try:
    from openai import AsyncOpenAI
except ImportError:
    AsyncOpenAI = None

# Автоматически читаем .env из папки, где лежит этот bot.py.
ENV_FILE = Path(__file__).resolve().with_name('.env')
if ENV_FILE.is_file():
    for raw_line in ENV_FILE.read_text(encoding='utf-8-sig').splitlines():
        line = raw_line.strip()
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

BOT_TOKEN = os.getenv('BOT_TOKEN', '').strip()
ADMIN_ID_RAW = os.getenv('ADMIN_ID', '0').strip()
try:
    ADMIN_ID = int(ADMIN_ID_RAW)
except ValueError:
    ADMIN_ID = 0
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY', '').strip()
OPENAI_MODEL = os.getenv('OPENAI_MODEL', 'gpt-4.1-mini').strip()
SUPPORT_USERNAME = os.getenv('SUPPORT_USERNAME', '').strip().lstrip('@')
DB_PATH = Path(os.getenv('DB_PATH', str(Path(__file__).resolve().with_name('shop.sqlite3'))))
if not DB_PATH.is_absolute():
    DB_PATH = Path(__file__).resolve().parent / DB_PATH

CATEGORIES = {
    'keys': '🔑 Купить ключи',
    'cheats': '🎮 Купить читы',
    'stars_buy': '⭐ Купить Stars',
    'stars_sell': '💰 Продать Stars',
    'subscriptions': '📱 Подписки',
    'vpn': '🔐 VPN',
    'topup': '💳 Пополнение',
    'neural': '🧠 Нейросети',
}

DB_PATH.parent.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
db.execute('PRAGMA foreign_keys = ON')
db.execute('''CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    price TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
)''')
db.execute('''CREATE TABLE IF NOT EXISTS stock (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    secret TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(product_id) REFERENCES products(id)
)''')
db.execute('''CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(product_id) REFERENCES products(id)
)''')
db.commit()

bot = Bot(token=BOT_TOKEN) if BOT_TOKEN else None
dp = Dispatcher()
ai_client = AsyncOpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY and AsyncOpenAI else None


class AdminFlow(StatesGroup):
    category = State()
    name = State()
    description = State()
    price = State()
    stock_product = State()
    stock_value = State()
    price_product = State()
    price_value = State()
    delete_product = State()


class ChatFlow(StatesGroup):
    chatting = State()


def is_admin(user_id: int) -> bool:
    return ADMIN_ID != 0 and user_id == ADMIN_ID


def main_menu() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    buttons = [
        ('🎮 Купить читы', 'cat:cheats'), ('🔑 Купить ключи', 'cat:keys'),
        ('⭐ Купить Stars', 'cat:stars_buy'), ('💰 Продать Stars', 'cat:stars_sell'),
        ('🧠 Нейросети', 'neural'), ('📱 Подписки', 'cat:subscriptions'),
        ('🔐 VPN', 'cat:vpn'), ('💳 Пополнение', 'topup'),
        ('📦 Мои заказы', 'orders'), ('👤 Мой профиль', 'profile'),
        ('🛟 Поддержка', 'support'),
    ]
    for title, data in buttons:
        b.button(text=title, callback_data=data)
    b.adjust(2, 2, 2, 2, 2, 1)
    return b.as_markup()


def admin_menu() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for title, data in [
        ('➕ Добавить товар', 'adm:add'), ('💰 Изменить цену', 'adm:price'),
        ('📦 Добавить ключи/доступы', 'adm:stock'), ('🗑 Скрыть товар', 'adm:delete'),
        ('📋 Список товаров', 'adm:list'), ('📊 Заказы', 'adm:orders'),
        ('⬅️ В магазин', 'home'),
    ]:
        b.button(text=title, callback_data=data)
    b.adjust(1)
    return b.as_markup()


def categories_keyboard() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for key, title in CATEGORIES.items():
        b.button(text=title, callback_data=f'admcat:{key}')
    b.button(text='Отмена', callback_data='admin')
    b.adjust(2)
    return b.as_markup()


def products_keyboard(category: str) -> InlineKeyboardMarkup:
    rows = db.execute(
        'SELECT id, name, price FROM products WHERE category=? AND active=1 ORDER BY id DESC',
        (category,),
    ).fetchall()
    b = InlineKeyboardBuilder()
    for row in rows:
        available = db.execute(
            'SELECT COUNT(*) AS n FROM stock WHERE product_id=? AND delivered=0',
            (row['id'],),
        ).fetchone()['n']
        label = f"{row['name']} — {row['price']}"
        if category in ('keys', 'vpn', 'cheats'):
            label += f' · в наличии: {available}'
        b.button(text=label[:64], callback_data=f"buy:{row['id']}")
    b.button(text='⬅️ Назад', callback_data='home')
    b.adjust(1)
    return b.as_markup()


def product_select_keyboard(prefix: str) -> InlineKeyboardMarkup:
    rows = db.execute(
        'SELECT id, name, price FROM products WHERE active=1 ORDER BY id DESC'
    ).fetchall()
    b = InlineKeyboardBuilder()
    for row in rows:
        b.button(text=f"{row['name']} — {row['price']}"[:64], callback_data=f"{prefix}:{row['id']}")
    b.button(text='Отмена', callback_data='admin')
    b.adjust(1)
    return b.as_markup()


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer('🖤 <b>INTERNAL CHEATSTOP</b>\nДобро пожаловать! Выберите нужный раздел:', reply_markup=main_menu())


@dp.message(Command('admin'))
async def admin(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer('⛔ Доступ запрещён.')
        return
    await message.answer('⚙️ <b>Панель администратора</b>', reply_markup=admin_menu())


@dp.callback_query(F.data == 'admin')
async def admin_cb(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    await state.clear()
    await call.message.answer('⚙️ <b>Панель администратора</b>', reply_markup=admin_menu())
    await call.answer()


@dp.callback_query(F.data == 'home')
async def home(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.answer('🖤 <b>INTERNAL CHEATSTOP</b>\nВыберите нужный раздел:', reply_markup=main_menu())
    await call.answer()


@dp.callback_query(F.data.startswith('cat:'))
async def show_category(call: CallbackQuery):
    category = call.data.split(':', 1)[1]
    title = CATEGORIES.get(category, 'Каталог')
    await call.message.answer(f'<b>{title}</b>\nВыберите товар:', reply_markup=products_keyboard(category))
    await call.answer()


@dp.callback_query(F.data == 'neural')
async def neural(call: CallbackQuery):
    b = InlineKeyboardBuilder()
    b.button(text='💬 Общаться с ChatGPT', callback_data='chat:start')
    b.button(text='⬅️ Назад', callback_data='home')
    b.adjust(1)
    await call.message.answer('🧠 <b>Нейросети</b>\nНажмите кнопку ниже, чтобы начать диалог.', reply_markup=b.as_markup())
    await call.answer()


@dp.callback_query(F.data == 'chat:start')
async def chat_start(call: CallbackQuery, state: FSMContext):
    if not ai_client:
        await call.message.answer('ChatGPT пока не подключён. Администратору нужно настроить OPENAI_API_KEY в файле .env.')
    else:
        await state.set_state(ChatFlow.chatting)
        await call.message.answer('Напишите сообщение для ChatGPT. Чтобы выйти, отправьте команду /start.')
    await call.answer()


@dp.message(ChatFlow.chatting)
async def chat_message(message: Message):
    if not ai_client:
        return
    try:
        response = await ai_client.responses.create(model=OPENAI_MODEL, input=message.text or '')
        answer = getattr(response, 'output_text', '') or 'Не удалось получить ответ.'
        for start_idx in range(0, len(answer), 4000):
            await message.answer(answer[start_idx:start_idx + 4000])
    except Exception:
        logging.exception('Ошибка запроса к OpenAI')
        await message.answer('Не удалось получить ответ. Попробуйте позже.')


@dp.callback_query(F.data == 'topup')
async def topup(call: CallbackQuery):
    await call.message.answer('💳 Пополнение пока работает только в демо-режиме. Реальные платежи не подключены.')
    await call.answer()


@dp.callback_query(F.data == 'support')
async def support(call: CallbackQuery):
    if SUPPORT_USERNAME:
        await call.message.answer(f'🛟 Поддержка: @{escape(SUPPORT_USERNAME)}')
    else:
        await call.message.answer('🛟 Контакт поддержки пока не настроен.')
    await call.answer()


@dp.callback_query(F.data == 'profile')
async def profile(call: CallbackQuery):
    count = db.execute('SELECT COUNT(*) AS n FROM orders WHERE user_id=?', (call.from_user.id,)).fetchone()['n']
    await call.message.answer(f'👤 <b>Ваш профиль</b>\nID: <code>{call.from_user.id}</code>\nКоличество заказов: {count}')
    await call.answer()


@dp.callback_query(F.data == 'orders')
async def orders(call: CallbackQuery):
    rows = db.execute(
        '''SELECT o.id, o.status, p.name FROM orders o
           JOIN products p ON p.id=o.product_id
           WHERE o.user_id=? ORDER BY o.id DESC LIMIT 20''',
        (call.from_user.id,),
    ).fetchall()
    if not rows:
        result_text = '📦 У вас пока нет заказов.'
    else:
        result_text = '📦 <b>Мои заказы</b>\n' + '\n'.join(
            f"Заказ №{r['id']} · {escape(r['name'])} · {escape(r['status'])}" for r in rows
        )
    await call.message.answer(result_text)
    await call.answer()


@dp.callback_query(F.data.startswith('buy:'))
async def buy(call: CallbackQuery):
    try:
        product_id = int(call.data.split(':', 1)[1])
    except (ValueError, IndexError):
        await call.answer('Некорректный товар', show_alert=True)
        return
    product = db.execute('SELECT * FROM products WHERE id=? AND active=1', (product_id,)).fetchone()
    if not product:
        await call.answer('Товар не найден', show_alert=True)
        return

    order_id = db.execute(
        'INSERT INTO orders(user_id, product_id, status) VALUES(?,?,?)',
        (call.from_user.id, product_id, 'ДЕМО — не оплачено'),
    ).lastrowid
    db.commit()

    stock = None
    if product['category'] in ('keys', 'vpn', 'cheats'):
        stock = db.execute(
            'SELECT id, secret FROM stock WHERE product_id=? AND delivered=0 ORDER BY id LIMIT 1',
            (product_id,),
        ).fetchone()

    if stock:
        db.execute('UPDATE stock SET delivered=1 WHERE id=? AND delivered=0', (stock['id'],))
        db.execute('UPDATE orders SET status=? WHERE id=?', ('ДЕМО — тестовая выдача', order_id))
        db.commit()
        await call.message.answer(
            f"🧪 <b>ТЕСТОВАЯ ВЫДАЧА</b>\nЗаказ №{order_id}\nТовар: {escape(product['name'])}\n"
            f"Демо-доступ: <code>{escape(stock['secret'])}</code>\n\nРеальная оплата не производилась."
        )
    else:
        await call.message.answer(
            f'Заказ №{order_id} создан в демо-режиме.\n'
            'Реальная оплата и автоматическая выдача не выполняются.'
        )
    await call.answer()


# ---------------- ПАНЕЛЬ АДМИНИСТРАТОРА ----------------

@dp.callback_query(F.data == 'adm:add')
async def adm_add(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    await state.set_state(AdminFlow.category)
    await call.message.answer('Выберите раздел для нового товара:', reply_markup=categories_keyboard())
    await call.answer()


@dp.callback_query(F.data.startswith('admcat:'))
async def adm_category(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    category = call.data.split(':', 1)[1]
    if category not in CATEGORIES:
        await call.answer('Раздел не найден', show_alert=True)
        return
    await state.update_data(category=category)
    await state.set_state(AdminFlow.name)
    await call.message.answer('Введите название товара:')
    await call.answer()


@dp.message(AdminFlow.name)
async def adm_name(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    name = (message.text or '').strip()[:100]
    if not name:
        await message.answer('Название не должно быть пустым. Введите название ещё раз:')
        return
    await state.update_data(name=name)
    await state.set_state(AdminFlow.description)
    await message.answer('Введите описание товара. Если описание не нужно, отправьте дефис: -')


@dp.message(AdminFlow.description)
async def adm_description(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    description = '' if (message.text or '').strip() == '-' else (message.text or '').strip()[:500]
    await state.update_data(description=description)
    await state.set_state(AdminFlow.price)
    await message.answer('Введите цену, например: 250 RUB или 3 USDT:')


@dp.message(AdminFlow.price)
async def adm_price(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    price = (message.text or '').strip()[:40]
    if not price:
        await message.answer('Цена не может быть пустой. Введите цену ещё раз:')
        return
    cur = db.execute(
        'INSERT INTO products(category,name,description,price) VALUES(?,?,?,?)',
        (data['category'], data['name'], data.get('description', ''), price),
    )
    db.commit()
    await state.clear()
    await message.answer(f"✅ Товар «{escape(data['name'])}» добавлен. Номер товара: {cur.lastrowid}", reply_markup=admin_menu())


@dp.callback_query(F.data == 'adm:price')
async def adm_price_start(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    await state.set_state(AdminFlow.price_product)
    await call.message.answer('Выберите товар, которому нужно изменить цену:', reply_markup=product_select_keyboard('setprice'))
    await call.answer()


@dp.callback_query(F.data.startswith('setprice:'))
async def adm_price_choose(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    try:
        pid = int(call.data.split(':', 1)[1])
    except ValueError:
        await call.answer('Некорректный номер товара', show_alert=True)
        return
    await state.update_data(product_id=pid)
    await state.set_state(AdminFlow.price_value)
    await call.message.answer('Введите новую цену:')
    await call.answer()


@dp.message(AdminFlow.price_value)
async def adm_price_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    price = (message.text or '').strip()[:40]
    if not price:
        await message.answer('Цена не может быть пустой. Введите новую цену:')
        return
    db.execute('UPDATE products SET price=? WHERE id=?', (price, data['product_id']))
    db.commit()
    await state.clear()
    await message.answer('✅ Цена обновлена.', reply_markup=admin_menu())


@dp.callback_query(F.data == 'adm:stock')
async def adm_stock_start(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    await state.set_state(AdminFlow.stock_product)
    await call.message.answer('Выберите товар, к которому добавить ключи или доступы:', reply_markup=product_select_keyboard('addstock'))
    await call.answer()


@dp.callback_query(F.data.startswith('addstock:'))
async def adm_stock_choose(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    try:
        pid = int(call.data.split(':', 1)[1])
    except ValueError:
        await call.answer('Некорректный номер товара', show_alert=True)
        return
    await state.update_data(product_id=pid)
    await state.set_state(AdminFlow.stock_value)
    await call.message.answer('Отправьте один ключ или доступ сообщением. Несколько добавляйте по одному.')
    await call.answer()


@dp.message(AdminFlow.stock_value)
async def adm_stock_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    secret = (message.text or '').strip()
    if not secret:
        await message.answer('Пустой доступ не добавлен. Отправьте текст ключа или доступа:')
        return
    db.execute('INSERT INTO stock(product_id,secret) VALUES(?,?)', (data['product_id'], secret[:1000]))
    db.commit()
    b = InlineKeyboardBuilder()
    b.button(text='➕ Добавить ещё', callback_data=f"addstock:{data['product_id']}")
    b.button(text='Готово', callback_data='admin')
    b.adjust(1)
    await message.answer('✅ Доступ добавлен в запас.', reply_markup=b.as_markup())


@dp.callback_query(F.data == 'adm:delete')
async def adm_delete_start(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    await state.set_state(AdminFlow.delete_product)
    await call.message.answer('Выберите товар, который нужно скрыть из каталога:', reply_markup=product_select_keyboard('delprod'))
    await call.answer()


@dp.callback_query(F.data.startswith('delprod:'))
async def adm_delete(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    try:
        pid = int(call.data.split(':', 1)[1])
    except ValueError:
        await call.answer('Некорректный номер товара', show_alert=True)
        return
    db.execute('UPDATE products SET active=0 WHERE id=?', (pid,))
    db.commit()
    await state.clear()
    await call.message.answer('✅ Товар скрыт из каталога. Старые заказы сохранены.', reply_markup=admin_menu())
    await call.answer()


@dp.callback_query(F.data == 'adm:list')
async def adm_list(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    rows = db.execute('SELECT id,category,name,price,active FROM products ORDER BY id DESC').fetchall()
    if not rows:
        result_text = 'Товаров пока нет.'
    else:
        result_text = '<b>Список товаров</b>\n' + '\n'.join(
            f"№{r['id']} · {escape(r['name'])} · {escape(r['price'])} · {'активен' if r['active'] else 'скрыт'}"
            for r in rows
        )
    await call.message.answer(result_text)
    await call.answer()


@dp.callback_query(F.data == 'adm:orders')
async def adm_orders(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer('Доступ запрещён', show_alert=True)
        return
    rows = db.execute(
        '''SELECT o.id,o.user_id,o.status,p.name FROM orders o
           JOIN products p ON p.id=o.product_id ORDER BY o.id DESC LIMIT 30'''
    ).fetchall()
    result_text = '<b>Последние заказы</b>\n' + ('\n'.join(
        f"№{r['id']} · {escape(r['name'])} · пользователь {r['user_id']} · {escape(r['status'])}"
        for r in rows
    ) if rows else 'Заказов пока нет.')
    await call.message.answer(result_text)
    await call.answer()


async def main():
    if not BOT_TOKEN:
        raise RuntimeError('Не найден BOT_TOKEN. Создайте файл .env рядом с bot.py и добавьте туда BOT_TOKEN=ваш_токен.')
    if not ADMIN_ID:
        raise RuntimeError('Не найден ADMIN_ID. Добавьте свой числовой Telegram ID в файл .env.')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)s | %(message)s')
    logging.info('Бот запускается...')
    await dp.start_polling(bot)


if __name__ == '__main__':
    try:
        asyncio.run(main())
    finally:
        db.close()
