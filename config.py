import os
import sys
from dotenv import load_dotenv

load_dotenv()

# Токены берутся только из файла .env (или из переменных окружения на хостинге).
# Никогда не вписывайте их прямо в код: репозиторий открытый.
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
MOYSKLAD_TOKEN = os.environ.get("MOYSKLAD_TOKEN", "").strip()

missing = [name for name, val in (("BOT_TOKEN", BOT_TOKEN), ("MOYSKLAD_TOKEN", MOYSKLAD_TOKEN)) if not val]
if missing:
    sys.exit("Не заданы " + ", ".join(missing) + ". Скопируйте .env.example в .env и впишите токены.")

def _ids(name, default=""):
    return {int(x) for x in os.environ.get(name, default).split(",") if x.strip()}

RESPONSIBLE = _ids("RESPONSIBLE_IDS", "621930495")
ALLOWED = _ids("ALLOWED_IDS")

DB_PATH = os.environ.get("DB_PATH", "bot.db")
LOW_STOCK_THRESHOLD = float(os.environ.get("LOW_STOCK_THRESHOLD", 5))
CHECK_INTERVAL_SECONDS = int(os.environ.get("CHECK_INTERVAL_SECONDS", 300))
# Порт веб-проверки нужен только на хостинге вроде Render. На своём компьютере оставьте пустым.
PORT = os.environ.get("PORT", "").strip()
