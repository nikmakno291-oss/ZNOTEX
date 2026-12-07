from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "znotex.sqlite3"

app = FastAPI(title="ZNOTEX API", version="0.1.0")
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


def connect_db() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 10000")
    return db


def init_db() -> None:
    with connect_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                text TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS direct_chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_low INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                user_high INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_low, user_high),
                CHECK(user_low < user_high)
            );
            CREATE TABLE IF NOT EXISTS direct_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL REFERENCES direct_chats(id) ON DELETE CASCADE,
                sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                text TEXT NOT NULL CHECK(length(text) BETWEEN 1 AND 4000),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_direct_messages_chat ON direct_messages(chat_id, id);
            CREATE TABLE IF NOT EXISTS wallets (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                balance INTEGER NOT NULL DEFAULT 0 CHECK(balance >= 0)
            );
            CREATE TABLE IF NOT EXISTS fom_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                amount INTEGER NOT NULL,
                kind TEXT NOT NULL,
                note TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS daily_claims (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                claim_date TEXT NOT NULL,
                PRIMARY KEY(user_id, claim_date)
            );
            CREATE TABLE IF NOT EXISTS gift_catalog (
                id INTEGER PRIMARY KEY,
                code TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                emoji TEXT NOT NULL,
                price INTEGER NOT NULL CHECK(price > 0),
                redeem_value INTEGER NOT NULL CHECK(redeem_value >= 0),
                rarity TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_gifts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                gift_id INTEGER NOT NULL REFERENCES gift_catalog(id),
                owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                from_user_id INTEGER REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_user_gifts_owner ON user_gifts(owner_id);
            CREATE INDEX IF NOT EXISTS idx_fom_transactions_user ON fom_transactions(user_id, id DESC);
        """)
        gifts = [
            (1, "spark", "Искра", "✨", 20, 14, "Обычный"),
            (2, "coffee", "Кофе", "☕", 50, 35, "Обычный"),
            (3, "planet", "Планета", "🪐", 120, 84, "Редкий"),
            (4, "crown", "Корона", "👑", 300, 210, "Легендарный"),
        ]
        db.executemany(
            """INSERT OR IGNORE INTO gift_catalog
               (id, code, title, emoji, price, redeem_value, rarity)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            gifts,
        )


@app.on_event("startup")
def startup() -> None:
    init_db()


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return salt.hex() + "$" + digest.hex()


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 310_000
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def user_for_token(token: str):
    with connect_db() as db:
        return db.execute(
            """SELECT users.id, users.username FROM sessions
               JOIN users ON users.id = sessions.user_id
               WHERE sessions.token_hash = ?""",
            (token_digest(token),),
        ).fetchone()


def current_user(authorization: Optional[str]):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    user = user_for_token(authorization[7:].strip())
    if not user:
        raise HTTPException(status_code=401, detail="Сессия не найдена")
    return user


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=24, pattern=r"^[A-Za-z0-9_]+$")
    password: str = Field(min_length=8, max_length=128)


class MessageInput(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class DirectChatInput(BaseModel):
    username: str = Field(min_length=3, max_length=24, pattern=r"^[A-Za-z0-9_]+$")


class TransferInput(BaseModel):
    username: str = Field(min_length=3, max_length=24, pattern=r"^[A-Za-z0-9_]+$")
    amount: int = Field(gt=0, le=10000)


class GiftActionInput(BaseModel):
    gift_instance_id: int = Field(gt=0)


class GiftSendInput(BaseModel):
    gift_instance_id: int = Field(gt=0)
    username: str = Field(min_length=3, max_length=24, pattern=r"^[A-Za-z0-9_]+$")


def wallet_balance(db: sqlite3.Connection, user_id: int) -> int:
    row = db.execute("SELECT balance FROM wallets WHERE user_id = ?", (user_id,)).fetchone()
    return int(row["balance"]) if row else 0


def add_fom(db: sqlite3.Connection, user_id: int, amount: int, kind: str, note: str) -> None:
    db.execute(
        "UPDATE wallets SET balance = balance + ? WHERE user_id = ?",
        (amount, user_id),
    )
    db.execute(
        "INSERT INTO fom_transactions (user_id, amount, kind, note) VALUES (?, ?, ?, ?)",
        (user_id, amount, kind, note),
    )


@app.get("/")
def home():
    return FileResponse(FRONTEND / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True, "service": "ZNOTEX", "version": "0.1.0"}


@app.post("/api/register")
def register(data: Credentials):
    password_hash = hash_password(data.password)
    try:
        with connect_db() as db:
            cursor = db.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                (data.username, password_hash),
            )
            user_id = cursor.lastrowid
            db.execute("INSERT INTO wallets (user_id, balance) VALUES (?, 100)", (user_id,))
            db.execute(
                "INSERT INTO fom_transactions (user_id, amount, kind, note) VALUES (?, 100, 'welcome', 'Стартовый бонус')",
                (user_id,),
            )
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="Это имя пользователя уже занято")

    token = secrets.token_urlsafe(32)
    with connect_db() as db:
        db.execute(
            "INSERT INTO sessions (token_hash, user_id) VALUES (?, ?)",
            (token_digest(token), user_id),
        )
    return {"token": token, "user": {"id": user_id, "username": data.username}}


@app.post("/api/login")
def login(data: Credentials):
    with connect_db() as db:
        user = db.execute(
            "SELECT id, username, password_hash FROM users WHERE username = ? COLLATE NOCASE",
            (data.username,),
        ).fetchone()
    if not user or not verify_password(data.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Неверный логин или пароль")

    token = secrets.token_urlsafe(32)
    with connect_db() as db:
        db.execute(
            "INSERT INTO sessions (token_hash, user_id) VALUES (?, ?)",
            (token_digest(token), user["id"]),
        )
        db.execute("INSERT OR IGNORE INTO wallets (user_id, balance) VALUES (?, 0)", (user["id"],))
    return {"token": token, "user": {"id": user["id"], "username": user["username"]}}


@app.get("/api/me")
def me(authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    return {"id": user["id"], "username": user["username"]}


@app.get("/api/messages")
def get_messages():
    with connect_db() as db:
        rows = db.execute(
            """SELECT messages.id, users.username, messages.text, messages.created_at
               FROM messages JOIN users ON users.id = messages.user_id
               ORDER BY messages.id DESC LIMIT 100"""
        ).fetchall()
    return [dict(row) for row in reversed(rows)]


@app.post("/api/messages")
def send_message(data: MessageInput, authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    text = data.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Сообщение не может быть пустым")
    with connect_db() as db:
        cursor = db.execute(
            "INSERT INTO messages (user_id, text) VALUES (?, ?)",
            (user["id"], text),
        )
        row = db.execute(
            """SELECT messages.id, users.username, messages.text, messages.created_at
               FROM messages JOIN users ON users.id = messages.user_id
               WHERE messages.id = ?""",
            (cursor.lastrowid,),
        ).fetchone()
    return dict(row)



@app.get("/api/users/search")
def search_users(q: str = "", authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    query = q.strip()
    if len(query) < 2:
        return []
    with connect_db() as db:
        rows = db.execute(
            """SELECT id, username FROM users
               WHERE id != ? AND username LIKE ? ESCAPE '\\'
               ORDER BY username COLLATE NOCASE LIMIT 20""",
            (user["id"], "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"),
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/chats")
def list_direct_chats(authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    with connect_db() as db:
        rows = db.execute(
            """SELECT c.id, other.id AS user_id, other.username,
                      (SELECT text FROM direct_messages dm WHERE dm.chat_id = c.id ORDER BY dm.id DESC LIMIT 1) AS last_message,
                      (SELECT created_at FROM direct_messages dm WHERE dm.chat_id = c.id ORDER BY dm.id DESC LIMIT 1) AS last_message_at
               FROM direct_chats c
               JOIN users other ON other.id = CASE WHEN c.user_low = ? THEN c.user_high ELSE c.user_low END
               WHERE c.user_low = ? OR c.user_high = ?
               ORDER BY COALESCE(last_message_at, c.created_at) DESC""",
            (user["id"], user["id"], user["id"]),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/chats")
def create_direct_chat(data: DirectChatInput, authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    with connect_db() as db:
        other = db.execute(
            "SELECT id, username FROM users WHERE username = ? COLLATE NOCASE",
            (data.username,),
        ).fetchone()
        if not other:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        if other["id"] == user["id"]:
            raise HTTPException(status_code=400, detail="Нельзя создать чат с самим собой")
        low, high = sorted((user["id"], other["id"]))
        db.execute(
            "INSERT OR IGNORE INTO direct_chats (user_low, user_high) VALUES (?, ?)",
            (low, high),
        )
        chat = db.execute(
            "SELECT id FROM direct_chats WHERE user_low = ? AND user_high = ?",
            (low, high),
        ).fetchone()
    return {"id": chat["id"], "username": other["username"]}


def ensure_chat_member(db: sqlite3.Connection, chat_id: int, user_id: int):
    chat = db.execute(
        "SELECT id FROM direct_chats WHERE id = ? AND (user_low = ? OR user_high = ?)",
        (chat_id, user_id, user_id),
    ).fetchone()
    if not chat:
        raise HTTPException(status_code=404, detail="Чат не найден")
    return chat


@app.get("/api/chats/{chat_id}/messages")
def get_direct_messages(chat_id: int, authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    with connect_db() as db:
        ensure_chat_member(db, chat_id, user["id"])
        rows = db.execute(
            """SELECT dm.id, u.username, dm.sender_id, dm.text, dm.created_at
               FROM direct_messages dm JOIN users u ON u.id = dm.sender_id
               WHERE dm.chat_id = ? ORDER BY dm.id DESC LIMIT 100""",
            (chat_id,),
        ).fetchall()
    return [dict(row) for row in reversed(rows)]


@app.post("/api/chats/{chat_id}/messages")
def send_direct_message(chat_id: int, data: MessageInput, authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    message_text = data.text.strip()
    if not message_text:
        raise HTTPException(status_code=422, detail="Сообщение не может быть пустым")
    with connect_db() as db:
        ensure_chat_member(db, chat_id, user["id"])
        cursor = db.execute(
            "INSERT INTO direct_messages (chat_id, sender_id, text) VALUES (?, ?, ?)",
            (chat_id, user["id"], message_text),
        )
        row = db.execute(
            """SELECT dm.id, u.username, dm.sender_id, dm.text, dm.created_at
               FROM direct_messages dm JOIN users u ON u.id = dm.sender_id
               WHERE dm.id = ?""",
            (cursor.lastrowid,),
        ).fetchone()
    return dict(row)

@app.get("/api/economy/wallet")
def get_wallet(authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    with connect_db() as db:
        db.execute("INSERT OR IGNORE INTO wallets (user_id, balance) VALUES (?, 0)", (user["id"],))
        balance = wallet_balance(db, user["id"])
        transactions = db.execute(
            """SELECT amount, kind, note, created_at FROM fom_transactions
               WHERE user_id = ? ORDER BY id DESC LIMIT 8""",
            (user["id"],),
        ).fetchall()
    return {"currency": "FOM", "balance": balance, "transactions": [dict(row) for row in transactions]}


@app.post("/api/economy/daily")
def claim_daily(authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    today = datetime.now(timezone.utc).date().isoformat()
    with connect_db() as db:
        try:
            db.execute(
                "INSERT INTO daily_claims (user_id, claim_date) VALUES (?, ?)",
                (user["id"], today),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Ежедневный бонус уже получен. Возвращайся завтра!")
        add_fom(db, user["id"], 10, "daily", "Ежедневный бонус")
        balance = wallet_balance(db, user["id"])
    return {"ok": True, "received": 10, "balance": balance}


@app.post("/api/economy/transfer")
def transfer_fom(data: TransferInput, authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    if data.username.lower() == user["username"].lower():
        raise HTTPException(status_code=400, detail="Нельзя переводить FOM самому себе")
    with connect_db() as db:
        recipient = db.execute(
            "SELECT id, username FROM users WHERE username = ? COLLATE NOCASE",
            (data.username,),
        ).fetchone()
        if not recipient:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        db.execute("INSERT OR IGNORE INTO wallets (user_id, balance) VALUES (?, 0)", (recipient["id"],))
        changed = db.execute(
            "UPDATE wallets SET balance = balance - ? WHERE user_id = ? AND balance >= ?",
            (data.amount, user["id"], data.amount),
        ).rowcount
        if not changed:
            raise HTTPException(status_code=400, detail="Недостаточно FOM")
        db.execute(
            "INSERT INTO fom_transactions (user_id, amount, kind, note) VALUES (?, ?, 'transfer_out', ?)",
            (user["id"], -data.amount, f"Перевод пользователю @{recipient['username']}"),
        )
        add_fom(db, recipient["id"], data.amount, "transfer_in", f"Перевод от @{user['username']}")
        balance = wallet_balance(db, user["id"])
    return {"ok": True, "balance": balance}


@app.get("/api/gifts/catalog")
def gifts_catalog():
    with connect_db() as db:
        rows = db.execute(
            "SELECT id, code, title, emoji, price, redeem_value, rarity FROM gift_catalog ORDER BY price"
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/gifts/inventory")
def gifts_inventory(authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    with connect_db() as db:
        rows = db.execute(
            """SELECT ug.id AS instance_id, gc.title, gc.emoji, gc.rarity, gc.redeem_value,
                      ug.created_at, sender.username AS from_username
               FROM user_gifts ug JOIN gift_catalog gc ON gc.id = ug.gift_id
               LEFT JOIN users sender ON sender.id = ug.from_user_id
               WHERE ug.owner_id = ? ORDER BY ug.id DESC""",
            (user["id"],),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/gifts/buy/{gift_id}")
def buy_gift(gift_id: int, authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    with connect_db() as db:
        gift = db.execute("SELECT * FROM gift_catalog WHERE id = ?", (gift_id,)).fetchone()
        if not gift:
            raise HTTPException(status_code=404, detail="Подарок не найден")
        changed = db.execute(
            "UPDATE wallets SET balance = balance - ? WHERE user_id = ? AND balance >= ?",
            (gift["price"], user["id"], gift["price"]),
        ).rowcount
        if not changed:
            raise HTTPException(status_code=400, detail="Недостаточно FOM")
        db.execute(
            "INSERT INTO fom_transactions (user_id, amount, kind, note) VALUES (?, ?, 'gift_buy', ?)",
            (user["id"], -gift["price"], f"Покупка подарка: {gift['title']}"),
        )
        db.execute(
            "INSERT INTO user_gifts (gift_id, owner_id, from_user_id) VALUES (?, ?, ?)",
            (gift_id, user["id"], user["id"]),
        )
        balance = wallet_balance(db, user["id"])
    return {"ok": True, "balance": balance, "message": "Подарок добавлен в коллекцию"}


@app.post("/api/gifts/send")
def send_gift(data: GiftSendInput, authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    with connect_db() as db:
        recipient = db.execute(
            "SELECT id, username FROM users WHERE username = ? COLLATE NOCASE",
            (data.username,),
        ).fetchone()
        if not recipient:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        if recipient["id"] == user["id"]:
            raise HTTPException(status_code=400, detail="Нельзя отправить подарок самому себе")
        gift = db.execute(
            "SELECT id FROM user_gifts WHERE id = ? AND owner_id = ?",
            (data.gift_instance_id, user["id"]),
        ).fetchone()
        if not gift:
            raise HTTPException(status_code=404, detail="Подарок не найден в твоей коллекции")
        db.execute(
            "UPDATE user_gifts SET owner_id = ?, from_user_id = ? WHERE id = ?",
            (recipient["id"], user["id"], data.gift_instance_id),
        )
    return {"ok": True, "message": f"Подарок отправлен пользователю @{recipient['username']}"}


@app.post("/api/gifts/redeem")
def redeem_gift(data: GiftActionInput, authorization: Optional[str] = Header(default=None)):
    user = current_user(authorization)
    with connect_db() as db:
        row = db.execute(
            """SELECT ug.id, gc.title, gc.redeem_value FROM user_gifts ug
               JOIN gift_catalog gc ON gc.id = ug.gift_id
               WHERE ug.id = ? AND ug.owner_id = ?""",
            (data.gift_instance_id, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Подарок не найден в твоей коллекции")
        db.execute("DELETE FROM user_gifts WHERE id = ?", (data.gift_instance_id,))
        add_fom(db, user["id"], row["redeem_value"], "gift_redeem", f"Обмен подарка «{row['title']}» на FOM")
        balance = wallet_balance(db, user["id"])
    return {"ok": True, "received": row["redeem_value"], "balance": balance}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: str = ""):
    user = user_for_token(token) if token else None
    if not user:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        while True:
            await websocket.receive_text()
            await websocket.send_json({"type": "ping"})
    except WebSocketDisconnect:
        pass
