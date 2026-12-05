import logging
import os
import sqlite3
import time

import requests
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
DB_PATH = os.getenv("DB_PATH", "data/sentinel.sqlite3")
SYSTEM_PROMPT = os.getenv(
    "SYSTEM_PROMPT",
    "Ты Sentinel AI — полезный русскоязычный ИИ-ассистент. "
    "Отвечай ясно, дружелюбно и по делу. Не выдавай себя за ChatGPT/OpenAI. "
    "Если не знаешь ответа, честно скажи об этом."
)

TG = f"https://api.telegram.org/bot{BOT_TOKEN}"
GEMINI = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"


def db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute("""CREATE TABLE IF NOT EXISTS history (
        chat_id INTEGER NOT NULL, role TEXT NOT NULL,
        content TEXT NOT NULL, created_at INTEGER NOT NULL
    )""")
    con.commit()
    return con


def tg(method, payload=None, timeout=40):
    response = requests.post(f"{TG}/{method}", json=payload or {}, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "Telegram API error"))
    return data["result"]


def send_text(chat_id, text):
    text = text or "Не получилось сформировать ответ."
    while text:
        chunk = text[:4000]
        if len(text) > 4000:
            cut = chunk.rfind("\n")
            if cut > 1500:
                chunk = chunk[:cut]
        tg("sendMessage", {"chat_id": chat_id, "text": chunk})
        text = text[len(chunk):].lstrip()


def ask_model(chat_id, prompt):
    con = db()
    rows = con.execute(
        "SELECT role, content FROM history WHERE chat_id=? ORDER BY created_at DESC LIMIT 16",
        (chat_id,)
    ).fetchall()
    rows.reverse()
    contents = [{"role": role, "parts": [{"text": body}]} for role, body in rows]
    contents.append({"role": "user", "parts": [{"text": prompt}]})
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.8, "maxOutputTokens": 1800}
    }
    response = requests.post(GEMINI, params={"key": GEMINI_API_KEY}, json=payload, timeout=90)
    response.raise_for_status()
    data = response.json()
    answer = "".join(
        part.get("text", "")
        for part in data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    ).strip()
    if not answer:
        raise RuntimeError("Модель вернула пустой ответ.")
    now = int(time.time())
    con.execute("INSERT INTO history VALUES (?, 'user', ?, ?)", (chat_id, prompt, now))
    con.execute("INSERT INTO history VALUES (?, 'model', ?, ?)", (chat_id, answer, now + 1))
    con.commit()
    con.close()
    return answer


def handle(message):
    chat_id = message.get("chat", {}).get("id")
    text = (message.get("text") or "").strip()
    if not chat_id or not text:
        return
    if text.startswith("/start"):
        send_text(chat_id, "Привет! Я Sentinel AI 🤖\nНапиши сообщение — отвечу с помощью ИИ.\n/reset — очистить память.")
        return
    if text.startswith("/reset"):
        con = db()
        con.execute("DELETE FROM history WHERE chat_id=?", (chat_id,))
        con.commit()
        con.close()
        send_text(chat_id, "Память этого чата очищена.")
        return
    try:
        tg("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        send_text(chat_id, ask_model(chat_id, text))
    except Exception:
        logging.exception("Message handling failed")
        send_text(chat_id, "Не удалось получить ответ. Попробуй немного позже.")


def main():
    offset = None
    logging.info("Sentinel AI started; model=%s", MODEL)
    while True:
        try:
            params = {"timeout": 25, "allowed_updates": ["message"]}
            if offset is not None:
                params["offset"] = offset
            for update in tg("getUpdates", params, timeout=35):
                offset = update["update_id"] + 1
                if update.get("message"):
                    handle(update["message"])
        except KeyboardInterrupt:
            break
        except Exception:
            logging.exception("Polling error")
            time.sleep(4)


if __name__ == "__main__":
    main()
