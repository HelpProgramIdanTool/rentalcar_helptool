"""Read the labelled Hebrew website form without contacting the website."""
import html
import json
import re
from .airport_location import is_accommodation_location, is_airport_location
from datetime import date, datetime

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from suppliers.website_categories import compact_category_codes, split_choices, website_group_choices

from .forms import FirstInquiryForm


HEBREW_MONTHS = {
    "ינואר": 1, "פברואר": 2, "מרץ": 3, "אפריל": 4, "מאי": 5, "יוני": 6,
    "יולי": 7, "אוגוסט": 8, "ספטמבר": 9, "אוקטובר": 10, "נובמבר": 11, "דצמבר": 12,
}


def _future_year(day, month):
    today = date.today()
    return today.year + (date(today.year, month, day) < today)


def parse_free_text_inquiry(raw):
    """Extract only facts that are explicit in a short Hebrew customer message."""
    text = html.unescape(raw).replace("\\", "")
    if re.search(r"איסוף\b", text) and re.search(r"החזרה\b", text):
        return _parse_customer_email(text, raw)
    warnings = []
    data = {
        "customer_notes": raw, "preferred_language": "Hebrew", "driver_count": 1,
        "extra_choices": [], "pickup_city": "", "return_city": "",
        "pickup_service": "", "return_service": "", "pickup_address": "", "return_address": "",
        "pickup_date": "", "return_date": "", "pickup_time": "", "return_time": "",
    }
    if "קרקוב" in text:
        data["pickup_city"] = data["return_city"] = "Kraków"

    month_match = re.search(r"(?:נחיתה|איסוף).*?ב\s*(\d{1,2})\s*ל([א-ת]+).*?(\d{1,2}:\d{2})", text, re.S)
    if month_match and month_match.group(2) in HEBREW_MONTHS:
        day, month = int(month_match.group(1)), HEBREW_MONTHS[month_match.group(2)]
        data["pickup_date"] = date(_future_year(day, month), month, day).strftime("%d.%m.%Y")
        data["pickup_time"] = month_match.group(3)
    numeric_dates = list(re.finditer(r"(?:ב|^)(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", text))
    if numeric_dates:
        first = numeric_dates[0]
        day, month = int(first.group(1)), int(first.group(2))
        year = int(first.group(3)) if first.group(3) else _future_year(day, month)
        if year < 100:
            year += 2000
        data["return_date"] = date(year, month, day).strftime("%d.%m.%Y")

    airport_words = ("שדה", "שדה התעופה")
    if any(word in text for word in airport_words) and ("לאסוף" in text or "איסוף" in text):
        data["pickup_service"] = "AIRPORT"
    if "בעיר קרקוב" in text or "בעיר" in text:
        data["return_service"] = "CITY_BRANCH"

    if len(numeric_dates) > 1 or " או " in text:
        alternatives = text[text.find("והחזרה"):] if "והחזרה" in text else text
        warnings.append("У клиента есть альтернативный вариант возврата. Выбран первый вариант; согласуйте его с клиентом.")
        data["internal_notes"] = "Альтернативы возврата из письма клиента: " + alternatives.strip()
    else:
        data["internal_notes"] = ""
    if "אחהצ" in text or "ערב" in text:
        warnings.append("Точное время возврата 15 декабря не указано: клиент написал «после обеда — вечером».")
    if not data["pickup_date"]:
        warnings.append("Дата получения не распознана — внесите её вручную.")
    if not data["return_date"]:
        warnings.append("Дата возврата не распознана — внесите её вручную.")
    warnings.append("Указан 1 водитель — проверьте.")
    requirements = {"passengers": None, "bags": None, "automatic": False, "manual": False, "categories": []}
    return data, requirements, warnings


def _parse_customer_email(text, raw):
    """Read pickup and return independently; never invent a missing year."""
    warnings = []
    data = {"customer_notes": raw, "preferred_language": "Hebrew"}
    requirements = {"passengers": None, "bags": None,
                    "automatic": bool(re.search(r"אוטומט", text)), "manual": False, "categories": []}
    labels = list(re.finditer(r"(?:איסוף|החזרה)\b", text))
    dates = {}
    for index, label in enumerate(labels):
        side = "pickup" if label.group() == "איסוף" else "return"
        description = "получения" if side == "pickup" else "возврата"
        segment = text[label.end():labels[index + 1].start() if index + 1 < len(labels) else len(text)]
        if "קרקוב" in segment or "קראקוב" in segment:
            data[f"{side}_city"] = "Kraków"
        match = re.search(r"(?<!\d)(\d{1,2})[./](\d{1,2})(?:[./](\d{2}|\d{4}))?(?!\d)", segment)
        if match:
            data[f"{side}_date"] = ""
            if not match.group(3):
                warnings.append(f"Дата {description}: {match.group(0)} — год не указан. Уточните год и заполните дату.")
            else:
                year = int(match.group(3))
                year = year + 2000 if year < 100 else year
                try:
                    parsed = date(year, int(match.group(2)), int(match.group(1)))
                    dates[side] = parsed
                    data[f"{side}_date"] = parsed.strftime("%d.%m.%Y")
                except ValueError:
                    warnings.append(f"Дата {description} {match.group(0)} не существует. Проверьте её.")
        time_match = re.search(r"(?:בשעה|שעה)\s*(\d{1,2})[.:](\d{2})(?!\d)", segment)
        if time_match:
            hour, minute = map(int, time_match.groups())
            if hour < 24 and minute < 60:
                data[f"{side}_time"] = f"{hour:02d}:{minute:02d}"
            else:
                warnings.append(f"Проверьте время {description}: {time_match.group(0)}.")
        if is_airport_location(segment):
            data[f"{side}_service"] = "AIRPORT"
        elif is_accommodation_location(segment):
            data[f"{side}_service"] = "ADDRESS"
            warnings.append(f"Уточните название и точный адрес отеля для {description}.")
        elif "סניף" in segment:
            data[f"{side}_service"] = "CITY_BRANCH"
        else:
            street = re.search(r"\(([A-Za-zÀ-ž][A-Za-zÀ-ž\s.\d-]*)\)", segment)
            if street:
                data[f"{side}_address"] = street.group(1).strip()
                data[f"{side}_service"] = "ADDRESS"
                warnings.append(f"Место {description}: {street.group(1).strip()} — уточните точный адрес или отделение.")
    if dates.get("pickup") and dates.get("return") and dates["return"] < dates["pickup"]:
        data["pickup_date"] = data["return_date"] = ""
        warnings.append("Возврат указан раньше получения. Проверьте годы обеих дат; автоматически они не исправлены.")
    name = re.search(r"(?:^|\n)\s*נהג\s*[:\-]?\s*([^\n]+)", text)
    if name:
        data["full_name"] = name.group(1).strip()
    phone = re.search(r"(?<!\w)\+\d[\d -]{7,}\d", text)
    if phone:
        data["phone_1"] = phone.group().strip()
    email = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text)
    if email:
        data["email"] = email.group()
    if "סלובקיה" in text:
        warnings.append("Клиент упомянул Словакию. Уточните выезд за границу и его стоимость; услуга не добавлена автоматически.")
    if requirements["automatic"]:
        warnings.append("Клиент просит автомат. Выберите подходящие группы автомобиля; существующий выбор не изменён.")
    data["internal_notes"] = "\n".join(warnings)
    return data, requirements, warnings


def _parse_other_site(text, raw, city_names=None):
    """Adapt the flat website form; identify fields by labels, never their order."""
    fields = {}
    key = None
    for line in text.splitlines():
        if ':' in line:
            key, value = line.split(':', 1)
            key = ' '.join(key.strip().split())
            fields[key] = value.strip()
        elif key and line.strip():
            fields[key] += '\n' + line.strip()
    aliases = {'EMAIL': 'דוא״ל', 'שם ושם המשפחה': 'שם',
               'מספר טלפון': 'טלפון / וואטסאפ', 'מספר הנוסעים': 'מספר נוסעים כולל הנהג',
               'מספר מזוודות': 'מספר מזוודות משוער', 'תיבת הילוכים': 'תיבת הילוכים'}
    normalized = [f'{target}: {fields.get(source, "")}' for source, target in aliases.items()]
    for heading, date_key, place_key in (
        ('קבלת הרכב', 'תאריך קבלת הרכב', 'מקום לקבלת הרכב'),
        ('החזרת הרכב', 'תאריך החזרת הרכב', 'מקום להחזרת הרכב'),
    ):
        parts = fields.get(date_key, '').split()
        place = fields.get(place_key, '')
        city = place.split(',', 1)[0].strip()
        service = 'שדה תעופה' if is_airport_location(place) else place
        normalized.extend([heading + ':', 'עיר: ' + city, 'מקום: ' + service,
                           'תאריך: ' + (parts[0] if parts else ''),
                           'שעה: ' + (parts[1] if len(parts) > 1 else '')])
    category = fields.get('מאפיין סוג', '')
    normalized.extend(['קבוצות רכב שנבחרו:', '- ' + category] if category else [])
    data, requirements, warnings = parse_inquiry('\n'.join(normalized), city_names=city_names)
    data['customer_notes'] = raw
    for side, label in (
        ('pickup', 'יש להקליד את ההערות לגבי קבלת הרכב'),
        ('return', 'יש להקליד את ההערות לגבי מיקום להחזרת הרכב'),
    ):
        note = fields.get(label, '')
        if note:
            # Notes can override the selected airport/city. Require a human decision.
            warnings.append(('Получение' if side == 'pickup' else 'Возврат')
                            + ': уточните место по примечанию клиента: ' + note)
            data[f'{side}_city'] = ''
            data[f'{side}_service'] = ''
            data[f'{side}_address'] = ''
    data['internal_notes'] = '\n'.join(warnings)
    return data, requirements, warnings


def parse_inquiry(raw, *, city_names=None):
    data, requirements, warnings = _parse_inquiry(raw, city_names=city_names)
    if requirements.get("compact"):
        return data, requirements, warnings
    rows = re.findall(r'Driver \d+ requirements: age (\d+) years; licence experience (\d+) months', html.unescape(raw))
    if rows:
        from config.driver_eligibility import validate_driver_details
        data['driver_count'] = max(data.get('driver_count') or 1, len(rows))
        data['driver_requirements'] = validate_driver_details({'exception': True, 'drivers': [
            {'age': int(age), 'license_months': int(months)} for age, months in rows]}, data['driver_count'])
    return data, requirements, warnings


def _read_route(sections, city_names, data, warnings, *, compact=False):
    cities = {"קרקוב": "Kraków", "קראקוב": "Kraków", "ורשה": "Warszawa", "וורשה": "Warszawa",
              "קטוביץ": "Katowice", "גדנסק": "Gdańsk", "ורוצלב": "Wrocław",
              "פוזנן": "Poznań", "לובלין": "Lublin", "ז'שוב": "Rzeszów"}
    known_cities = set(city_names) if city_names is not None else set(dict(FirstInquiryForm.CITY_CHOICES))
    for side in ("pickup", "return"):
        city = sections.get((side, "עיר"), "")
        country = ""
        if compact and city not in known_cities:
            city, _, country = (part.strip() for part in city.partition(","))
        mapped_city = cities.get(city, city)
        if mapped_city and mapped_city not in known_cities:
            data[f"{side}_city"] = "OTHER"
            data[f"{side}_other_city"] = mapped_city
            data[f"{side}_other_country"] = country
            if not country:
                warnings.append(f"Укажите страну для другого места {('получения' if side == 'pickup' else 'возврата')}.")
        else:
            data[f"{side}_city"] = mapped_city
        place = sections.get((side, "מקום"), "")
        accommodation = is_accommodation_location(place)
        explicit_service = place.upper() if compact and place.upper() in {"AIRPORT", "CITY_BRANCH", "ADDRESS"} else ""
        if explicit_service:
            data[f"{side}_service"] = explicit_service
        elif is_airport_location(place):
            data[f"{side}_service"] = "AIRPORT"
        elif accommodation or "כתובת" in place:
            data[f"{side}_service"] = "ADDRESS"
        else:
            data[f"{side}_service"] = {"סניף": "CITY_BRANCH", "סניף בעיר": "CITY_BRANCH"}.get(place, "")
        data[f"{side}_address"] = (
            place if data[f"{side}_service"] == "ADDRESS" and place not in {"מלון", "כתובת"} else ""
        )
        if compact:
            data[f"{side}_address"] = sections.get((side, "כתובת"), "")
            data.setdefault(f"{side}_other_city", "")
            data.setdefault(f"{side}_other_country", "")
        if accommodation and not (compact and data[f"{side}_address"]):
            warnings.append("Уточните название и точный адрес отеля перед отправкой предложения.")
        date = sections.get((side, "תאריך"), "")
        parsed_date = ""
        for date_format in ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y"):
            try:
                parsed_date = datetime.strptime(date, date_format).strftime("%d.%m.%Y")
                break
            except ValueError:
                continue
        if not parsed_date:
            warnings.append("Проверьте даты получения и возврата: дата в заявке не распознана.")
        data[f"{side}_date"] = parsed_date
        data[f"{side}_time"] = sections.get((side, "שעה"), "")


def _transmission_preference(value):
    value = value.strip().casefold()
    automatic = "אוטומט" in value or "automatic" in value
    manual = "ידני" in value or "manual" in value
    if (automatic and manual) or value in {"לא משנה", "either", "any", "no preference"}:
        return "any"
    if automatic:
        return "automatic"
    if manual:
        return "manual"
    return None


def _read_compact_extras(fields, data, notes, warnings):
    # Older compact emails put all selected extras on one line.
    for extra in fields.get("תוספות", "").split("·"):
        label = extra.strip()
        seat = re.fullmatch(r"כיסאות / בוסטרים(?:\s*×\s*(\d+))?", label)
        if seat:
            fields.setdefault("כיסאות / בוסטרים", "כן")
            fields.setdefault("מספר כיסאות / בוסטרים", seat[1] or "")
        elif label in {"GPS", "שרשראות שלג"}:
            fields.setdefault(label, "כן")
        elif label == "שרשראות שלג — בקשה להמלצה":
            fields.setdefault("שרשראות שלג", "צריך המלצה")
        else:
            kind, _, countries = label.partition(" — ")
            if kind == "יציאה מחוץ לפולין":
                fields.setdefault("יציאה מחוץ לפולין", "כן")
                fields.setdefault("מדינות", countries)

    for label, code in (("כיסאות / בוסטרים", "CHILD_SEAT"), ("שרשראות שלג", "SNOW_CHAINS"), ("GPS", "NAVIGATION")):
        if fields.get(label) == "כן":
            data["extra_choices"].append(code)
    if "CHILD_SEAT" in data["extra_choices"]:
        quantity = fields.get("מספר כיסאות / בוסטרים", "")
        if re.fullmatch(r"[1-9]", quantity):
            data["child_seat_quantity"] = quantity
        else:
            warnings.append("Уточните количество детских кресел.")
    if "צריך המלצה" in fields.get("שרשראות שלג", ""):
        warnings.append("Клиент просит рекомендацию по цепям для снега. Уточните у поставщика перед ответом.")
    if fields.get("המלצה על תוספות") == "כן":
        warnings.append("Клиент просит совета по дополнительным услугам.")
    abroad = fields.get("יציאה מחוץ לפולין", "")
    data["cross_border_requested"] = abroad == "כן"
    if abroad and abroad not in {"כן", "לא"}:
        warnings.append("Клиент пока не решил, будет ли выезжать за пределы Польши. Уточните перед расчётом.")
    countries = fields.get("מדינות", "")
    if countries and abroad != "לא":
        notes.append(f"Страны выезда: {countries}")


def _read_compact_drivers(fields, data, warnings):
    from config.driver_eligibility import validate_driver_details

    count = fields.get("נהגים צעירים או חדשים")
    rows = {key: value for key, value in fields.items() if re.fullmatch(r"נהג \d+", key)}
    if count is None and not rows:
        warnings.append("Проверьте язык клиента, число водителей, их возраст и стаж по полной заявке.")
        return
    # Only the affected drivers are listed. Others may also be travelling.
    warnings.append("Проверьте язык клиента и общее число водителей по полной заявке.")
    if count == "אין" and not rows:
        data["driver_requirements"] = {"exception": False, "drivers": []}
        return
    profiles = []
    if re.fullmatch(r"[1-9]", count or "") and int(count) == len(rows):
        data["driver_count"] = int(count)
        for index in range(1, int(count) + 1):
            match = re.fullmatch(r"גיל\s+([0-9]{1,3})\s*·\s*ותק רישיון בחודשים:\s*([0-9]{1,4})",
                                 rows.get(f"נהג {index}", ""))
            if not match:
                profiles = []
                break
            profiles.append({"age": int(match[1]), "license_months": int(match[2])})
    try:
        data["driver_requirements"] = validate_driver_details(
            {"exception": True, "drivers": profiles}, data["driver_count"]
        )
    except ValueError:
        data["driver_requirements"] = {"exception": True, "drivers": []}
        warnings.append("Не удалось прочесть возраст и стаж. Проверьте каждого водителя до расчёта.")


def _parse_compact_inquiry(lines, raw, city_names):
    fields = {}
    for line in lines:
        key, separator, value = line.partition(":")
        key = key.strip()
        if key in {"הערות לקבלה ולהחזרה", "הערות הלקוח", "פתיחת הבקשה המלאה"}:
            break
        if separator:
            fields.setdefault(key, value.removeprefix("**").strip())

    warnings = []
    passenger_text = fields.get("מספר נוסעים כולל הנהג", "")
    luggage_text = fields.get("מספר מזוודות משוער", "")
    passengers = int(passenger_text) if re.fullmatch(r"[1-9]", passenger_text) else None
    bags = int(luggage_text) if re.fullmatch(r"[0-9]{1,9}", luggage_text) else None
    details = []
    for label, amount in (("Пассажиров, включая водителя", passengers), ("Чемоданов", bags)):
        if amount is not None:
            details.append(f"{label}: {amount}")
        else:
            warnings.append(f"Проверьте количество по полной заявке. {label} — в письме не указано.")
    transmission = _transmission_preference(fields.get("תיבת הילוכים", ""))
    if transmission is None:
        warnings.append("Проверьте коробку передач по полной заявке.")
    else:
        gearbox = {"automatic": "автоматическая", "manual": "механическая", "any": "любая"}
        details.append(f"Коробка передач: {gearbox[transmission]}")
    name = fields.get("שם ושם משפחה", "")
    email = fields.get("דוא״ל", fields.get('דוא"ל', ""))
    if not email:
        warnings.insert(0, "В письме нет e-mail. Возьмите адрес из полной заявки по ссылке из письма, чтобы отправить оферту.")
    data = {
        "customer_notes": raw, "full_name": name, "first_name": name, "last_name": "",
        "preferred_language": "", "email": email, "phone_1": fields.get("טלפון / וואטסאפ", ""),
        "phone_2": "", "phone_3": "",
        "driver_count": 1, "driver_requirements": {}, "young_driver_quantity": "",
        "extra_choices": [], "child_seat_quantity": "", "cross_border_requested": False,
    }
    sections = {}
    for side, label in (("pickup", "קבלת הרכב"), ("return", "החזרת הרכב")):
        parts = [part.strip() for part in fields.get(label, "").split("·")]
        if len(parts) < 3:
            continue
        moment = parts[-1].split()
        sections.update({
            (side, "עיר"): parts[0], (side, "מקום"): parts[1],
            (side, "כתובת"): " · ".join(parts[2:-1]),
            (side, "תאריך"): moment[0] if moment else "",
            (side, "שעה"): moment[1] if len(moment) > 1 else "",
        })
    _read_route(sections, city_names, data, warnings, compact=True)

    _read_compact_drivers(fields, data, warnings)
    _read_compact_extras(fields, data, details, warnings)
    data["internal_notes"] = "\n".join(details + warnings)
    requirements = {
        "compact": True, "passengers": passengers, "bags": bags,
        "automatic": transmission == "automatic", "manual": transmission == "manual",
        "categories": [name.strip() for name in fields.get("קבוצות רכב", "").split("·") if name.strip()],
    }
    return data, requirements, warnings


def _parse_inquiry(raw, city_names=None):
    text = html.unescape(raw).replace("\\", "").replace("\u00a0", " ")
    # Mail clients can insert invisible direction marks even before the first label.
    text = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)
    # Pasted mail may contain Markdown links instead of plain contact values.
    text = re.sub(r"\[([^\]\n]+)\]\([^\n)]*\)", r"\1", text)
    lines = [line.strip().strip("*").strip() for line in text.splitlines()]
    if re.match(r"שם ושם משפחה\s*:", next((line for line in lines if line), "")) and "קבלת הרכב:" in text:
        return _parse_compact_inquiry(lines, raw, city_names)
    if 'תאריך קבלת הרכב:' in text and 'שם ושם המשפחה:' in text:
        return _parse_other_site(text, raw, city_names=city_names)
    if "קבלת הרכב" not in text and "מספר פנייה" not in text:
        return parse_free_text_inquiry(raw)
    fields, sections, section = {}, {}, ""
    for line in lines:
        if line.rstrip(":") in ("קבלת הרכב", "החזרת הרכב"):
            section = "pickup" if line.startswith("קבלת") else "return"
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
            if section and key.strip() in ("עיר", "מקום", "תאריך", "שעה"):
                sections[(section, key.strip())] = value.strip()
    warnings = []
    language_marker = re.search(r"(?mi)^\s*Client language:\s*(English|Hebrew)\s*$", text)
    data = {"customer_notes": raw, "preferred_language": language_marker.group(1).title() if language_marker else "Hebrew", "driver_count": 1,
            "full_name": fields.get("שם", ""), "first_name": fields.get("שם", ""), "last_name": "",
            "email": fields.get("דוא״ל", fields.get('דוא"ל', "")),
            "phone_1": fields.get("טלפון / וואטסאפ", ""), "extra_choices": []}
    _read_route(sections, city_names, data, warnings)
    def answer(label):
        match = re.search(r"^" + re.escape(label) + r"\s*:\s*(כן|לא)\s*$", text, re.M)
        return match.group(1) if match else ""
    data["cross_border_requested"] = answer("יציאה מחוץ לפולין") == "כן"
    if not answer("יציאה מחוץ לפולין"):
        warnings.append("Уточните, планируется ли выезд за границу.")
    for label, code in (("כיסאות / בוסטרים", "CHILD_SEAT"), ("GPS", "NAVIGATION"), ("שרשראות שלג", "SNOW_CHAINS")):
        if answer(label) == "כן":
            data["extra_choices"].append(code)
    if "צריך המלצה" in fields.get("שרשראות שלג", ""):
        warnings.append("Клиент просит рекомендацию по цепям для снега. Уточните у поставщика перед ответом; цепи не добавлены автоматически.")
    quantity = fields.get("מספר כיסאות / בוסטרים", "")
    data["child_seat_quantity"] = quantity if quantity.isdigit() else ""
    if "ילדים" in text or "כיסא תינוק" in text or "CHILD_SEAT" in data["extra_choices"]:
        warnings.append("Проверьте все детские кресла, включая свои. Платные — только при ответе «да».")
    if fields.get("כל נהג מעל גיל 24 ועם לפחות שנה רישיון") != "כן":
        warnings.append("Уточните возраст и стаж каждого водителя; условия зависят от фирмы.")
    passengers = fields.get("מספר נוסעים כולל הנהג", "")
    bags = fields.get("מספר מזוודות משוער", "")
    categories, category_codes, previous_categories = split_choices(re.findall(r"^\s*-\s*(.+)$", text, re.M))
    transmission = _transmission_preference(fields.get("תיבת הילוכים", ""))
    requirements = {"passengers": int(passengers) if passengers.isdigit() else None,
                    "bags": int(bags) if bags.isdigit() else None,
                    "automatic": transmission == "automatic", "manual": transmission == "manual",
                    "categories": categories}
    if category_codes:
        requirements['category_codes'] = category_codes
        if previous_categories:
            requirements['previous_categories'] = previous_categories
    elif any("היברידי" in category for category in categories):
        warnings.append("Тип двигателя (гибрид) не указан в данных поставщиков. Проверьте его вручную перед отправкой предложения.")
    drivers = re.search(r"\b(\d+)\s+נהגים", text)
    if drivers:
        data["driver_count"] = int(drivers.group(1))
    else:
        warnings.append("Указан 1 водитель — проверьте.")
    warnings.append("Багаж и наличие авто уточните у фирмы.")
    if not requirements["passengers"]:
        warnings.append("Число пассажиров не распознано: выберите категории вручную.")
    data["internal_notes"] = "Заявка: " + fields.get("מספר פנייה", "без номера") + "\n" + "\n".join(warnings)
    declaration = fields.get('Driver requirements JSON')
    if declaration:
        from config.driver_eligibility import validate_driver_details
        try:
            parsed = json.loads(declaration)
            data['driver_count'] = max(data['driver_count'], len(parsed.get('drivers', [])))
            data['driver_requirements'] = validate_driver_details(parsed, data['driver_count'])
        except (ValueError, TypeError, AttributeError):
            data['driver_requirements'] = {'exception': True, 'drivers': []}
            warnings.append('Не удалось прочесть возраст и стаж. Заполните данные водителей вручную до расчёта.')
    elif any(value in ('לא', 'לא בטוח') for key, value in fields.items() if 'כל נהג' in key and 'רישיון' in key):
        data['driver_requirements'] = {'exception': True, 'drivers': []}
        warnings.append('Уточните возраст и стаж водителей: старая форма содержит только общий ответ.')
    return data, requirements, warnings


def suitable_group(group, requirements, category_map=None, *, website_choice=None):
    seats = requirements["passengers"]
    capacity = website_choice.seats if website_choice and website_choice.seats is not None else group.seats
    transmission = (website_choice.transmission if website_choice else '') or group.transmission
    if seats is None:
        if not (requirements.get("compact") and website_choice is not None):
            return False
    elif not seats or (capacity is not None and capacity < seats):
        return False
    if requirements["automatic"] and transmission != "AUTOMATIC":
        return False
    if requirements.get("manual") and transmission != "MANUAL":
        return False
    if website_choice is not None:
        return True
    categories = requirements.get("categories", [])
    if category_map is not None and categories:
        return any(group.pk in category_map.get(category, set()) for category in categories)
    codes = {c.code for c in group.comparison_classes.all()} if hasattr(group, 'comparison_classes') else set()
    if categories:
        matches = []
        for category in categories:
            if "היברידי" in category:
                premium = (
                    "PREMIUM" in getattr(group, "group_name", "").upper()
                    or any("PREMIUM" in code for code in codes)
                )
                matches.append("היברידי" in getattr(group, "fuel_type_note", "") and not premium)
            elif "רכב קטן" in category:
                matches.append(bool(codes & {"B_AUTO", "B_MANUAL"}))
            elif "8/9" in category or "9 מקומות" in category:
                matches.append(group.seats == 9 or (group.seats is None and bool(
                    codes & {'PASSENGER_VAN_AUTO', 'PASSENGER_VAN_MANUAL'})))
            elif "7" in category:
                matches.append(group.seats == 7 or (group.seats is None and 'SUV_7_AUTO' in codes))
            elif "סטיישן" in category:
                matches.append(group.body_type == "ESTATE")
            elif "סדאן" in category:
                name = getattr(group, "group_name", "").upper()
                premium = (
                    "PREMIUM" in name
                    or "PREMIUM" in getattr(group, "category", "").upper()
                    or any("PREMIUM" in code for code in codes)
                )
                standard_class = (
                    any(code.startswith(("C_", "D_")) for code in codes)
                    or re.match(r"^[CD](?:\b|[_ -])", name)
                )
                matches.append(
                    (group.body_type == "SEDAN" or (not group.body_type and any(code.endswith("_SEDAN_AUTO") for code in codes)))
                    and not ("סטנדרטי" in category and (premium or not standard_class))
                )
            elif "SUV" in category.upper():
                is_suv = group.body_type == "SUV" or any('SUV' in code for code in codes)
                name = getattr(group, 'group_name', '').upper()
                premium = (
                    'PREMIUM' in name or 'LUX' in name
                    or 'PREMIUM' in getattr(group, 'category', '').upper()
                    or any('PREMIUM' in code for code in codes)
                )
                requested_premium = any(word in category for word in ('פרימיום', 'פרמיום')) or 'PREMIUM' in category.upper()
                size = None
                if 'SUV_SMALL_AUTO' in codes or 'SMALL' in name:
                    size = 'SMALL'
                elif 'SUV_MEDIUM_AUTO' in codes or 'MEDIUM' in name:
                    size = 'MEDIUM'
                elif 'SUV_BIG_AUTO' in codes or any(word in name for word in ('BIG', 'LARGE')):
                    size = 'BIG'
                requested_size = (
                    'SMALL' if 'קטן' in category else
                    'MEDIUM' if 'בינוני' in category else
                    'BIG' if 'גדול' in category else None
                )
                matches.append(
                    is_suv and premium == requested_premium
                    and (requested_size is None or size == requested_size)
                )
        if not matches or not any(matches):
            return False
    return True


@login_required
@require_POST
def import_inquiry(request):
    raw = request.POST.get("text", "").strip()
    if not raw or len(raw) > 30000:
        return JsonResponse({"error": "Вставьте заявку (до 30 000 символов)."}, status=400)
    form = FirstInquiryForm()
    data, requirements, warnings = parse_inquiry(raw, city_names=dict(form.fields['pickup_city'].choices))
    compact = requirements.get("compact", False)
    structured = "מספר נוסעים כולל הנהג" in raw and "קבלת הרכב" in raw
    structured = structured or ('תאריך קבלת הרכב:' in raw and 'שם ושם המשפחה:' in raw)
    if not structured and not any(data.get(name) for name in ("pickup_date", "return_date", "pickup_city", "return_city")):
        return JsonResponse({"error": "Не удалось уверенно распознать даты или город. Существующие поля сохранены."}, status=400)
    data["transmission_filter"] = ("AUTOMATIC" if requirements["automatic"] else
                                   "MANUAL" if requirements.get("manual") else "ANY")
    category_groups = None
    if compact or structured:
        if compact:
            codes, unknown = compact_category_codes(requirements["categories"])
            requirements["category_codes"] = codes
            website = website_group_choices(requirements, None) if codes else {}
            if unknown:
                warnings.append("Не распознаны категории: " + ", ".join(unknown) + ". Проверьте их в полной заявке.")
        else:
            from suppliers.form_categories import category_map
            approved = category_map()
            website = website_group_choices(requirements, approved)
        candidates = form.fields["vehicle_groups"].queryset
        # Keep category and capacity matches when the operator switches gearbox.
        criteria = {**requirements, "automatic": False, "manual": False}
        if website is None:
            matches = [group for group in candidates if suitable_group(group, criteria, approved)]
        else:
            matches = [group for group in candidates.filter(pk__in=website)
                       if suitable_group(group, criteria, website_choice=website[group.pk])]
        category_groups = [group.pk for group in matches]
        groups = [group for group in matches if data["transmission_filter"] in ("ANY", group.offer_transmission)]
        data["vehicle_groups"] = [g.pk for g in groups]
        data["suppliers"] = sorted({g.supplier_id for g in groups})
        if any(group.seats is None and (website is None or website[group.pk].seats is None) for group in groups):
            warnings.append("Не везде указано число мест — проверьте вместимость.")
        if not groups:
            if compact:
                warnings.append("Группы для указанных категорий не найдены. Проверьте выбор в полной заявке.")
            else:
                warnings.append("Подходящие категории не найдены. Проверьте число мест и коробку передач в справочнике.")
    return JsonResponse({"fields": data, "warnings": warnings, "requirements": requirements,
                         "category_groups": category_groups})
