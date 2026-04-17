import os

# Токен бота от @BotFather
# На Railway/Render лучше задать через переменную окружения BOT_TOKEN
BOT_TOKEN = os.getenv("BOT_TOKEN", "ВАШ_ТОКЕН_ЗДЕСЬ")

# Часовой пояс (Москва)
TIMEZONE = "Europe/Moscow"

# Суперадмины бота — имеют права из любого чата (включая личку)
# Передавайте через Railway Environment Variable (через запятую) или укажите ниже.
_env_admins = os.getenv("SUPERADMIN_IDS", "")
if _env_admins:
    SUPERADMIN_IDS = [int(x.strip()) for x in _env_admins.split(",") if x.strip().isdigit()]
else:
    SUPERADMIN_IDS = [
        1286698158,   # ← замени на свой ID
    ]
