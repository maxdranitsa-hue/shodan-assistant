"""Google access. The bot only refreshes token.json; the first login is setup_google.py."""
import os

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from config import GOOGLE_TOKEN_FILE

SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/contacts.readonly",
]


def get_credentials() -> Credentials:
    if not os.path.exists(GOOGLE_TOKEN_FILE):
        raise RuntimeError(f"Нет {GOOGLE_TOKEN_FILE}: сначала запусти python setup_google.py")
    creds = Credentials.from_authorized_user_file(GOOGLE_TOKEN_FILE, SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            fd = os.open(GOOGLE_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(creds.to_json())
        else:
            raise RuntimeError("Вход в Google истёк: запусти python setup_google.py ещё раз")
    return creds
