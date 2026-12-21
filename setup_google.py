"""One-time Google login. Run it on a computer with a browser:

    python setup_google.py

It opens Google, you allow access, and secrets/token.json appears.
If the bot runs on a server, copy secrets/token.json there into the same folder.
"""
import os

from google_auth_oauthlib.flow import InstalledAppFlow

from auth import SCOPES
from config import GOOGLE_CREDENTIALS_FILE, GOOGLE_TOKEN_FILE

if not os.path.exists(GOOGLE_CREDENTIALS_FILE):
    raise SystemExit(f"Нет {GOOGLE_CREDENTIALS_FILE}. Скачай OAuth-клиент (Desktop app) из Google Cloud, см. README.")
os.makedirs(os.path.dirname(GOOGLE_TOKEN_FILE), exist_ok=True)
flow = InstalledAppFlow.from_client_secrets_file(GOOGLE_CREDENTIALS_FILE, SCOPES)
creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
fd = os.open(GOOGLE_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write(creds.to_json())
print(f"Готово: {GOOGLE_TOKEN_FILE}")
