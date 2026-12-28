import asyncio
import json
import os
import random
import sqlite3
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
CALL_INTERVAL = max(5, int(os.getenv("CALL_INTERVAL_SECONDS", "10")))
DB_PATH = os.getenv("DB_PATH", "bros_bingo.sqlite3")

if not TOKEN:
    raise RuntimeError("Set BOT_TOKEN in your .env file.")

bot = Bot(TOKEN)
dp = Dispatcher()
conn = sqlite3.connect(DB_PATH)
conn.row_factory = sqlite3.Row

def init_db():
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS players (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        full_name TEXT,
        joined_at TEXT
    );
    CREATE TABLE IF NOT EXISTS cards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        game_id INTEGER,
        numbers TEXT NOT NULL,
        active INTEGER DEFAULT 1
    );
    CREATE TABLE IF NOT EXISTS games (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        started_at TEXT,
        ended_at TEXT,
        called_numbers TEXT NOT NULL DEFAULT '[]'
    );
    CREATE TABLE IF NOT EXISTS winners (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        card_id INTEGER NOT NULL,
        pattern TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(game_id, card_id)
    );
    """)
    conn.commit()

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

def main_keyboard():
    kb = InlineKeyboardBuilder()
    kb.button(text="🎮 Play / Get cards", callback_data="get_cards")
    kb.button(text="🎟 My cards", callback_data="my_cards")
    kb.button(text="📢 Game status", callback_data="status")
    kb.button(text="💳 Payment information", callback_data="payment")
    kb.button(text="🏆 Winners", callback_data="winners")
    kb.adjust(1, 2, 2)
    return kb.as_markup()

def make_card():
    cols = [
        sorted(random.sample(range(1, 16), 5)),
        sorted(random.sample(range(16, 31), 5)),
        sorted(random.sample(range(31, 46), 5)),
        sorted(random.sample(range(46, 61), 5)),
        sorted(random.sample(range(61, 76), 5)),
    ]
    grid = [[cols[c][r] for c in range(5)] for r in range(5)]
    grid[2][2] = 0  # FREE center
    return grid

def card_text(grid):
    lines = [" B   I   N   G   O"]
    for row in grid:
        lines.append(" ".join("★" if n == 0 else f"{n:02d}" for n in row))
    return "```\n" + "\n".join(lines) + "\n```"

def active_game():
    return conn.execute("SELECT * FROM games WHERE status='running' ORDER BY id DESC LIMIT 1").fetchone()

def is_winner(grid, called):
    marked = [[(n == 0 or n in called) for n in row] for row in grid]
    lines = []
    lines.extend(marked)
    lines.extend([[marked[r][c] for r in range(5)] for c in range(5)])
    lines.append([marked[i][i] for i in range(5)])
    lines.append([marked[i][4-i] for i in range(5)])
    return any(all(line) for line in lines)

async def announce_winners(game_id, called):
    rows = conn.execute("SELECT id,user_id,numbers FROM cards WHERE game_id=?", (game_id,)).fetchall()
    for row in rows:
        grid = json.loads(row["numbers"])
        if is_winner(grid, set(called)):
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO winners(game_id,user_id,card_id,pattern,created_at) VALUES(?,?,?,?,?)",
                    (game_id, row["user_id"], row["id"], "line", datetime.now(timezone.utc).isoformat())
                )
                conn.commit()
                winner = conn.execute("SELECT changes()").fetchone()[0]
                if winner:
                    await bot.send_message(
                        row["user_id"],
                        f"🏆 Your card #{row['id']} has a winning line in game #{game_id}! "
                        "Please wait for admin verification."
                    )
                    await notify_admins(f"🏆 Potential winner: user {row['user_id']}, card #{row['id']}, game #{game_id}. Verify before confirming.")
            except Exception:
                pass

async def notify_admins(text):
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text)
        except Exception:
            pass

async def run_game(game_id):
    while True:
        game = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
        if not game or game["status"] != "running":
            break
        called = json.loads(game["called_numbers"])
        remaining = [n for n in range(1, 76) if n not in called]
        if not remaining:
            conn.execute("UPDATE games SET status='finished', ended_at=? WHERE id=?",
                         (datetime.now(timezone.utc).isoformat(), game_id))
            conn.commit()
            await broadcast(f"Game #{game_id} finished. All 75 numbers have been called.")
            break
        number = random.choice(remaining)
        called.append(number)
        conn.execute("UPDATE games SET called_numbers=? WHERE id=?", (json.dumps(called), game_id))
        conn.commit()
        letter = "BINGO"[(number - 1) // 15]
        await broadcast(f"🎱 Game #{game_id}\nCalled number: **{letter}-{number}**\nNumbers called: {len(called)}/75")
        await announce_winners(game_id, called)
        await asyncio.sleep(CALL_INTERVAL)

async def broadcast(text):
    players = conn.execute("SELECT user_id FROM players").fetchall()
    for p in players:
        try:
            await bot.send_message(p["user_id"], text, parse_mode="Markdown")
        except Exception:
            pass

@dp.message(CommandStart())
async def start(message: Message):
    u = message.from_user
    conn.execute(
        "INSERT OR REPLACE INTO players(user_id,username,full_name,joined_at) VALUES(?,?,?,COALESCE((SELECT joined_at FROM players WHERE user_id=?),?))",
        (u.id, u.username, u.full_name, u.id, datetime.now(timezone.utc).isoformat())
    )
    conn.commit()
    await message.answer(
        f"Welcome to *Bros Bingo Bot*, {u.first_name}!\n\n"
        "This is the free demo version. Choose an option below.",
        reply_markup=main_keyboard(), parse_mode="Markdown"
    )

@dp.message(Command("help"))
async def help_cmd(message: Message):
    await message.answer(
        "/start – open menu\n/myid – show your Telegram ID\n"
        "Admin: /admin, /newgame, /stopgame, /callnow, /announce TEXT"
    )

@dp.message(Command("myid"))
async def myid(message: Message):
    await message.answer(f"Your Telegram ID: `{message.from_user.id}`", parse_mode="Markdown")

@dp.callback_query(F.data == "get_cards")
async def get_cards(call: CallbackQuery):
    game = active_game()
    if not game:
        await call.message.answer("There is no open game yet. Please wait for the administrator.")
        await call.answer()
        return
    kb = InlineKeyboardBuilder()
    for count in range(1, 6):
        kb.button(text=f"{count} card(s)", callback_data=f"buycards:{count}")
    kb.adjust(2)
    await call.message.answer("Choose how many demo cards you want (1–5):", reply_markup=kb.as_markup())
    await call.answer()

@dp.callback_query(F.data.startswith("buycards:"))
async def buy_cards(call: CallbackQuery):
    count = int(call.data.split(":")[1])
    game = active_game()
    if not game:
        await call.message.answer("The game is no longer open.")
        await call.answer()
        return
    created = []
    for _ in range(count):
        grid = make_card()
        cur = conn.execute("INSERT INTO cards(user_id,game_id,numbers) VALUES(?,?,?)",
                           (call.from_user.id, game["id"], json.dumps(grid)))
        created.append((cur.lastrowid, grid))
    conn.commit()
    await call.message.answer(
        f"✅ Added {count} demo card(s) to game #{game['id']}."
    )
    for card_id, grid in created:
        await call.message.answer(f"🎟 Card #{card_id}\n{card_text(grid)}", parse_mode="Markdown")
    await call.answer()

@dp.callback_query(F.data == "my_cards")
async def my_cards(call: CallbackQuery):
    rows = conn.execute(
        "SELECT id,game_id,numbers FROM cards WHERE user_id=? ORDER BY id DESC LIMIT 10",
        (call.from_user.id,)
    ).fetchall()
    if not rows:
        await call.message.answer("You do not have any cards yet.")
    else:
        for row in rows:
            await call.message.answer(
                f"🎟 Card #{row['id']} — Game #{row['game_id']}\n{card_text(json.loads(row['numbers']))}",
                parse_mode="Markdown"
            )
    await call.answer()

@dp.callback_query(F.data == "status")
async def status(call: CallbackQuery):
    game = active_game()
    if not game:
        await call.message.answer("No game is currently running.")
    else:
        called = json.loads(game["called_numbers"])
        await call.message.answer(f"Game #{game['id']} is running. Numbers called: {len(called)}/75.")
    await call.answer()

@dp.callback_query(F.data == "payment")
async def payment(call: CallbackQuery):
    await call.message.answer(
        "💳 Telebirr payment is not enabled in this demo.\n"
        "Live payments will only be activated after merchant onboarding, API credentials, "
        "payment callback verification, and required gaming authorization are completed."
    )
    await call.answer()

@dp.callback_query(F.data == "winners")
async def winners(call: CallbackQuery):
    rows = conn.execute(
        "SELECT game_id,user_id,card_id,created_at FROM winners ORDER BY id DESC LIMIT 10"
    ).fetchall()
    if not rows:
        await call.message.answer("No winners have been recorded yet.")
    else:
        text = "🏆 Recent potential winners:\n" + "\n".join(
            f"Game #{r['game_id']} — User {r['user_id']} — Card #{r['card_id']}" for r in rows
        )
        await call.message.answer(text)
    await call.answer()

@dp.message(Command("admin"))
async def admin(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("This command is for administrators only.")
        return
    await message.answer(
        "🔐 *Admin commands*\n"
        "/newgame – open a new demo game and start automatic calls\n"
        "/stopgame – stop the active game\n"
        "/callnow – call one number immediately\n"
        "/announce Your message – notify all registered players\n"
        "/stats – show player/card statistics",
        parse_mode="Markdown"
    )

@dp.message(Command("newgame"))
async def new_game(message: Message):
    if not is_admin(message.from_user.id):
        return
    existing = active_game()
    if existing:
        await message.answer(f"Game #{existing['id']} is already running. Stop it first.")
        return
    cur = conn.execute(
        "INSERT INTO games(status,created_at,started_at,called_numbers) VALUES(?,?,?,?)",
        ("running", datetime.now(timezone.utc).isoformat(),
         datetime.now(timezone.utc).isoformat(), "[]")
    )
    conn.commit()
    game_id = cur.lastrowid
    await message.answer(f"✅ Demo game #{game_id} started. Automatic calls every {CALL_INTERVAL} seconds.")
    asyncio.create_task(run_game(game_id))
    await broadcast(f"🎮 Bros Bingo demo game #{game_id} is now open! Press Play / Get cards.")

@dp.message(Command("stopgame"))
async def stop_game(message: Message):
    if not is_admin(message.from_user.id):
        return
    game = active_game()
    if not game:
        await message.answer("No active game.")
        return
    conn.execute("UPDATE games SET status='stopped', ended_at=? WHERE id=?",
                 (datetime.now(timezone.utc).isoformat(), game["id"]))
    conn.commit()
    await message.answer(f"⏸ Game #{game['id']} stopped.")
    await broadcast(f"⏸ Bros Bingo game #{game['id']} has been stopped by the administrator.")

@dp.message(Command("callnow"))
async def call_now(message: Message):
    if not is_admin(message.from_user.id):
        return
    game = active_game()
    if not game:
        await message.answer("No active game.")
        return
    called = json.loads(game["called_numbers"])
    remaining = [n for n in range(1, 76) if n not in called]
    if not remaining:
        await message.answer("All numbers have been called.")
        return
    n = random.choice(remaining)
    called.append(n)
    conn.execute("UPDATE games SET called_numbers=? WHERE id=?", (json.dumps(called), game["id"]))
    conn.commit()
    letter = "BINGO"[(n - 1) // 15]
    await broadcast(f"🎱 Game #{game['id']} — **{letter}-{n}**")
    await announce_winners(game["id"], called)
    await message.answer(f"Called {letter}-{n}. (The automatic caller may also be running.)")

@dp.message(Command("announce"))
async def announce(message: Message):
    if not is_admin(message.from_user.id):
        return
    text = message.text.partition(" ")[2].strip()
    if not text:
        await message.answer("Usage: /announce Your announcement")
        return
    await broadcast("📢 Bros Bingo announcement:\n" + text)
    await message.answer("Announcement sent.")

@dp.message(Command("stats"))
async def stats(message: Message):
    if not is_admin(message.from_user.id):
        return
    players = conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    cards = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    games = conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
    await message.answer(f"Players: {players}\nCards: {cards}\nGames: {games}")

async def main():
    init_db()
    print("Bros Bingo Bot is starting...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
