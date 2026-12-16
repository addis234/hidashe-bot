import asyncio
import json
import logging
import os
import random
import re
import string
import threading
from typing import Tuple

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)
import uvicorn
import requests

# -------------------------------------------------------------
# SAFE OCR / TESSERACT IMPORT CHECK
# -------------------------------------------------------------
OCR_AVAILABLE = False
try:
    from PIL import Image
    import pytesseract

    pytesseract.get_tesseract_version()
    OCR_AVAILABLE = True
except Exception:
    OCR_AVAILABLE = False

# -------------------------------------------------------------
# CONFIGURATIONS & ENVIRONMENT VARIABLES
# -------------------------------------------------------------
BOT_TOKEN = os.environ.get("BOT_TOKEN")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "6722504980"))

CHANNEL_USERNAME = -1003865662998
TICKET_PRICE = 50
REFERRAL_BONUS = 10

# ለተጠቃሚው የሚታዩ ስሞች እና ለ SMS/ደረሰኝ ማረጋገጫ የሚያገለግሉ የአባት ስሞች + አካውንቶች
MY_CBE_DISPLAY_NAME = "Melkam"
MY_CBE_FATHER_NAME = "Enyew"
MY_CBE_ACC = "1000462638454"

MY_TELEBIRR_DISPLAY_NAME = "Addis"
MY_TELEBIRR_FATHER_NAME = "Alemayehu"
MY_TELEBIRR_ACC = "0981212774"

INVALID_DATA_MSG = (
    "የተሳሳተ መረጃ አስገብተዋል እባክዎ የተጠየቁትን ትክክለኛ መረጃ ያስገቡ።"
)
UNPAID_RECEIPT_MSG = (
    "ገንዘቡን አላስገቡም እባክዎ ገንዘቡን ገቢ በማድረግ ትኬትዎን ይውሰዱ!"
)

DB_FILE = "users_db.json"
USED_TXNS_FILE = "used_txns.json"

(
    DEPOSIT_METHOD,
    DEPOSIT_TICKET_COUNT,
    DEPOSIT_PHONE,
    DEPOSIT_PROOF,
    TRANSFER_TARGET_ID,
    TRANSFER_AMOUNT,
    TRANSFER_PIN,
    WITHDRAW_METHOD,
    WITHDRAW_ACCOUNT_INFO,
    WITHDRAW_AMOUNT,
    WITHDRAW_PIN,
    WALLET_TICKET_COUNT,
) = range(12)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
db_lock = threading.Lock()

# -------------------------------------------------------------
# FASTAPI & AFRICA'S TALKING SMS WEBHOOK
# -------------------------------------------------------------
web_app = FastAPI()


@web_app.get("/")
def read_root():
    return {"status": "ok", "bot": "running"}


@web_app.get("/ping")
def ping_endpoint():
    return PlainTextResponse("OK", status_code=200)


@web_app.get("/sms-webhook")
def sms_webhook_get():
    return "Webhook active"


@web_app.post("/sms-webhook")
async def sms_webhook_post(request: Request):
    form_data = await request.form()
    sender = form_data.get("from", "")
    text = form_data.get("text", "")
    date = form_data.get("date", "")

    if BOT_TOKEN and ADMIN_ID:
        telegram_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        message = f"አዲስ SMS ደርሷል!\n\nከ: {sender}\nመልእክት: {text}\nቀን: {date}"
        payload = {"chat_id": ADMIN_ID, "text": message}
        try:
            requests.post(telegram_url, json=payload, timeout=5)
        except Exception as e:
            logging.error(f"Error sending SMS to Telegram: {e}")

    return {"status": "success"}


def run_web_server():
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run(web_app, host="0.0.0.0", port=port, log_level="warning")


# -------------------------------------------------------------
# DATABASE MANAGEMENT
# -------------------------------------------------------------
def load_used_txns() -> set:
    if os.path.exists(USED_TXNS_FILE):
        try:
            with open(USED_TXNS_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_used_txn(txn_id: str):
    used_txns.add(txn_id)
    with db_lock:
        try:
            with open(USED_TXNS_FILE, "w", encoding="utf-8") as f:
                json.dump(list(used_txns), f)
        except Exception as e:
            logging.error(f"Error saving txns: {e}")


used_txns = load_used_txns()


def load_db() -> dict:
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            parsed_db = {}
            for k, v in data.items():
                if k.isdigit() or (k.startswith("-") and k[1:].isdigit()):
                    parsed_db[int(k)] = v
                else:
                    parsed_db[k] = v
            return parsed_db
        except Exception as e:
            logging.error(f"Error loading DB: {e}")
            return {"users": {}, "current_round": "round_1", "history": []}
    return {"users": {}, "current_round": "round_1", "history": []}


def save_db():
    with db_lock:
        try:
            with open(DB_FILE, "w", encoding="utf-8") as f:
                json.dump(database_root, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logging.error(f"Error saving DB: {e}")


database_root = load_db()

if "users" not in database_root:
    old_data = database_root.copy()
    database_root = {
        "current_round": "round_1",
        "history": [],
        "users": old_data,
    }
    save_db()

users_db = database_root["users"]


def user_has_any_ticket(user_data: dict) -> bool:
    if user_data.get("has_bought_ticket") is True:
        return True
    tickets = user_data.get("tickets", {})
    if isinstance(tickets, list) and len(tickets) > 0:
        return True
    if isinstance(tickets, dict):
        for round_tickets in tickets.values():
            if isinstance(round_tickets, list) and len(round_tickets) > 0:
                return True
    return False


def ensure_user_record(user_id: int, first_name: str = "ተጠቃሚ"):
    if user_id not in users_db:
        users_db[user_id] = {
            "first_name": first_name,
            "wallet_balance": 0,
            "pin": None,
            "ref_code": None,
            "has_bought_ticket": False,
            "referred_by": None,
            "referral_rewarded": False,
            "tickets": {},
            "referred_count": 0,
            "phone": None,
        }
    else:
        users_db[user_id]["first_name"] = first_name
        if "tickets" not in users_db[user_id]:
            users_db[user_id]["tickets"] = {}
        users_db[user_id].setdefault("referred_by", None)
        users_db[user_id].setdefault("referral_rewarded", False)
        users_db[user_id].setdefault("referred_count", 0)
        has_tkt = user_has_any_ticket(users_db[user_id])
        users_db[user_id]["has_bought_ticket"] = has_tkt
        if has_tkt and not users_db[user_id].get("ref_code"):
            users_db[user_id]["ref_code"] = generate_ref_code(user_id)
        if not has_tkt:
            users_db[user_id]["ref_code"] = None


def get_round_tickets_list(user_data: dict, current_round: str) -> list:
    user_tickets = user_data.get("tickets", {})
    if isinstance(user_tickets, list):
        return user_tickets
    if isinstance(user_tickets, dict):
        return list(user_tickets.get(current_round, []))
    return []


def add_tickets_to_user(user_id: int, current_round: str, count: int) -> list:
    if "tickets" not in users_db[user_id]:
        users_db[user_id]["tickets"] = {}
    if isinstance(users_db[user_id]["tickets"], list):
        old_list = users_db[user_id]["tickets"]
        users_db[user_id]["tickets"] = {current_round: old_list}

    round_list = users_db[user_id]["tickets"].setdefault(current_round, [])
    created = []
    for _ in range(count):
        tkt_no = generate_ticket_number()
        round_list.append(tkt_no)
        created.append(tkt_no)

    if count > 0:
        users_db[user_id]["has_bought_ticket"] = True
        if not users_db[user_id].get("ref_code"):
            users_db[user_id]["ref_code"] = generate_ref_code(user_id)

    return created


async def process_referral_reward(
    buyer_id: int, context: ContextTypes.DEFAULT_TYPE
):
    buyer_data = users_db.get(buyer_id, {})
    referrer_id = buyer_data.get("referred_by")
    already_rewarded = buyer_data.get("referral_rewarded", False)

    if not referrer_id or already_rewarded or referrer_id == buyer_id:
        return None

    if referrer_id not in users_db:
        return None

    users_db[referrer_id]["wallet_balance"] = (
        users_db[referrer_id].get("wallet_balance", 0) + REFERRAL_BONUS
    )
    users_db[referrer_id]["referred_count"] = (
        users_db[referrer_id].get("referred_count", 0) + 1
    )
    users_db[buyer_id]["referral_rewarded"] = True

    total_invited = users_db[referrer_id]["referred_count"]
    new_balance = users_db[referrer_id]["wallet_balance"]

    try:
        await context.bot.send_message(
            chat_id=referrer_id,
            text=(
                f"በሪፈራል ሊንክዎ የገባ ሰው ትኬት ስለቆረጠ {REFERRAL_BONUS} ETB ኮሚሽን ወደ ዋሌትዎ ገቢ ሆኗል!\n\n"
                f"እስካሁን የጋበዙት ሰው ብዛት፦ {total_invited} ሰው\n"
                f"አጠቃላይ የዋሌት ባላንስዎ፦ {new_balance} ETB"
            ),
        )
    except Exception as e:
        logging.error(f"Referral Notify Error: {e}")

    return referrer_id


def generate_ref_code(user_id: int) -> str:
    return f"REF{user_id}"


def generate_ticket_number() -> str:
    return "TKT" + "".join(random.choices(string.digits, k=6))


def get_main_keyboard():
    keyboard = [
        [
            KeyboardButton("🎟 ትኬት ይቁረጡ"),
            KeyboardButton("💸 ገንዘብ ያውጡ"),
        ],
        [
            KeyboardButton("🔄 ገንዘብ ይላኩ"),
            KeyboardButton("🎁 የሽልማት ዝርዝር"),
        ],
        [KeyboardButton("💼 የኔ ዋሌት")],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def is_valid_phone_number(phone_str: str) -> bool:
    digits_only = re.sub(r"[\s\-\+]", "", phone_str.strip())
    if digits_only.startswith("251") and len(digits_only) == 12:
        digits_only = "0" + digits_only[3:]
    return (
        digits_only.isdigit()
        and len(digits_only) == 10
        and digits_only.startswith("0")
    )


# -------------------------------------------------------------
# AUTOMATIC BACKUP TO ADMIN
# -------------------------------------------------------------
async def backup_database_to_admin(context: ContextTypes.DEFAULT_TYPE):
    try:
        if os.path.exists(DB_FILE):
            with open(DB_FILE, "rb") as doc:
                await context.bot.send_document(
                    chat_id=ADMIN_ID,
                    document=doc,
                    caption="የደንበኞች መረጃ አውቶማቲክ ባክአፕ (Backup File)",
                )
    except Exception as e:
        logging.error(f"Backup Error: {e}")


# -------------------------------------------------------------
# VERIFICATION LOGIC (CBE & TELEBIRR + FATHER NAME + ACC + AMOUNT + TIME)
# -------------------------------------------------------------
def verify_receipt_text(
    text: str, expected_amount: int, method: str
) -> Tuple[bool, str]:
    if not text or not text.strip():
        return False, UNPAID_RECEIPT_MSG

    clean_text = " ".join(text.lower().split())
    compact_text = re.sub(r"[\s\-]", "", clean_text)

    if method == "CBE":
        father_name_token = MY_CBE_FATHER_NAME.lower()
        expected_acc = MY_CBE_ACC.lower()
    else:
        father_name_token = MY_TELEBIRR_FATHER_NAME.lower()
        expected_acc = MY_TELEBIRR_ACC.lower()

    has_father_name = (
        re.search(rf"\b{re.escape(father_name_token)}\b", clean_text) is not None
    )
    has_acc = expected_acc in compact_text

    if not (has_father_name and has_acc):
        return False, UNPAID_RECEIPT_MSG

    amount_str = f"{expected_amount:,}"
    amount_pattern = rf"\b({expected_amount}|{amount_str})(\.00)?\b"
    if not re.search(amount_pattern, text):
        return False, UNPAID_RECEIPT_MSG

    time_match = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?\b", text)
    if not time_match:
        return False, UNPAID_RECEIPT_MSG

    txn_match = re.search(r"\b(FT[A-Za-z0-9]{8,12}|[A-Za-z0-9]{10,14})\b", text)
    if txn_match:
        txn_id = txn_match.group(1).upper()
        if txn_id in used_txns:
            return False, UNPAID_RECEIPT_MSG
        save_used_txn(txn_id)

    return True, "ማረጋገጫው ተሳክቷል!"


# -------------------------------------------------------------
# COMMAND & MENU HANDLERS
# -------------------------------------------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    first_name = update.effective_user.first_name or "ተጠቃሚ"
    is_new_user = user_id not in users_db

    ensure_user_record(user_id, first_name)

    if context.args:
        ref_param = context.args[0].strip()
        if ref_param.startswith("REF") and ref_param[3:].isdigit():
            ref_uid = int(ref_param[3:])
            if (
                ref_uid != user_id
                and ref_uid in users_db
                and not users_db[user_id].get("referred_by")
                and is_new_user
            ):
                users_db[user_id]["referred_by"] = ref_uid

    save_db()

    await update.message.reply_text(
        "እንኳን ወደ ህዳሴ ዲጂታል ሎተሪ በደህና መጡ!\n\n"
        "የሎተሪ ትኬት በመቁረጥ የተለያዩ አጓጊ ሽልማቶችን ያሸንፉ!\n"
        "የሎተሪ አወጣጥ ሂደቱ ግልጽ እና አጓጊ ሆኖ በቻናላችን ቀጥታ (Live) ይተላለፋል።",
        reply_markup=get_main_keyboard(),
    )

    if not users_db[user_id].get("pin"):
        await update.message.reply_text(
            "ለአካውንትዎ ደህንነት ሲባል ለወደፊት ገንዘብ ሲልኩና ሲያወጡ የሚያገለግልዎትን ባለ 4 አሃዝ የሚስጥር ቁጥር (PIN) ያስገቡ፦"
        )


async def general_text_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    user_id = update.effective_user.id
    text = update.message.text.strip()

    if user_id in users_db and not users_db[user_id].get("pin"):
        if text.isdigit() and len(text) == 4:
            users_db[user_id]["pin"] = text
            save_db()
            await update.message.reply_text(
                "የሚስጥር ቁጥርዎ በጥሩ ሁኔታ ተመዝግቧል! አሁን አገልግሎቱን መጠቀም ይችላሉ።",
                reply_markup=get_main_keyboard(),
            )
        else:
            await update.message.reply_text(
                "የሚስጥር ቁጥር ባለ 4 አሃዝ ቁጥር መሆን አለበት (ምሳሌ፦ 1234)። እባክዎን እንደገና ያስገቡ፦"
            )


async def show_rewards(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = (
        "የሽልማት ዝርዝር፦\n\n"
        "1ኛ እጣ 10,000 ብር\n\n"
        "2ኛ እጣ 8,000 ብር\n\n"
        "3ኛ እጣ 6,000 ብር\n\n"
        "4ኛ እጣ 5,000 ብር\n\n"
        "5ኛ እጣ 4,000 ብር\n\n"
        "6ኛ እጣ 3,000 ብር\n\n"
        "7ኛ እጣ 2,000 ብር\n\n"
        "8ኛ እጣ 1,500 ብር\n\n"
        "9ኛ እጣ 1,000 ብር\n\n"
        "10ኛ እጣ 500 ብር\n\n"
        "ሌሎች አጓጊ ሽልማቶችን በ ሁለተኛ ዙር ይጠብቁን!"
    )
    await update.message.reply_text(msg)


async def show_wallet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    first_name = update.effective_user.first_name or "ተጠቃሚ"

    ensure_user_record(user_id, first_name)
    save_db()

    user_data = users_db.get(user_id, {})
    balance = user_data.get("wallet_balance", 0)
    referred_count = user_data.get("referred_count", 0)
    has_ticket = user_has_any_ticket(user_data)

    current_round = database_root.get("current_round", "round_1")
    round_tickets = get_round_tickets_list(user_data, current_round)
    tickets_count = len(round_tickets)

    if round_tickets:
        tickets_lines = "\n".join(f"• {tkt}" for tkt in round_tickets)
    else:
        tickets_lines = "እስካሁን ትኬት አልቆረጡም"

    if has_ticket:
        ref_code = user_data.get("ref_code") or generate_ref_code(user_id)
        bot_username = context.bot.username
        ref_link = (
            f"https://t.me/{bot_username}?start={ref_code}"
            if bot_username
            else ref_code
        )
        referral_section = (
            f"የእርስዎ ሪፈራል ኮድ፦ {ref_code}\n"
            f"የሪፈራል ሊንክ፦ {ref_link}"
        )
    else:
        referral_section = (
            "የሪፈራል ኮድ፦ ገና አልተሰጠዎትም (ቢያንስ 1 ትኬት ሲቆርጡ የሪፈራል ኮድዎ ይሰጥዎታል)"
        )

    msg = (
        f"የእርስዎ አካውንት መረጃ\n\n"
        f"የእርስዎ ID፦ {user_id}\n"
        f"የዋሌት መጠን፦ {balance} ETB\n"
        f"የቆረጡት ትኬት ብዛት ({current_round})፦ {tickets_count}\n"
        f"የትኬት ቁጥሮች ({current_round})፦\n{tickets_lines}\n\n"
        f"የጋበዙት ሰው ብዛት፦ {referred_count} ሰው\n"
        f"{referral_section}"
    )
    await update.message.reply_text(msg)


# -------------------------------------------------------------
# 🎟 TICKET BUYING FLOW (WALLET, CBE OR TELEBIRR)
# -------------------------------------------------------------
async def start_buy_ticket(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    first_name = update.effective_user.first_name or "ተጠቃሚ"
    ensure_user_record(user_id, first_name)
    save_db()

    balance = users_db[user_id].get("wallet_balance", 0)
    keyboard = []
    if balance >= TICKET_PRICE:
        max_tickets = balance // TICKET_PRICE
        keyboard.append(
            [
                InlineKeyboardButton(
                    f"💼 ከዋሌት ቁረጥ (ቀሪ፦ {balance} ETB / እስከ {max_tickets} ትኬት)",
                    callback_data="dep_WALLET",
                )
            ]
        )
    keyboard.append(
        [InlineKeyboardButton("CBE Birr / Bank", callback_data="dep_CBE")]
    )
    keyboard.append(
        [InlineKeyboardButton("Telebirr", callback_data="dep_Telebirr")]
    )

    await update.message.reply_text(
        f"የአንድ ትኬት ዋጋ፦ {TICKET_PRICE} ETB\n"
        f"የአሁኑ ዋሌት ባላንስ፦ {balance} ETB\n\n"
        "እባክዎን ትኬት የሚቆርጡበትን መንገድ ይምረጡ፦",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return DEPOSIT_METHOD


async def deposit_method_selected(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()
    method = query.data.replace("dep_", "")
    context.user_data["dep_method"] = method

    if method == "WALLET":
        user_id = query.from_user.id
        balance = users_db.get(user_id, {}).get("wallet_balance", 0)
        max_tickets = balance // TICKET_PRICE
        if max_tickets < 1:
            await query.edit_message_text(
                f"በዋሌትዎ በቂ ባላንስ የለዎትም ({balance} ETB)። እባክዎን በ CBE ወይም Telebirr ይክፈሉ።"
            )
            return ConversationHandler.END

        await query.edit_message_text(
            f"የመረጡት መንገድ፦ ከዋሌት (ቀሪ፦ {balance} ETB)\n"
            f"የአንድ ትኬት ዋጋ፦ {TICKET_PRICE} ETB (ከፍተኛ ብዛት፦ {max_tickets})\n\n"
            "መቁረጥ የሚፈልጉትን የትኬት ብዛት በቁጥር ያስገቡ (ለምሳሌ፦ 1)፦"
        )
        return WALLET_TICKET_COUNT

    await query.edit_message_text(
        f"የመረጡት መንገድ፦ {method}\n"
        f"የአንድ ትኬት ዋጋ፦ {TICKET_PRICE} ETB\n\n"
        "መቁረጥ የሚፈልጉትን የትኬት ብዛት በቁጥር ያስገቡ (ለምሳሌ፦ 1፣ 2፣ 3...)፦"
    )
    return DEPOSIT_TICKET_COUNT


async def wallet_ticket_count_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    text = update.message.text.strip()
    if not text.isdigit() or int(text) < 1:
        await update.message.reply_text(INVALID_DATA_MSG)
        return WALLET_TICKET_COUNT

    ticket_count = int(text)
    total_cost = ticket_count * TICKET_PRICE
    user_id = update.effective_user.id
    first_name = update.effective_user.first_name or "ተጠቃሚ"
    ensure_user_record(user_id, first_name)

    current_bal = users_db[user_id].get("wallet_balance", 0)
    if total_cost > current_bal:
        await update.message.reply_text(INVALID_DATA_MSG)
        return WALLET_TICKET_COUNT

    users_db[user_id]["wallet_balance"] = current_bal - total_cost
    current_round = database_root.get("current_round", "round_1")
    created_tickets = add_tickets_to_user(user_id, current_round, ticket_count)
    ref_owner_id = await process_referral_reward(user_id, context)
    save_db()

    tickets_bullet_list = "\n".join(f"• {t}" for t in created_tickets)
    total_round_tickets = len(
        get_round_tickets_list(users_db[user_id], current_round)
    )
    remaining_bal = users_db[user_id]["wallet_balance"]
    my_ref_code = users_db[user_id]["ref_code"]

    await update.message.reply_text(
        f"ከዋሌትዎ {total_cost} ETB ተቀንሶ ትኬትዎ ተቆርጧል!\n\n"
        f"አሁን የቆረጡት ትኬት ብዛት፦ {ticket_count}\n"
        f"የትኬት ቁጥሮች ({current_round})፦\n{tickets_bullet_list}\n\n"
        f"በዚህ ዙር አጠቃላይ የትኬት ብዛትዎ፦ {total_round_tickets}\n"
        f"ቀሪ የዋሌት ባላንስዎ፦ {remaining_bal} ETB\n"
        f"የእርስዎ ሪፈራል ኮድ፦ {my_ref_code}\n\n"
        "መልካም እድል!",
        reply_markup=get_main_keyboard(),
    )

    try:
        admin_msg = (
            f"ከዋሌት ትኬት ተቆርጧል!\n\n"
            f"ተጠቃሚ ID፦ {user_id}\n"
            f"የተቆረጠ ብዛት፦ {ticket_count} ({total_cost} ETB)\n"
            f"የትኬት ቁጥሮች ({current_round})፦ {', '.join(created_tickets)}\n"
            f"ቀሪ ባላንስ፦ {remaining_bal} ETB"
        )
        if ref_owner_id:
            admin_msg += f"\nሪፈራል የጋበዘው፦ {ref_owner_id} ({REFERRAL_BONUS} ETB ተከፍሏል)"
        await context.bot.send_message(chat_id=ADMIN_ID, text=admin_msg)
    except Exception as e:
        logging.error(f"Admin Notify Error: {e}")

    return ConversationHandler.END


async def deposit_ticket_count_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    text = update.message.text.strip()
    if not text.isdigit() or int(text) < 1:
        await update.message.reply_text(INVALID_DATA_MSG)
        return DEPOSIT_TICKET_COUNT

    ticket_count = int(text)
    total_amount = ticket_count * TICKET_PRICE
    context.user_data["dep_ticket_count"] = ticket_count
    context.user_data["dep_amount"] = total_amount

    await update.message.reply_text(
        f"የመረጡት የትኬት ብዛት፦ {ticket_count} ትኬት\n"
        f"ጠቅላላ የሚከፍሉት መጠን ({ticket_count} × {TICKET_PRICE} ETB)፦ {total_amount} ETB\n\n"
        "እባክዎን የስልክ ቁጥርዎን ያስገቡ፦"
    )
    return DEPOSIT_PHONE


async def deposit_phone_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    phone_input = update.message.text.strip()
    if not is_valid_phone_number(phone_input):
        await update.message.reply_text(INVALID_DATA_MSG)
        return DEPOSIT_PHONE

    context.user_data["dep_phone"] = phone_input

    method = context.user_data.get("dep_method", "CBE")
    ticket_count = context.user_data.get("dep_ticket_count", 1)
    amount = context.user_data.get("dep_amount", TICKET_PRICE)

    if method == "CBE":
        payment_info = (
            f"የክፍያ መረጃ (ንግድ ባንክ / CBE)\n\n"
            f"የትኬት ብዛት፦ {ticket_count} ትኬት\n"
            f"ጠቅላላ መጠን፦ {amount} ETB\n"
            f"የአካውንት ቁጥር፦ {MY_CBE_ACC}\n"
            f"ስም፦ {MY_CBE_DISPLAY_NAME}"
        )
    else:
        payment_info = (
            f"የክፍያ መረጃ (ቴሌብር / Telebirr)\n\n"
            f"የትኬት ብዛት፦ {ticket_count} ትኬት\n"
            f"ጠቅላላ መጠን፦ {amount} ETB\n"
            f"ስልክ ቁጥር፦ {MY_TELEBIRR_ACC}\n"
            f"ስም፦ {MY_TELEBIRR_DISPLAY_NAME}"
        )

    await update.message.reply_text(
        f"{payment_info}\n\n"
        f"እባክዎን {amount} ETB ክፍያውን ፈጽመው የባንኩን/ቴሌብርን SMS ጽሁፍ ወይም ደረሰኝ (Photo) እዚህ ይላኩ፦"
    )
    return DEPOSIT_PROOF


async def deposit_proof_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    user_id = update.effective_user.id
    first_name = update.effective_user.first_name or "ተጠቃሚ"
    ensure_user_record(user_id, first_name)

    ticket_count = context.user_data.get("dep_ticket_count", 1)
    expected_amount = context.user_data.get(
        "dep_amount", ticket_count * TICKET_PRICE
    )
    method = context.user_data.get("dep_method", "CBE")
    phone = context.user_data.get("dep_phone")

    extracted_text = ""

    if update.message.photo:
        if not OCR_AVAILABLE:
            await update.message.reply_text(INVALID_DATA_MSG)
            return DEPOSIT_PROOF

        await update.message.reply_text("ደረሰኝዎ በመመርመር ላይ ነው...")
        photo_file = await update.message.photo[-1].get_file()
        photo_path = f"temp_{user_id}.jpg"
        await photo_file.download_to_drive(photo_path)

        try:
            image = Image.open(photo_path)
            extracted_text = pytesseract.image_to_string(image)
        except Exception:
            if os.path.exists(photo_path):
                os.remove(photo_path)
            await update.message.reply_text(INVALID_DATA_MSG)
            return DEPOSIT_PROOF

        if os.path.exists(photo_path):
            os.remove(photo_path)
    elif update.message.text:
        extracted_text = update.message.text.strip()
        if not extracted_text:
            await update.message.reply_text(INVALID_DATA_MSG)
            return DEPOSIT_PROOF
    else:
        await update.message.reply_text(INVALID_DATA_MSG)
        return DEPOSIT_PROOF

    is_valid, msg = verify_receipt_text(extracted_text, expected_amount, method)

    if not is_valid:
        await update.message.reply_text(msg)
        return DEPOSIT_PROOF

    users_db[user_id]["phone"] = phone

    current_round = database_root.get("current_round", "round_1")
    created_tickets = add_tickets_to_user(user_id, current_round, ticket_count)
    ref_owner_id = await process_referral_reward(user_id, context)

    save_db()

    my_ref_code = users_db[user_id]["ref_code"]
    tickets_bullet_list = "\n".join(f"• {t}" for t in created_tickets)
    total_round_tickets = len(
        get_round_tickets_list(users_db[user_id], current_round)
    )

    await update.message.reply_text(
        f"ክፍያዎ ({expected_amount} ETB) ተረጋግጦ ትኬትዎ ተቆርጧል!\n\n"
        f"አሁን የቆረጡት ትኬት ብዛት፦ {ticket_count}\n"
        f"የትኬት ቁጥሮች ({current_round})፦\n{tickets_bullet_list}\n\n"
        f"በዚህ ዙር አጠቃላይ የትኬት ብዛትዎ፦ {total_round_tickets}\n"
        f"የእርስዎ ሪፈራል ኮድ፦ {my_ref_code}\n\n"
        f"መልካም እድል!",
        reply_markup=get_main_keyboard(),
    )

    try:
        admin_msg = (
            f"አዲስ ትኬት ተቆርጧል!\n\n"
            f"ተጠቃሚ ID፦ {user_id}\n"
            f"ስልክ፦ {phone}\n"
            f"የተከፈለ መጠን፦ {expected_amount} ETB ({ticket_count} ትኬት)\n"
            f"የእጣ ቁጥሮች ({current_round})፦ {', '.join(created_tickets)}"
        )
        if ref_owner_id:
            admin_msg += f"\nሪፈራል የጋበዘው፦ {ref_owner_id} ({REFERRAL_BONUS} ETB ተከፍሏል)"

        await context.bot.send_message(chat_id=ADMIN_ID, text=admin_msg)

        with open(DB_FILE, "rb") as doc:
            await context.bot.send_document(
                chat_id=ADMIN_ID,
                document=doc,
                caption=f"ባክአፕ ({ticket_count} አዲስ ትኬት)",
            )
    except Exception as e:
        logging.error(f"Admin Notify Error: {e}")

    return ConversationHandler.END


# -------------------------------------------------------------
# 🔄 P2P TRANSFER FLOW
# -------------------------------------------------------------
async def start_transfer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "እባክዎን ገንዘብ የሚልኩለትን ሰው የቴሌግራም ID ያስገቡ፦"
    )
    return TRANSFER_TARGET_ID


async def transfer_target_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    text = update.message.text.strip()
    if not text.isdigit():
        await update.message.reply_text(INVALID_DATA_MSG)
        return TRANSFER_TARGET_ID

    target_id = int(text)
    if target_id not in users_db or target_id == update.effective_user.id:
        await update.message.reply_text(INVALID_DATA_MSG)
        return TRANSFER_TARGET_ID

    context.user_data["transfer_target"] = target_id
    await update.message.reply_text("ማስተላለፍ የሚፈልጉትን የብር መጠን ያስገቡ፦")
    return TRANSFER_AMOUNT


async def transfer_amount_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    text = update.message.text.strip()
    if not text.isdigit() or int(text) < 1:
        await update.message.reply_text(INVALID_DATA_MSG)
        return TRANSFER_AMOUNT

    amount = int(text)
    user_id = update.effective_user.id
    current_bal = users_db[user_id].get("wallet_balance", 0)

    if amount > current_bal:
        await update.message.reply_text(INVALID_DATA_MSG)
        return TRANSFER_AMOUNT

    context.user_data["transfer_amount"] = amount
    await update.message.reply_text(
        "ሂደቱን ለማረጋገጥ የሚስጥር ቁጥርዎን (PIN) ያስገቡ፦"
    )
    return TRANSFER_PIN


async def transfer_pin_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    user_id = update.effective_user.id
    text = update.message.text.strip()
    correct_pin = users_db[user_id].get("pin")

    if text != correct_pin:
        await update.message.reply_text(INVALID_DATA_MSG)
        return TRANSFER_PIN

    target_id = context.user_data["transfer_target"]
    amount = context.user_data["transfer_amount"]

    users_db[user_id]["wallet_balance"] -= amount
    users_db[target_id]["wallet_balance"] += amount
    save_db()

    await update.message.reply_text(
        f"ገንዘብ በትክክል ተላክቷል!\n\n"
        f"የተላከው መጠን፦ {amount} ETB\n"
        f"የተቀባይ ID፦ {target_id}\n"
        f"ቀሪ ባላንስዎ፦ {users_db[user_id]['wallet_balance']} ETB",
        reply_markup=get_main_keyboard(),
    )

    try:
        await context.bot.send_message(
            chat_id=target_id,
            text=f"ገንዘብ ገቢ ሆኖልዎታል!\n\n"
            f"የተላከዉ መጠን፦ {amount} ETB\n"
            f"የላኪ ID፦ {user_id}\n"
            f"አጠቃላይ ባላንስዎ፦ {users_db[target_id]['wallet_balance']} ETB",
        )
    except Exception:
        pass

    return ConversationHandler.END


# -------------------------------------------------------------
# 💸 WITHDRAWAL FLOW
# -------------------------------------------------------------
async def start_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton("ንግድ ባንክ (CBE)", callback_data="with_CBE")],
        [InlineKeyboardButton("ቴሌብር (Telebirr)", callback_data="with_Telebirr")],
    ]
    await update.message.reply_text(
        "ገንዘብ ማውጣት የሚፈልጉበትን መንገድ ይምረጡ፦",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return WITHDRAW_METHOD


async def withdraw_method_selected(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()
    method = query.data.replace("with_", "")
    context.user_data["withdraw_method"] = method

    await query.edit_message_text(
        f"የመረጡት መንገድ፦ {method}\n\nእባክዎን የአካውንት ቁጥር እና የአካውንቱን ባለቤት ሙሉ ስም ያስገቡ፦"
    )
    return WITHDRAW_ACCOUNT_INFO


async def withdraw_account_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    acc_info = update.message.text.strip()
    if len(acc_info) < 4:
        await update.message.reply_text(INVALID_DATA_MSG)
        return WITHDRAW_ACCOUNT_INFO

    context.user_data["withdraw_acc_info"] = acc_info
    await update.message.reply_text("ማውጣት የሚፈልጉትን የብር መጠን ያስገቡ፦")
    return WITHDRAW_AMOUNT


async def withdraw_amount_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    text = update.message.text.strip()
    if not text.isdigit() or int(text) < 1:
        await update.message.reply_text(INVALID_DATA_MSG)
        return WITHDRAW_AMOUNT

    amount = int(text)
    user_id = update.effective_user.id
    current_bal = users_db[user_id].get("wallet_balance", 0)

    if amount > current_bal:
        await update.message.reply_text(INVALID_DATA_MSG)
        return WITHDRAW_AMOUNT

    context.user_data["withdraw_amount"] = amount
    await update.message.reply_text(
        "ሂደቱን ለማረጋገጥ የሚስጥር ቁጥርዎን (PIN) ያስገቡ፦"
    )
    return WITHDRAW_PIN


async def withdraw_pin_received(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    user_id = update.effective_user.id
    text = update.message.text.strip()
    correct_pin = users_db[user_id].get("pin")

    if text != correct_pin:
        await update.message.reply_text(INVALID_DATA_MSG)
        return WITHDRAW_PIN

    amount = context.user_data["withdraw_amount"]
    method = context.user_data["withdraw_method"]
    acc_info = context.user_data["withdraw_acc_info"]

    users_db[user_id]["wallet_balance"] -= amount
    save_db()

    remaining_bal = users_db[user_id]["wallet_balance"]

    await update.message.reply_text(
        f"የገንዘብ ማውጣት ጥያቄዎ ለአድሚን ተልኳል!\n\n"
        f"የተጠየቀው መጠን፦ {amount} ETB\n"
        f"መንገድ፦ {method}\n"
        f"በዋሌትዎ የቀረ ብር፦ {remaining_bal} ETB",
        reply_markup=get_main_keyboard(),
    )

    try:
        admin_msg = (
            f"አዲስ የገንዘብ ማውጣት ጥያቄ!\n\n"
            f"ተጠቃሚ ID፦ {user_id}\n"
            f"መጠን፦ {amount} ETB\n"
            f"መንገድ፦ {method}\n"
            f"የአካውንት መረጃ፦ {acc_info}\n"
            f"የተጠቃሚው ቀሪ ባላንስ፦ {remaining_bal} ETB"
        )
        await context.bot.send_message(chat_id=ADMIN_ID, text=admin_msg)
    except Exception as e:
        logging.error(f"Withdraw Admin Notify Error: {e}")

    return ConversationHandler.END


# -------------------------------------------------------------
# 📢 AUTOMATIC CHANNEL POSTS
# -------------------------------------------------------------
async def post_channel_updates(context: ContextTypes.DEFAULT_TYPE):
    top_referrers = []
    ticket_buyers = []
    current_round = database_root.get("current_round", "round_1")

    for uid, udata in users_db.items():
        name = udata.get("first_name", "ተጠቃሚ")
        ref_cnt = udata.get("referred_count", 0)
        earned = ref_cnt * REFERRAL_BONUS
        if ref_cnt > 0:
            top_referrers.append(
                f"• {name} ➡️ {ref_cnt} ሰው ያስቆረጠ ({earned} ETB የሰራ)"
            )

        t_count = len(get_round_tickets_list(udata, current_round))
        if t_count > 0:
            ticket_buyers.append(f"• {name} (የቲኬት ብዛት፦ {t_count})")

    messages = [
        (
            f"የ Hidase Digital Lottery ወቅታዊ መረጃ!\n\n"
            + (
                "በሪፈራል ብዙ የሰሩ ተጠቃሚዎች፦\n"
                + "\n".join(top_referrers[:5])
                + "\n\n"
                if top_referrers
                else ""
            )
            + (
                f"ትኬት የወጣላቸው ተጠቃሚዎች ስም ዝርዝር ({current_round})፦\n"
                + "\n".join(ticket_buyers[:10])
                + "\n\n"
                if ticket_buyers
                else ""
            )
            + f"እርስዎም ትኬት በመቁረጥ የሪፈራል ሊንክዎን በማጋራት በ 1 ሰው {REFERRAL_BONUS} ETB መስራት ይችላሉ!\n"
            "የሎተሪ አወጣጥ ሂደቱ በቅርቡ በቻናላችን ላይቭ (Live) ይተላለፋል!"
        ),
        (
            "አጓጊ የሎተሪ ሽልማት!\n\n"
            "የመጀመሪያ ዙር ዋና ሽልማት፦ Core i7 11th Generation Laptop!\n\n"
            "አሁኑኑ ቦቱን በመጠቀም የሎተሪ ትኬትዎን ይቁረጡና የዕድሉ ባለቤት ይሁኑ!"
        ),
        (
            "ያለ ምንም ካፒታል በሪፈራል ብቻ ብር መስራት ይፈልጋሉ?\n\n"
            "1️⃣ ቦቱን ይክፈቱ እና የሪፈራል ሊንክዎን ይውሰዱ።\n"
            "2️⃣ ለጓደኞችዎ እና በየግሩፑ ያጋሩ።\n"
            f"3️⃣ በሊንክዎ ገብቶ እያንዳንዱ ሰው ትኬት ሲቆርጥ {REFERRAL_BONUS} ETB ወደ ዋሌትዎ ገቢ ይሆናል!\n\n"
            "ይፍጠኑ! አሁኑኑ ማጋራት ይጀምሩ!"
        ),
    ]

    selected_msg = random.choice(messages)

    try:
        await context.bot.send_message(
            chat_id=CHANNEL_USERNAME, text=selected_msg
        )
        logging.info("በአውቶማቲክ መልዕክት ወደ ቻናሉ ተልኳል!")
    except Exception as e:
        logging.error(f"Channel Broadcast Error: {e}")


# -------------------------------------------------------------
# 🎲 LOTTERY DRAWING & ADMIN COMMANDS
# -------------------------------------------------------------
async def draw_winner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    current_round = database_root.get("current_round", "round_1")
    all_tickets = []

    for uid, udata in users_db.items():
        round_tickets = get_round_tickets_list(udata, current_round)
        for tkt in round_tickets:
            all_tickets.append(
                (
                    uid,
                    udata.get("first_name", "ተጠቃሚ"),
                    udata.get("phone", "የለም"),
                    tkt,
                )
            )

    if not all_tickets:
        await update.message.reply_text(
            f"አሁኑ ዙር ({current_round}) እስካሁን የተቆረጠ ትኬት የለም!"
        )
        return

    winner_uid, winner_name, winner_phone, winning_ticket = random.choice(
        all_tickets
    )

    msg = (
        f"የሎተሪ አሸናፊው ተለይቷል! ({current_round})\n\n"
        f"የአሸናፊው ትኬት ቁጥር፦ {winning_ticket}\n"
        f"የአሸናፊው ስም፦ {winner_name}\n"
        f"የአሸናፊው Telegram ID፦ {winner_uid}\n"
        f"ስልክ ቁጥር፦ {winner_phone}\n\n"
        f"እንኳን ደስ አለዎት!"
    )

    await update.message.reply_text(msg)

    try:
        channel_msg = (
            f"የዛሬው ዙር አሸናፊ ተለይቷል! ({current_round})\n\n"
            f"አሸናፊ ትኬት፦ {winning_ticket}\n"
            f"አሸናፊ፦ {winner_name}\n\n"
            f"ቀጣዩ አሸናፊ እርስዎ ሊሆኑ ይችላሉ! አዲሱ ዙር ተከፍቷል!"
        )
        await context.bot.send_message(
            chat_id=CHANNEL_USERNAME, text=channel_msg
        )
    except Exception as e:
        logging.error(f"Winner Broadcast Error: {e}")

    database_root["history"].append(
        {
            "round_name": current_round,
            "winner_ticket": winning_ticket,
            "winner_id": winner_uid,
        }
    )

    round_num = int(current_round.replace("round_", "")) + 1
    database_root["current_round"] = f"round_{round_num}"
    save_db()

    await update.message.reply_text(
        f"አዲስ ዙር ({database_root['current_round']}) ተጀምሯል! የቀድሞዎቹ ትኬቶች ተዘግተዋል አዲሶቹ ተጠቃሚዎች መሳተፍ ይችላሉ።"
    )


async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    current_round = database_root.get("current_round", "round_1")
    total_tickets = 0
    for udata in users_db.values():
        total_tickets += len(get_round_tickets_list(udata, current_round))

    total_users = len(users_db)

    msg = (
        f"የሲስተም አጠቃላይ መረጃ\n\n"
        f"አሁን ያለበት ዙር፦ {current_round}\n"
        f"አጠቃላይ ተጠቃሚዎች፦ {total_users}\n"
        f"በዚህ ዙር የተቆረጡ ትኬቶች፦ {total_tickets}\n"
    )
    await update.message.reply_text(msg)


async def get_backup_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    if os.path.exists(DB_FILE):
        with open(DB_FILE, "rb") as doc:
            await update.message.reply_document(
                document=doc, caption="አሁን ያለው የደንበኞች መረጃ (Backup)"
            )
    else:
        await update.message.reply_text("ምንም የዳታቤዝ ፋይል አልተገኘም።")


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    return ConversationHandler.END


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logging.error(f"Exception while handling an update: {context.error}")


# -------------------------------------------------------------
# MAIN APP SETUP
# -------------------------------------------------------------
def main():
    if not BOT_TOKEN:
        logging.error("BOT_TOKEN አልተዘጋጀም!")
        return

    server_thread = threading.Thread(target=run_web_server, daemon=True)
    server_thread.start()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_error_handler(error_handler)

    if app.job_queue:
        app.job_queue.run_repeating(
            post_channel_updates, interval=10800, first=10
        )
        app.job_queue.run_repeating(
            backup_database_to_admin, interval=21600, first=60
        )

    menu_button_filter = filters.Regex(
        "^(.*ትኬት ይቁረጡ.*|.*ገንዘብ ያውጡ.*|.*ገንዘብ ይላኩ.*|.*የሽልማት ዝርዝር.*|.*የኔ ዋሌት.*)$"
    )

    ticket_conv = ConversationHandler(
        entry_points=[
            MessageHandler(
                filters.Regex(".*ትኬት ይቁረጡ.*"), start_buy_ticket
            )
        ],
        states={
            DEPOSIT_METHOD: [
                CallbackQueryHandler(deposit_method_selected, pattern="^dep_")
            ],
            WALLET_TICKET_COUNT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    wallet_ticket_count_received,
                )
            ],
            DEPOSIT_TICKET_COUNT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    deposit_ticket_count_received,
                )
            ],
            DEPOSIT_PHONE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    deposit_phone_received,
                )
            ],
            DEPOSIT_PROOF: [
                MessageHandler(
                    (filters.TEXT | filters.PHOTO)
                    & ~filters.COMMAND
                    & ~menu_button_filter,
                    deposit_proof_received,
                )
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            MessageHandler(menu_button_filter, cancel),
        ],
        per_user=True,
    )

    transfer_conv = ConversationHandler(
        entry_points=[
            MessageHandler(filters.Regex(".*ገንዘብ ይላኩ.*"), start_transfer)
        ],
        states={
            TRANSFER_TARGET_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    transfer_target_received,
                )
            ],
            TRANSFER_AMOUNT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    transfer_amount_received,
                )
            ],
            TRANSFER_PIN: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    transfer_pin_received,
                )
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            MessageHandler(menu_button_filter, cancel),
        ],
        per_user=True,
    )

    withdraw_conv = ConversationHandler(
        entry_points=[
            MessageHandler(filters.Regex(".*ገንዘብ ያውጡ.*"), start_withdraw)
        ],
        states={
            WITHDRAW_METHOD: [
                CallbackQueryHandler(withdraw_method_selected, pattern="^with_")
            ],
            WITHDRAW_ACCOUNT_INFO: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    withdraw_account_received,
                )
            ],
            WITHDRAW_AMOUNT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    withdraw_amount_received,
                )
            ],
            WITHDRAW_PIN: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
                    withdraw_pin_received,
                )
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            MessageHandler(menu_button_filter, cancel),
        ],
        per_user=True,
    )

    app.add_handler(ticket_conv)
    app.add_handler(transfer_conv)
    app.add_handler(withdraw_conv)

    app.add_handler(
        MessageHandler(filters.Regex(".*የሽልማት ዝርዝር.*"), show_rewards)
    )
    app.add_handler(
        MessageHandler(filters.Regex(".*የኔ ዋሌት.*"), show_wallet)
    )
    app.add_handler(CommandHandler("start", start))

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & ~menu_button_filter,
            general_text_handler,
        )
    )

    app.add_handler(CommandHandler("stats", admin_stats))
    app.add_handler(CommandHandler("backup", get_backup_now))
    app.add_handler(CommandHandler("draw", draw_winner))

    logging.info("ቦቱ መስራት ጀምሯል...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
