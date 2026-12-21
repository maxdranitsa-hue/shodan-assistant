"""Contracts, invoices and acts for the owner's services.

Turned on by settings/seller.json (requisites) and settings/services.json (price list).
Code owns everything that must not drift: the number (ДДММГГ-N, unique per day),
the PDF, the Drive folder «Договоры и счета / 2026-10 Октябрь / <client>» and the journal.
"""
import json
import logging
import os
import threading
from datetime import date, datetime

import httpx

from config import DADATA_API_KEY, DATA_DIR
from contracts import render as R
from google_api import TZ

logger = logging.getLogger(__name__)

JOURNAL = os.path.join(DATA_DIR, "contracts.json")
ARCHIVE = os.path.join(DATA_DIR, "contracts")
DRIVE_ROOT = "Договоры и счета"
MONTHS = ["Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль",
          "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"]
SELLER_FIELDS = {"org": ["full", "short", "inn", "kpp", "ogrn", "signer_line", "signer_post", "signer_sign"],
                 "ip": ["full", "short", "inn", "ogrnip", "signer_sign"]}
BANK_FIELDS = ["account", "bank", "bic", "corr"]

_lock = threading.Lock()
seller, services = R.seller, R.services


def enabled() -> bool:
    return bool(R.seller())


def seller_problem() -> str:
    """Empty string if settings/seller.json is complete."""
    s = R.seller()
    need = SELLER_FIELDS.get(s.get("type"))
    if need is None:
        return "settings/seller.json: type должен быть ip или org"
    missing = [k for k in need + BANK_FIELDS if not str(s.get(k, "")).strip()]
    return f"settings/seller.json: не заполнено {', '.join(missing)}" if missing else ""


def _read(path: str, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _write(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Company card by INN
# ---------------------------------------------------------------------------


def company_lookup(inn: str) -> dict:
    if not DADATA_API_KEY:
        return {"error": "Справочник по ИНН не подключён (нет DADATA_API_KEY): возьми реквизиты из присланного"}
    r = httpx.post(
        "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party",
        headers={"Authorization": f"Token {DADATA_API_KEY}"},
        json={"query": inn.strip(), "branch_type": "MAIN"}, timeout=15,
    )
    r.raise_for_status()
    found = r.json().get("suggestions", [])
    if not found:
        return {"found": False}
    s = found[0]
    d = s["data"]
    name = d.get("name") or {}
    mgmt = d.get("management") or {}
    return {
        "found": True,
        "type": "ip" if d.get("type") == "INDIVIDUAL" else "org",
        "full": name.get("full_with_opf"),
        "short": name.get("short_with_opf") or s.get("value"),
        "inn": d.get("inn"),
        "kpp": d.get("kpp"),
        "ogrn": d.get("ogrn"),
        "address": (d.get("address") or {}).get("value"),
        "director": mgmt.get("name"),
        "director_post": mgmt.get("post"),
        "status": (d.get("state") or {}).get("status"),
    }


# ---------------------------------------------------------------------------
# Contract + invoice
# ---------------------------------------------------------------------------


def check(data: dict) -> str:
    """Empty string if the data is enough for a contract, otherwise what is missing."""
    problem = seller_problem()
    if problem:
        return problem + ". Пусть владелец допишет файл, бот это не исправит."
    svc = R.services()
    code = data.get("service")
    if code != "custom" and code not in svc:
        return f"service: один из {', '.join(list(svc) + ['custom'])}"
    if not (data.get("title") or svc.get(code, {}).get("title")):
        return "title: название услуги"
    if not int(data.get("price") or svc.get(code, {}).get("price") or 0):
        return "price: цена за единицу"
    if not str(data.get("period_text", "")).strip():
        return "period_text: срок оказания услуг"
    c = data.get("client") or {}
    need = {"org": ["full", "short", "inn", "ogrn", "signer_line", "signer_sign"],
            "ip": ["full", "short", "inn", "ogrnip"],
            "person": ["full"]}.get(c.get("type"))
    if need is None:
        return "client.type: org, ip или person"
    missing = [k for k in need if not str(c.get(k, "")).strip()]
    if missing:
        return "client: нет " + ", ".join(missing)
    if c["type"] == "person" and not 2 <= len(c["full"].split()) <= 3:
        return "client.full: фамилия и имя (и отчество, если есть)"
    total = int(data.get("price") or svc.get(code, {}).get("price")) * int(data.get("quantity") or 1)
    return R.payment_problem(data.get("payments"), total)


def _long_date(d) -> str:
    return f"{d.day} {R.MONTHS[d.month - 1]} {d.year}"


def caption(entry: dict) -> str:
    """Card under the documents. The owner forwards it to the client as is."""
    rub = lambda n: f"{n:,}".replace(",", " ")
    if entry.get("kind") == "act":
        return (f"📄 <b>Акт оказанных услуг</b> по договору № {entry['number']}\n"
                f"👤 {entry['client_short']}\n\nПодпишите, пожалуйста, и пришлите скан в ответ.")
    total = rub(entry["total"])
    client = entry["client_full"] if entry["client_type"] == "person" else entry["client_short"]
    stages = entry.get("stages") or []
    if stages:
        def term(s):
            if not s["due"]:
                return s["when"]
            d = datetime.strptime(s["due"], "%d.%m.%Y")
            return f"до {_long_date(d)} года"
        pay = "\n".join(f"💳 {s['ord']} этап: <b>{rub(s['amount'])} ₽</b> {term(s)}" for s in stages)
        pay += f"\nВсего {total} ₽, на каждый этап свой счёт."
    else:
        due = datetime.strptime(entry["due"], "%d.%m.%Y")
        pay = f"💳 <b>К оплате {total} ₽</b> не позднее {_long_date(due)} года"
    title = "Договор и счета на оплату" if stages else "Договор и счёт на оплату"
    return (f"📄 <b>{title}</b>\n"
            f"№ {entry['number']} от {_long_date(date.fromisoformat(entry['date']))}\n\n"
            f"🧾 {entry['title']}\n"
            f"📅 {entry['period_text'].replace(' года', '')}\n"
            f"👤 {client}\n\n"
            f"{pay}\n"
            "Проще всего оплатить по QR-коду в счёте: наведите камеру в приложении банка, "
            "реквизиты и сумма заполнятся сами.")


def _client_folder(drive, entry: dict) -> str:
    """Договоры и счета / 2026-10 Октябрь / <client>"""
    root = drive.folder(DRIVE_ROOT)
    month = entry["date"][:7]
    m = drive.folder(f"{month} {MONTHS[int(month[5:]) - 1]}", root)
    name = entry["client_full"] if entry["client_type"] == "person" else entry["client_short"]
    return drive.folder(name, m)


def _publish(drive, entry: dict, files_key: str = "files", ids_key: str = "drive_files") -> None:
    try:
        folder = _client_folder(drive, entry)
        ids = [drive.put(f, os.path.basename(f), folder) for f in entry[files_key]]
        entry.update({"drive": f"https://drive.google.com/drive/folders/{folder}", ids_key: ids})
        entry.pop("drive_error", None)
    except Exception as e:
        logger.exception("Drive upload failed for %s", entry["number"])
        entry["drive_error"] = str(e)


def _unpublish(drive, ids: list) -> None:
    for fid in ids or []:
        try:
            drive.trash(fid)
        except Exception:
            logger.warning("Could not trash old Drive file %s", fid)


def _entry(data: dict, files: list, d: dict) -> dict:
    c = d["client"]
    return {
        "number": data["number"], "date": data["date"], "title": d["title"], "period_text": d["period_text"],
        "quantity": d["quantity"], "total": d["total"], "due": d["due_short"],
        "stages": [{k: s[k] for k in ("ord", "amount", "when", "due")} for s in d["stages"]],
        "client_type": c["type"], "client_short": c["short"], "client_full": c["full"],
        "inn": c.get("inn", ""), "files": files, "drive": "", "cancelled": False,
        "data": {k: v for k, v in data.items() if k not in ("number", "date")},
    }


def make(data: dict, drive) -> dict:
    """Number, PDFs, journal entry, Drive folder. Returns the journal entry."""
    with _lock:
        journal = _read(JOURNAL, [])
        today = datetime.now(TZ).date()
        prefix = today.strftime("%d%m%y")
        n = 1 + sum(1 for e in journal if e["number"].startswith(prefix + "-"))
        data = {**data, "number": f"{prefix}-{n}", "date": today.isoformat()}
        files = [str(f) for f in R.render(data, os.path.join(ARCHIVE, today.strftime("%Y-%m"), data["number"]))]
        entry = _entry(data, files, R.build(data))
        journal.append(entry)
        _write(JOURNAL, journal)
    if drive:
        _publish(drive, entry)
        _update(entry["number"], **{k: entry[k] for k in ("drive", "drive_files") if k in entry})
    logger.info("Contract %s made: %s, %s rub", entry["number"], entry["client_type"], entry["total"])
    return entry


def _find(number: str) -> dict:
    return next((e for e in _read(JOURNAL, []) if e["number"] == number.strip()), {})


def revise(number: str, changes: dict, drive) -> dict:
    """Same number and date, new content: re-render, replace the files in Drive."""
    old = _find(number)
    if not old:
        return {"error": f"договора {number} нет в журнале"}
    data = dict(old["data"])
    client = {**data.get("client", {}), **changes.pop("client", {})}
    data.update({k: v for k, v in changes.items() if v not in (None, "")}, client=client)
    data.update(number=old["number"], date=old["date"])
    problem = check(data)
    if problem:
        return {"error": problem}
    for f in old["files"]:
        if os.path.exists(f):
            os.remove(f)
    files = [str(f) for f in R.render(data, os.path.join(ARCHIVE, old["date"][:7], old["number"]))]
    entry = {**_entry(data, files, R.build(data)), "cancelled": old.get("cancelled", False)}
    if drive:
        _unpublish(drive, old.get("drive_files"))
        _publish(drive, entry)
    with _lock:
        journal = [entry if e["number"] == old["number"] else e for e in _read(JOURNAL, [])]
        _write(JOURNAL, journal)
    logger.info("Contract %s revised", old["number"])
    return entry


def make_act(number: str, act_date: str, drive) -> dict:
    """Act for one contract; a re-run replaces the previous act of the same contract."""
    e = _find(number)
    if not e:
        return {"error": f"договора {number} нет в журнале"}
    if e.get("cancelled"):
        return {"error": f"договор {number} отменён"}
    data = {**e["data"], "number": e["number"], "date": e["date"]}
    try:
        pdf = str(R.render_act(data, os.path.join(ARCHIVE, e["date"][:7], e["number"]), act_date or None))
    except ValueError as err:
        return {"error": str(err)}
    act = {**e, "kind": "act", "files": [pdf]}
    if drive:
        _unpublish(drive, e.get("act_drive"))
        _publish(drive, act, ids_key="act_drive")
        _update(e["number"], act_file=pdf, act_drive=act.get("act_drive", []))
    return act


def _update(number: str, **changes) -> dict:
    with _lock:
        journal = _read(JOURNAL, [])
        for e in journal:
            if e["number"] == number:
                e.update(changes)
                _write(JOURNAL, journal)
                return e
    return {}


def cancel(number: str) -> dict:
    """Mark a contract as cancelled: it stays in the journal."""
    return _update(number.strip(), cancelled=True)


def recent(limit: int = 40) -> list:
    return [{k: e.get(k) for k in ("number", "date", "client_full", "client_type", "title",
                                   "period_text", "total", "cancelled")}
            for e in _read(JOURNAL, [])[-limit:]]
