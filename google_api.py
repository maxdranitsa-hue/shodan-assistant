"""Google Calendar, Gmail, Contacts and Drive for the agent.

Everything returns plain dicts/lists so the model sees real data
(ids, exact times, attendees), not pre-formatted text.
"""
import base64
import io
import logging
import mimetypes
import os
import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parseaddr

import pytz
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from auth import get_credentials
from config import TIMEZONE

logger = logging.getLogger(__name__)

TZ = pytz.timezone(TIMEZONE)
_LINK_RE = re.compile(r"https://\S+")


def _service(name: str, version: str):
    return build(name, version, credentials=get_credentials(), cache_discovery=False)


def parse_local(value: str) -> datetime:
    """'2026-10-21T15:00' / '2026-10-21 15:00' / with offset → aware datetime."""
    dt = datetime.fromisoformat(value.strip().replace(" ", "T"))
    return TZ.localize(dt) if dt.tzinfo is None else dt.astimezone(TZ)


def _fmt(dt: datetime) -> str:
    return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------


class Calendar:
    def __init__(self):
        self.svc = _service("calendar", "v3")

    @staticmethod
    def compact(e: dict) -> dict:
        start, end = e.get("start", {}), e.get("end", {})
        all_day = "date" in start
        text = f"{e.get('location', '')} {e.get('description', '')}"
        links = _LINK_RE.findall(text)
        if e.get("hangoutLink"):
            links.append(e["hangoutLink"])
        out = {
            "id": e["id"],
            "title": e.get("summary", "(без названия)"),
            "start": start.get("date") if all_day else _fmt(parse_local(start["dateTime"])),
            "end": end.get("date") if all_day else _fmt(parse_local(end["dateTime"])),
        }
        if all_day:
            out["all_day"] = True
        if e.get("location"):
            out["location"] = e["location"]
        if e.get("description"):
            out["description"] = e["description"][:400]
        if links:
            out["links"] = list(dict.fromkeys(links))[:3]
        if e.get("attendees"):
            out["attendees"] = [
                {"email": a.get("email"), "status": a.get("responseStatus")}
                for a in e["attendees"] if not a.get("self")
            ]
        if e.get("transparency") == "transparent":
            out["busy"] = False
        return out

    def list(self, date_from: str, date_to: str = "", query: str = "") -> list:
        start = parse_local(date_from if "T" in date_from or " " in date_from else f"{date_from}T00:00")
        if date_to:
            end = parse_local(date_to if "T" in date_to or " " in date_to else f"{date_to}T23:59")
        else:
            end = start.replace(hour=23, minute=59)
        kwargs = dict(
            calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(),
            singleEvents=True, orderBy="startTime", maxResults=100,
        )
        if query:
            kwargs["q"] = query
        items = self.svc.events().list(**kwargs).execute().get("items", [])
        return [self.compact(e) for e in items]

    def get(self, event_id: str) -> dict:
        return self.svc.events().get(calendarId="primary", eventId=event_id).execute()

    def busy_overlaps(self, start: str, end: str, ignore_id: str = "") -> list:
        """Timed, busy, not declined events overlapping [start, end)."""
        items = self.svc.events().list(
            calendarId="primary", timeMin=parse_local(start).isoformat(),
            timeMax=parse_local(end).isoformat(), singleEvents=True, orderBy="startTime",
        ).execute().get("items", [])
        out = []
        for e in items:
            if e["id"] == ignore_id or "dateTime" not in e.get("start", {}):
                continue
            if e.get("transparency") == "transparent":
                continue
            me = [a for a in e.get("attendees", []) if a.get("self")]
            if me and me[0].get("responseStatus") == "declined":
                continue
            out.append(self.compact(e))
        return out

    @staticmethod
    def _time_field(value: str, all_day: bool) -> dict:
        if all_day:
            return {"date": value[:10]}
        return {"dateTime": parse_local(value).isoformat(), "timeZone": TIMEZONE}

    def create(self, title: str, start: str, end: str, all_day: bool = False,
               description: str = "", location: str = "", guests=None) -> dict:
        body = {
            "summary": title,
            "start": self._time_field(start, all_day),
            "end": self._time_field(end, all_day),
        }
        if description:
            body["description"] = description
        if location:
            body["location"] = location
        if guests:
            body["attendees"] = [{"email": g} for g in guests]
        e = self.svc.events().insert(
            calendarId="primary", body=body, sendUpdates="all" if guests else "none",
        ).execute()
        logger.info("Event created id=%s", e["id"])
        return self.compact(e)

    def update(self, event_id: str, changes: dict, add_guests=None) -> dict:
        e = self.get(event_id)
        all_day = "date" in e.get("start", {})
        for key in ("summary", "description", "location"):
            if key in changes:
                e[key] = changes[key]
        if "start" in changes:
            e["start"] = self._time_field(changes["start"], all_day)
        if "end" in changes:
            e["end"] = self._time_field(changes["end"], all_day)
        notify = False
        if add_guests:
            have = {a.get("email", "").lower() for a in e.get("attendees", [])}
            new = [g for g in add_guests if g.lower() not in have]
            e["attendees"] = e.get("attendees", []) + [{"email": g} for g in new]
            notify = bool(new)
        if e.get("attendees") and any(k in changes for k in ("start", "end", "location")):
            notify = True
        e = self.svc.events().update(
            calendarId="primary", eventId=event_id, body=e,
            sendUpdates="all" if notify else "none",
        ).execute()
        logger.info("Event updated id=%s", event_id)
        return self.compact(e)

    def delete(self, event_id: str) -> dict:
        e = self.get(event_id)
        self.svc.events().delete(
            calendarId="primary", eventId=event_id,
            sendUpdates="all" if e.get("attendees") else "none",
        ).execute()
        logger.info("Event deleted id=%s", event_id)
        return self.compact(e)


# ---------------------------------------------------------------------------
# Gmail
# ---------------------------------------------------------------------------


def _header(msg: dict, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _body_text(payload: dict) -> str:
    mime = payload.get("mimeType", "")
    data = payload.get("body", {}).get("data", "")
    if mime == "text/plain" and data:
        return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
    if mime.startswith("multipart/"):
        parts = payload.get("parts", [])
        for part in parts:  # prefer text/plain
            if part.get("mimeType") == "text/plain" or part.get("mimeType", "").startswith("multipart/"):
                text = _body_text(part)
                if text:
                    return text
        for part in parts:
            text = _body_text(part)
            if text:
                return text
    if mime == "text/html" and data:
        html = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
        html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
        text = re.sub(r"<[^>]+>", " ", html)
        text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
        return re.sub(r"[ \t]+", " ", text)
    return ""


def _parts(payload: dict) -> list:
    if payload.get("mimeType", "").startswith("multipart/"):
        out = []
        for p in payload.get("parts", []):
            out.extend(_parts(p))
        return out
    return [payload]


TEXT_EXT = (".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".log", ".yaml", ".yml", ".ini", ".vcf", ".ics")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif")


def _pdf_text(data: bytes) -> str:
    import PyPDF2
    return "\n".join(p.extract_text() or "" for p in PyPDF2.PdfReader(io.BytesIO(data)).pages)


def _image_text(data: bytes) -> str:
    import pytesseract
    from PIL import Image
    try:
        from pillow_heif import register_heif_opener  # iPhone photos
        register_heif_opener()
    except ImportError:
        pass
    return pytesseract.image_to_string(Image.open(io.BytesIO(data)), lang="rus+eng")


def _docx_text(data: bytes) -> str:
    """Paragraphs and tables in document order (partner cards are usually one big table)."""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = docx.Document(io.BytesIO(data))
    out = []
    for el in d.element.body.iterchildren():
        if el.tag.endswith("}p"):
            out.append(Paragraph(el, d).text)
        elif el.tag.endswith("}tbl"):
            for row in Table(el, d).rows:
                cells = []
                for c in row.cells:
                    t = c.text.strip()
                    if t and (not cells or cells[-1] != t):  # merged cells repeat
                        cells.append(t)
                out.append(" | ".join(cells))
    return "\n".join(out)


def _xlsx_text(data: bytes) -> str:
    """Every sheet, rows as cells joined with |."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        out.append(f"[Лист «{ws.title}»]")
        for row in ws.iter_rows(values_only=True):
            cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
            if cells:
                out.append(" | ".join(cells))
    return "\n".join(out)


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", "replace")


def _eml_text(data: bytes) -> str:
    import email
    from email import policy
    m = email.message_from_bytes(data, policy=policy.default)
    head = "\n".join(f"{h}: {m[h]}" for h in ("From", "To", "Date", "Subject") if m[h])
    body = m.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body else ""
    files = [p.get_filename() for p in m.iter_attachments() if p.get_filename()]
    return "\n".join([head, re.sub(r"<[^>]+>", " ", text)] + ([f"Вложения: {', '.join(files)}"] if files else []))


def _iwork_text(data: bytes) -> str:
    """Pages / Numbers / Keynote: a zip with a preview inside."""
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    for n in ("QuickLook/Preview.pdf", "preview.pdf"):
        if n in names:
            return _pdf_text(z.read(n))
    for n in ("preview.jpg", "QuickLook/Thumbnail.jpg"):
        if n in names:
            return _image_text(z.read(n))
    return ""


def _zip_text(data: bytes, limit: int) -> str:
    """Archive: list of files and the text of each one this module can read."""
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(data))
    files = [i for i in z.infolist() if not i.is_dir() and not i.filename.startswith(("__MACOSX/", "."))][:30]
    out = ["Файлы в архиве: " + ", ".join(i.filename for i in files)]
    for i in files:
        if i.file_size <= 20_000_000:
            t = extract_text(z.read(i), i.filename, "", limit)
            if t:
                out.append(f"[{i.filename}]\n{t}")
    return "\n".join(out)


def extract_text(data: bytes, filename: str, mime: str = "", limit: int = 4000) -> str:
    """Text from PDF, DOCX, plain text, e-mail, Pages/Numbers/Keynote or an image (OCR).
    Empty string if not readable here: bot.py then asks Drive to convert (doc, xls, ppt, scanned pdf…)."""
    name = filename.lower()
    try:
        if mime == "application/pdf" or name.endswith(".pdf"):
            text = _pdf_text(data)
        elif name.endswith((".docx", ".docm", ".dotx")):
            text = _docx_text(data)
        elif name.endswith((".xlsx", ".xlsm")):
            text = _xlsx_text(data)
        elif name.endswith(".zip"):
            text = _zip_text(data, limit)
        elif name.endswith((".pages", ".numbers", ".key")):
            text = _iwork_text(data)
        elif name.endswith(".eml") or mime == "message/rfc822":
            text = _eml_text(data)
        elif name.endswith(TEXT_EXT) or mime.startswith("text/"):
            text = _decode(data)
            if name.endswith((".html", ".htm")) or mime == "text/html":
                text = re.sub(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", " ", text, flags=re.S | re.I)
        elif mime.startswith("image/") or name.endswith(IMAGE_EXT):
            text = _image_text(data)
        else:
            return ""
    except Exception as e:
        logger.warning("Text extraction failed for %s: %s", filename, e)
        return ""
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


class Gmail:
    def __init__(self):
        self.svc = _service("gmail", "v1")

    def search(self, query: str, max_results: int = 10) -> list:
        msgs = self.svc.users().messages().list(
            userId="me", q=query, maxResults=min(max_results, 20),
        ).execute().get("messages", [])
        out = []
        for m in msgs:
            msg = self.svc.users().messages().get(
                userId="me", id=m["id"], format="metadata",
                metadataHeaders=["From", "To", "Subject", "Date"],
            ).execute()
            out.append({
                "id": m["id"],
                "from": _header(msg, "From"),
                "subject": _header(msg, "Subject") or "(без темы)",
                "date": _header(msg, "Date"),
                "snippet": msg.get("snippet", "")[:200],
                "unread": "UNREAD" in msg.get("labelIds", []),
            })
        return out

    def read(self, message_id: str) -> dict:
        msg = self.svc.users().messages().get(userId="me", id=message_id, format="full").execute()
        body = _body_text(msg.get("payload", {})) or msg.get("snippet", "")
        body = re.sub(r"\n\s*\n+", "\n\n", body).strip()
        attachments = []
        for part in _parts(msg.get("payload", {})):
            fname, att_id = part.get("filename"), part.get("body", {}).get("attachmentId")
            if not fname or not att_id:
                continue
            item = {"name": fname, "type": part.get("mimeType", "")}
            try:
                raw = self.svc.users().messages().attachments().get(
                    userId="me", messageId=message_id, id=att_id).execute()
                text = extract_text(base64.urlsafe_b64decode(raw["data"] + "=="), fname, item["type"], 3000)
                if text:
                    item["text"] = text
            except Exception as e:
                logger.warning("Attachment %s: %s", fname, e)
            attachments.append(item)
        return {
            "id": message_id,
            "thread_id": msg.get("threadId"),
            "from": _header(msg, "From"),
            "to": _header(msg, "To"),
            "subject": _header(msg, "Subject") or "(без темы)",
            "date": _header(msg, "Date"),
            "body": body[:8000],
            "attachments": attachments,
        }

    def send(self, to: str, subject: str, body: str, reply_to_id: str = "") -> str:
        mime = MIMEText(body, "plain", "utf-8")
        payload = {}
        if reply_to_id:
            orig = self.svc.users().messages().get(
                userId="me", id=reply_to_id, format="metadata",
                metadataHeaders=["Message-ID", "Subject", "From", "Reply-To"],
            ).execute()
            mid = _header(orig, "Message-ID")
            if mid:
                mime["In-Reply-To"] = mid
                mime["References"] = mid
            payload["threadId"] = orig.get("threadId")
            if not to:
                to = _header(orig, "Reply-To") or _header(orig, "From")
            if not subject:
                s = _header(orig, "Subject")
                subject = s if s.lower().startswith("re:") else f"Re: {s}"
        mime["To"] = to
        mime["Subject"] = subject
        payload["raw"] = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        sent = self.svc.users().messages().send(userId="me", body=payload).execute()
        logger.info("Email sent id=%s", sent.get("id"))
        return parseaddr(to)[1] or to

    def send_files(self, to: str, subject: str, body: str, paths: list) -> str:
        """New letter with attachments (monthly documents for the accountant)."""
        mime = MIMEMultipart()
        mime.attach(MIMEText(body, "plain", "utf-8"))
        for path in paths:
            with open(path, "rb") as f:
                part = MIMEApplication(f.read(), _subtype="pdf")
            part.add_header("Content-Disposition", "attachment", filename=("utf-8", "", os.path.basename(path)))
            mime.attach(part)
        mime["To"] = to
        mime["Subject"] = subject
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        sent = self.svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        logger.info("Email with %d files sent id=%s", len(paths), sent.get("id"))
        return parseaddr(to)[1] or to


# ---------------------------------------------------------------------------
# Contacts and Drive
# ---------------------------------------------------------------------------


class Contacts:
    def __init__(self):
        self.svc = _service("people", "v1")
        self._cache: list = []
        self._loaded = None

    def _all(self) -> list:
        if self._loaded and datetime.now() - self._loaded < timedelta(minutes=30):
            return self._cache
        out, token = [], None
        while True:
            kwargs = {"resourceName": "people/me", "pageSize": 1000,
                      "personFields": "names,emailAddresses,phoneNumbers,organizations"}
            if token:
                kwargs["pageToken"] = token
            res = self.svc.people().connections().list(**kwargs).execute()
            for p in res.get("connections", []):
                names = p.get("names", [])
                if not names:
                    continue
                out.append({
                    "name": names[0].get("displayName", ""),
                    "emails": [e["value"] for e in p.get("emailAddresses", []) if e.get("value")],
                    "phones": [t["value"] for t in p.get("phoneNumbers", []) if t.get("value")],
                    "company": (p.get("organizations") or [{}])[0].get("name", ""),
                })
            token = res.get("nextPageToken")
            if not token:
                break
        self._cache, self._loaded = out, datetime.now()
        return out

    def search(self, query: str) -> list:
        q = query.lower().strip()
        words = q.split()
        scored = []
        for c in self._all():
            name = c["name"].lower()
            if all(w in name for w in words) or any(q in e.lower() for e in c["emails"]):
                score = 1.0
            else:
                # declined Russian names: "Наталье" ~ "Наталья"
                score = max([SequenceMatcher(None, q, name).ratio()] +
                            [SequenceMatcher(None, w, n).ratio() for w in words for n in name.split()])
            if score >= 0.75:
                scored.append((score, c))
        scored.sort(key=lambda x: -x[0])
        return [{k: v for k, v in c.items() if v} for _, c in scored[:8]]


class Drive:
    FOLDER = os.getenv("DRIVE_FILES_FOLDER", "Ассистент: файлы")

    def __init__(self):
        self.svc = _service("drive", "v3")
        self._folder = None

    def _folder_id(self) -> str:
        if not self._folder:
            self._folder = self.folder(self.FOLDER)
        return self._folder

    def folder(self, name: str, parent: str = "") -> str:
        """Id of the folder with this name (created if missing). Sees only folders the bot made."""
        safe = name.replace("\\", "\\\\").replace("'", "\\'")
        q = f"name='{safe}' and mimeType='application/vnd.google-apps.folder' and trashed=false"
        if parent:
            q += f" and '{parent}' in parents"
        files = self.svc.files().list(q=q, fields="files(id)").execute().get("files", [])
        if files:
            return files[0]["id"]
        body = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
        if parent:
            body["parents"] = [parent]
        return self.svc.files().create(body=body, fields="id").execute()["id"]

    def find(self, name: str, parent: str) -> str:
        """Id of a folder with this name inside parent, or ''."""
        safe = name.replace("\\", "\\\\").replace("'", "\\'")
        q = (f"name='{safe}' and mimeType='application/vnd.google-apps.folder' "
             f"and trashed=false and '{parent}' in parents")
        files = self.svc.files().list(q=q, fields="files(id)").execute().get("files", [])
        return files[0]["id"] if files else ""

    def children(self, parent: str) -> list:
        q = f"'{parent}' in parents and trashed=false"
        return self.svc.files().list(q=q, fields="files(id, name, mimeType)", pageSize=200).execute().get("files", [])

    def put(self, path: str, filename: str, folder_id: str) -> str:
        """Upload and return the file id."""
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        return self.svc.files().create(
            body={"name": filename, "parents": [folder_id]},
            media_body=MediaFileUpload(path, mimetype=mime), fields="id").execute()["id"]

    def parent(self, file_id: str) -> str:
        return (self.svc.files().get(fileId=file_id, fields="parents").execute().get("parents") or [""])[0]

    def name(self, file_id: str) -> str:
        return self.svc.files().get(fileId=file_id, fields="name").execute()["name"]

    def trash(self, file_id: str) -> None:
        self.svc.files().update(fileId=file_id, body={"trashed": True}).execute()

    def share_link(self, file_id: str) -> str:
        """Anyone with the link can view."""
        self.svc.permissions().create(fileId=file_id, body={"type": "anyone", "role": "reader"}).execute()
        return self.svc.files().get(fileId=file_id, fields="webViewLink").execute()["webViewLink"]

    def move(self, file_id: str, new_parent: str, old_parent: str) -> None:
        self.svc.files().update(fileId=file_id, addParents=new_parent, removeParents=old_parent,
                                fields="id").execute()

    # formats the Python libraries cannot read: Drive converts them (pdf and images: Google OCR for scans)
    OFFICE = {**dict.fromkeys((".doc", ".dot", ".docx", ".docm", ".dotx", ".rtf", ".odt", ".wps",
                                ".pdf", ".jpg", ".jpeg", ".png", ".gif"), "document"),
              **dict.fromkeys((".xls", ".xlsx", ".xlsm", ".xlt", ".xltx", ".ods"), "spreadsheet"),
              **dict.fromkeys((".ppt", ".pptx", ".pps", ".ppsx", ".pot", ".potx", ".odp"), "presentation")}

    def office_text(self, path: str, filename: str, limit: int = 4000) -> str:
        """Text of office files and scans: a temporary Google copy is exported and deleted. '' if not such a file."""
        kind = self.OFFICE.get(os.path.splitext(filename.lower())[1])
        if not kind:
            return ""
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        f = self.svc.files().create(
            body={"name": filename, "parents": [self._folder_id()],
                  "mimeType": f"application/vnd.google-apps.{kind}"},
            media_body=MediaFileUpload(path, mimetype=mime), fields="id").execute()
        try:
            if kind == "spreadsheet":  # back as xlsx: every sheet, not only the first one as in csv
                xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                text = _xlsx_text(self.svc.files().export(fileId=f["id"], mimeType=xlsx).execute())
            else:
                text = self.svc.files().export(fileId=f["id"], mimeType="text/plain").execute().decode("utf-8", "replace")
        finally:
            self.svc.files().delete(fileId=f["id"]).execute()
        text = re.sub(r"\n\s*\n+", "\n", text).strip()
        return text[:limit] + ("…" if len(text) > limit else "")

    def upload(self, path: str, filename: str, folder_id: str = "") -> str:
        """Upload privately (only the owner can open it) and return the link."""
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        f = self.svc.files().create(
            body={"name": filename, "parents": [folder_id or self._folder_id()]},
            media_body=MediaFileUpload(path, mimetype=mime), fields="id, webViewLink",
        ).execute()
        return f["webViewLink"]
