"""All settings come from .env (see .env.example). Nothing personal is stored in the code."""
import os

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _path(value: str) -> str:
    return value if os.path.isabs(value) else os.path.join(BASE_DIR, value)


# Who the assistant works for
ASSISTANT_NAME = os.getenv("ASSISTANT_NAME", "Шодан")
OWNER_NAME = os.getenv("OWNER_NAME", "Владелец")
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")

# Telegram
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
ALLOWED_USER_IDS: set[int] = {
    int(i.strip()) for i in os.getenv("ALLOWED_USER_IDS", "").split(",") if i.strip()
}
# Where «пришли в личку» goes; empty = the same chat
PERSONAL_CHAT_ID = int(os.getenv("PERSONAL_CHAT_ID") or 0)

# The brain: claude (Claude subscription) or codex (ChatGPT subscription)
AGENT_RUNTIME = os.getenv("AGENT_RUNTIME", "claude").strip().lower()
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "opus")
CODEX_MODEL = os.getenv("CODEX_MODEL", "")  # empty = Codex default model

# Voice messages
DEEPGRAM_API_KEY = os.getenv("DEEPGRAM_API_KEY")

# Google: credentials.json from Google Cloud, token.json from setup_google.py
GOOGLE_CREDENTIALS_FILE = _path(os.getenv("GOOGLE_CREDENTIALS_FILE", "secrets/credentials.json"))
GOOGLE_TOKEN_FILE = _path(os.getenv("GOOGLE_TOKEN_FILE", "secrets/token.json"))

# Bot state: day history, notebook, contracts journal
DATA_DIR = _path(os.getenv("DATA_DIR", "data"))
os.makedirs(DATA_DIR, exist_ok=True)

# Zoom Server-to-Server OAuth app (optional)
ZOOM_ACCOUNT_ID = os.getenv("ZOOM_ACCOUNT_ID")
ZOOM_CLIENT_ID = os.getenv("ZOOM_CLIENT_ID")
ZOOM_CLIENT_SECRET = os.getenv("ZOOM_CLIENT_SECRET")

# Contracts: company card by INN (optional)
DADATA_API_KEY = os.getenv("DADATA_API_KEY")
SETTINGS_DIR = _path(os.getenv("SETTINGS_DIR", "settings"))
