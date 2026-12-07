from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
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
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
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
        """)
        db.execute("PRAGMA foreign_keys = ON")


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


def bearer_token(authorization: Optional[str]) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    return authorization[7:].strip()


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=24, pattern=r"^[A-Za-z0-9_]+$")
    password: str = Field(min_length=8, max_length=128)


class MessageInput(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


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
    return {"token": token, "user": {"id": user["id"], "username": user["username"]}}


@app.get("/api/me")
def me(authorization: Optional[str] = Header(default=None)):
    user = user_for_token(bearer_token(authorization))
    if not user:
        raise HTTPException(status_code=401, detail="Сессия не найдена")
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
    user = user_for_token(bearer_token(authorization))
    if not user:
        raise HTTPException(status_code=401, detail="Сессия не найдена")
    with connect_db() as db:
        cursor = db.execute(
            "INSERT INTO messages (user_id, text) VALUES (?, ?)",
            (user["id"], data.text.strip()),
        )
        row = db.execute(
            """SELECT messages.id, users.username, messages.text, messages.created_at
               FROM messages JOIN users ON users.id = messages.user_id
               WHERE messages.id = ?""",
            (cursor.lastrowid,),
        ).fetchone()
    return dict(row)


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
