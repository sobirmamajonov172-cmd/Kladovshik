import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.environ.get("BOT_TOKEN", "9287623025:AAEQaSZ9UffCaLn3YTPIvwHbK51749fH5Xg")
MOYSKLAD_TOKEN = os.environ.get("MOYSKLAD_TOKEN", "633b9c44cd732b4f192ea33080324c6dc4bbe219")

RESPONSIBLE = {int(x) for x in os.environ.get("RESPONSIBLE_IDS", "621930495").split(",") if x.strip()}
ALLOWED = {int(x) for x in os.environ.get("ALLOWED_IDS", "").split(",") if x.strip()}

DB_PATH = os.environ.get("DB_PATH", "bot.db")
LOW_STOCK_THRESHOLD = int(os.environ.get("LOW_STOCK_THRESHOLD", 5))
CHECK_INTERVAL_SECONDS = int(os.environ.get("CHECK_INTERVAL_SECONDS", 298))
