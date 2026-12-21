"""Договор возмездного оказания услуг, счёт и акт (PDF).

Исполнитель и прайс берутся из settings/seller.json и settings/services.json.
Подпись и логотип необязательны: settings/signature.png и settings/logo.png.

Данные договора (заполняет ассистент):
  number       "231026-1"           номер договора и счёта, ДДММГГ-N (ставит код)
  date         "2026-10-23"
  service      код услуги из прайса или "custom"
  title        название услуги (для custom или если владелец назвал иначе)
  scope        что входит в услугу, необязательно
  quantity     1
  price        цена за единицу, по умолчанию из прайса
  period_text  "с 10 по 20 января 2027 года"
  city         город договора, по умолчанию из seller.json
  client.type  "org" | "ip" | "person"
  client.*     full, short, inn, kpp, ogrn / ogrnip, signer_line, signer_post, signer_sign,
               address, postal_address, account, bank, bic, corr, phone, email
  payments     [{"amount": 50000}, {"amount": 50000, "due": "2027-01-10"}]   оплата этапами, необязательно
  extra_terms  ["..."]   особые условия, отдельные пункты в конце раздела 9
"""
import json
from datetime import date, timedelta
from pathlib import Path

import segno
from jinja2 import Environment, FileSystemLoader
from num2words import num2words
from weasyprint import HTML

from config import SETTINGS_DIR

ROOT = Path(__file__).resolve().parent
SETTINGS = Path(SETTINGS_DIR)

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]

# Праздники РФ и переносы выходных при пятидневной неделе. Обновляйте раз в год.
HOLIDAYS = {(1, d) for d in range(1, 9)} | {(2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4)}
DAYS_OFF = {date.fromisoformat(x) for x in (
    "2026-01-09", "2026-03-09", "2026-05-11", "2026-12-31",
    "2027-02-22", "2027-05-03", "2027-05-10", "2027-06-14", "2027-11-05", "2027-12-31")}
WORKING_WEEKENDS = {date(2027, 2, 20)}


def _json(name: str, default):
    path = SETTINGS / name
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def seller() -> dict:
    return _json("seller.json", {})


def services() -> dict:
    return _json("services.json", {})


def is_workday(d):
    return d in WORKING_WEEKENDS or (d.weekday() < 5 and (d.month, d.day) not in HOLIDAYS and d not in DAYS_OFF)


def add_workdays(d, n):
    while n:
        d += timedelta(days=1)
        if is_workday(d):
            n -= 1
    return d


def prepayment(issued, workdays):
    due = add_workdays(issued, workdays)
    return due.strftime("%d.%m.%Y"), f"не позднее {due.day} {MONTHS[due.month - 1]} {due.year} года"


def plural(n, one, few, many):
    n = abs(n) % 100
    if 10 < n < 20:
        return many
    n %= 10
    return one if n == 1 else few if 2 <= n <= 4 else many


def money(n):
    return f"{n:,.2f}".replace(",", " ").replace(".", ",")


def money_words(n):
    w = num2words(int(n), lang="ru")
    return f"{w[0].upper()}{w[1:]} {plural(int(n), 'рубль', 'рубля', 'рублей')} 00 копеек"


def qr_svg(ex, total, purpose):
    """Платёжный QR по ГОСТ Р 56042 (ST00012): банковские приложения заполняют реквизиты сами."""
    fields = [
        "ST00012",
        f"Name={ex.get('qr_name') or ex['full']}",
        f"PersonalAcc={ex['account']}",
        "BankName=" + ex["bank"].replace("«", '"').replace("»", '"'),
        f"BIC={ex['bic']}",
        f"CorrespAcc={ex['corr']}",
        f"PayeeINN={ex['inn']}",
    ]
    if ex.get("kpp"):
        fields.append(f"KPP={ex['kpp']}")
    fields += [f"Sum={total * 100}", f"Purpose={purpose}"]
    qr = segno.make("|".join(fields), error="m", encoding="utf-8")
    # белая рамка в 4 модуля обязательна, без неё банковские приложения код не видят
    return qr.svg_inline(scale=1, border=4, dark="#14171a", light="#fff", omitsize=True)


ORDINAL = {1: "1-й", 2: "2-й", 3: "3-й", 4: "4-й", 5: "5-й", 6: "6-й"}
COUNT = {2: "2 (два)", 3: "3 (три)", 4: "4 (четыре)", 5: "5 (пять)", 6: "6 (шесть)"}


def payment_problem(payments, total):
    """Empty string if the stages are usable, otherwise what is wrong."""
    if not payments:
        return ""
    if not 2 <= len(payments) <= 6:
        return "payments: от 2 до 6 этапов (один этап = обычная предоплата, payments не нужен)"
    if any(int(p.get("amount") or 0) <= 0 for p in payments):
        return "payments: у каждого этапа сумма amount > 0"
    s = sum(int(p["amount"]) for p in payments)
    if s != total:
        return f"payments: сумма этапов {s}, а стоимость {total}"
    for i, p in enumerate(payments, 1):
        if i > 1 and not (p.get("due") or str(p.get("when") or "").strip()):
            return f"payments: у {i}-го этапа нужен срок (due или when)"
        if p.get("due"):
            try:
                date.fromisoformat(p["due"])
            except ValueError:
                return f"payments: due {i}-го этапа в виде ГГГГ-ММ-ДД"
    return ""


def stages(d, issued, workdays):
    out, n, total = [], len(d.get("payments") or []), d["total"]
    for i, p in enumerate(d.get("payments") or [], 1):
        amount = int(p["amount"])
        when, due = str(p.get("when") or "").strip().rstrip("."), ""
        if p.get("due"):
            dd = date.fromisoformat(p["due"])
            due = dd.strftime("%d.%m.%Y")
            when = when or f"не позднее {dd.day} {MONTHS[dd.month - 1]} {dd.year} г."
        elif i == 1 and not when:
            due, when = prepayment(issued, workdays)
        pct = amount * 100 / total
        out.append({"i": i, "ord": ORDINAL.get(i, f"{i}-й"), "amount": amount, "amount_fmt": money(amount),
                    "amount_words": money_words(amount),
                    "pct": f"{pct:.0f}" if pct == int(pct) else f"{pct:.1f}".replace(".", ","),
                    "when": when, "due": due, "number": f"{d['number']}/{i}"})
    d["stages_count"] = f"{COUNT.get(n, str(n))} {plural(n, 'этап', 'этапа', 'этапов')}"
    return out


def short_name(full):
    """«Кузнецов Андрей Сергеевич» → «Кузнецов А.С.»"""
    surname, *rest = full.split()
    return surname + (" " + "".join(w[0] + "." for w in rest) if rest else "")


def build(data):
    ex = seller()
    d = dict(data)
    d["client"] = c = dict(d["client"])
    if c["type"] == "person":
        c.setdefault("short", short_name(c["full"]))
    svc = services().get(d["service"], {})
    dt = date.fromisoformat(d["date"])
    d["title"] = (d.get("title") or svc.get("title") or "").strip()
    d["scope"] = (d.get("scope") or svc.get("scope") or "").strip()
    d["unit"] = svc.get("unit", "усл.")
    d["city"] = d.get("city") or ex.get("city") or "Москва"
    d["quantity"] = int(d.get("quantity") or 1)
    d["price"] = int(d.get("price") or svc.get("price") or 0)
    d["total"] = d["price"] * d["quantity"]
    d["date_long"] = f"«{dt.day:02d}» {MONTHS[dt.month - 1]} {dt.year} г."
    d["date_short"] = dt.strftime("%d.%m.%Y")
    d["date_text"] = f"{dt.day} {MONTHS[dt.month - 1]} {dt.year} г."
    workdays = int(ex.get("prepay_workdays", 5))
    d["due_short"], d["payment_term"] = prepayment(dt, workdays)
    d["total_fmt"] = money(d["total"])
    d["price_fmt"] = money(d["price"])
    d["total_words"] = money_words(d["total"])
    d["is_person"] = c["type"] == "person"
    d["vat"] = ex.get("vat") or "НДС не облагается"
    d["item"] = f"{d['title']}, {d['period_text']}".replace(" года", " г.")
    d["vat_short"] = ex.get("vat_short") or "Без НДС"
    d["purpose"] = f"Оплата по счёту № {d['number']} от {d['date_short']}. {d['vat_short']}"
    d["qr"] = qr_svg(ex, d["total"], d["purpose"])
    d["contract_number"] = d["number"]
    d["stages"] = stages(d, dt, workdays)
    if d["stages"]:
        d["due_short"] = d["stages"][0]["due"]
    d["extra_terms"] = [t.strip() for t in d.get("extra_terms") or [] if str(t).strip()]
    base = 4  # last regular clause of section 9
    d["extra_from"] = base + 1
    d["extra_to"] = base + len(d["extra_terms"])
    d["ex"] = ex
    d["signature"] = (SETTINGS / "signature.png").as_uri() if (SETTINGS / "signature.png").exists() else ""
    d["logo"] = (SETTINGS / "logo.png").as_uri() if (SETTINGS / "logo.png").exists() else ""
    d["root"] = ROOT.as_uri()
    return d


def _env():
    return Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)


def _name(d):
    return d["client"]["short"].rstrip(".").replace("/", "-").replace("«", "").replace("»", "").replace('"', "")


def render(data, out_dir):
    env, d = _env(), build(data)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = _name(d)
    # no «№» in file names: Telegram on Mac drops it
    pdf = out_dir / f"Договор {d['number']} {name}.pdf"
    HTML(string=env.get_template("contract.html").render(**d), base_url=str(ROOT)).write_pdf(pdf)
    files = [pdf]
    for st in d["stages"] or [None]:
        inv = dict(d)
        if st:  # one invoice per stage: own number, sum, QR and due date
            purpose = f"Оплата по счёту № {st['number']} от {d['date_short']}, {st['ord']} этап. {d['vat_short']}"
            inv.update(number=st["number"], stage=st, contract_total_fmt=d["total_fmt"], total=st["amount"],
                       total_fmt=st["amount_fmt"], total_words=st["amount_words"], due_short=st["due"],
                       item=f"{d['item']}, {st['ord']} этап оплаты ({st['pct']}%)", purpose=purpose,
                       qr=qr_svg(d["ex"], st["amount"], purpose))
        pdf = out_dir / (f"Счёт {d['number']} этап {st['i']} {name}.pdf" if st else f"Счёт {d['number']} {name}.pdf")
        HTML(string=env.get_template("invoice.html").render(**inv), base_url=str(ROOT)).write_pdf(pdf)
        files.append(pdf)
    return files


def render_act(data, out_dir, act_date=None):
    env, d = _env(), build(data)
    ad = date.fromisoformat(act_date) if act_date else date.today()
    d["act_date_text"] = f"{ad.day} {MONTHS[ad.month - 1]} {ad.year} г."
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf = out_dir / f"Акт {d['number']} {_name(d)}.pdf"
    HTML(string=env.get_template("act.html").render(**d), base_url=str(ROOT)).write_pdf(pdf)
    return pdf
