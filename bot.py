import json
import logging
import os
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request

# === НАСТРОЙКИ ===
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_GROUP_ID = -1005752150791
# =================

API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
logging.basicConfig(level=logging.INFO)

conn = sqlite3.connect("users.db")
cursor = conn.cursor()
cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        anon_id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER UNIQUE,
        topic_id INTEGER UNIQUE
    )
""")
conn.commit()


def backup_db():
    try:
        subprocess.run(["git", "add", "users.db"], check=False)
        subprocess.run(["git", "commit", "-m", "Save users.db"], check=False)
        subprocess.run(["git", "push"], check=False)
    except Exception as e:
        logging.error(f"Backup error: {e}")


def tg_call(method: str, data: dict = None):
    url = f"{API_URL}/{method}"
    payload = json.dumps(data or {}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=35) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        logging.error(f"HTTP Error {method}: {e.code} {err_body}")
        return {"ok": False, "error": err_body}
    except Exception as e:
        logging.error(f"Error {method}: {e}")
        return {"ok": False, "error": str(e)}


def get_topic_by_user(user_id: int):
    cursor.execute("SELECT anon_id, topic_id FROM users WHERE user_id = ?", (user_id,))
    return cursor.fetchone()


def get_user_by_topic(topic_id: int):
    cursor.execute("SELECT user_id FROM users WHERE topic_id = ?", (topic_id,))
    row = cursor.fetchone()
    return row[0] if row else None


def save_user(user_id: int, topic_id: int) -> int:
    cursor.execute("INSERT INTO users (user_id, topic_id) VALUES (?, ?)", (user_id, topic_id))
    conn.commit()
    backup_db()
    return cursor.lastrowid


def handle_private_message(msg: dict):
    user_id = msg["from"]["id"]
    chat_id = msg["chat"]["id"]
    message_id = msg["message_id"]

    user_data = get_topic_by_user(user_id)
    if not user_data:
        cursor.execute("SELECT COALESCE(MAX(anon_id), 0) + 1 FROM users")
        next_num = cursor.fetchone()[0]

        res = tg_call("createForumTopic", {
            "chat_id": ADMIN_GROUP_ID,
            "name": f"Аноним #{next_num}",
        })
        if not res.get("ok"):
            return
        topic_id = res["result"]["message_thread_id"]
        save_user(user_id, topic_id)

        tg_call("sendMessage", {
            "chat_id": ADMIN_GROUP_ID,
            "message_thread_id": topic_id,
            "text": f"🆕 Новый диалог: *Аноним #{next_num}*",
            "parse_mode": "Markdown",
        })
    else:
        _, topic_id = user_data

    copy_res = tg_call("copyMessage", {
        "chat_id": ADMIN_GROUP_ID,
        "from_chat_id": chat_id,
        "message_id": message_id,
        "message_thread_id": topic_id,
    })
    if not copy_res.get("ok"):
        cursor.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        conn.commit()
        backup_db()
        handle_private_message(msg)


def handle_group_reply(msg: dict):
    if msg.get("from", {}).get("is_bot"):
        return
    if "forum_topic_created" in msg or "forum_topic_closed" in msg:
        return

    topic_id = msg.get("message_thread_id")
    if not topic_id:
        return

    user_id = get_user_by_topic(topic_id)
    if not user_id:
        return

    res = tg_call("copyMessage", {
        "chat_id": user_id,
        "from_chat_id": ADMIN_GROUP_ID,
        "message_id": msg["message_id"],
    })
    if not res.get("ok"):
        tg_call("sendMessage", {
            "chat_id": ADMIN_GROUP_ID,
            "message_thread_id": topic_id,
            "reply_to_message_id": msg["message_id"],
            "text": "⚠️ Не удалось доставить сообщение (возможно, пользователь заблокировал бота).",
        })


def main():
    tg_call("deleteWebhook", {"drop_pending_updates": True})
    tg_call("getUpdates", {"offset": -1, "timeout": 1})
    logging.info("Start polling (relay + persistent DB mode)")
    offset = None
    while True:
        params = {"timeout": 25}
        if offset is not None:
            params["offset"] = offset
        updates = tg_call("getUpdates", params)
        if updates.get("ok"):
            for upd in updates.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message")
                if not msg:
                    continue
                chat = msg.get("chat", {})
                if chat.get("type") == "private":
                    handle_private_message(msg)
                elif chat.get("id") == ADMIN_GROUP_ID:
                    handle_group_reply(msg)
        else:
            if "Conflict" in str(updates.get("error", "")):
                logging.info("New instance started, stopping old instance.")
                break
            time.sleep(3)


if __name__ == "__main__":
    main()
