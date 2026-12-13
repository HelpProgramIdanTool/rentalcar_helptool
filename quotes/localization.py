import re

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

from .models import QuoteTemplate


def presentation_for(language):
    template = QuoteTemplate.objects.filter(language=language, is_active=True).first()
    return template.presentation if template else {}


def translate_text(text, presentation):
    translations = presentation.get("translations", {})
    if not text or not translations:
        return text
    # Match longer phrases first; never translate already translated output again.
    pattern = "|".join(re.escape(key) for key in sorted(translations, key=len, reverse=True))
    return re.sub(pattern, lambda match: translations[match.group()], text)


def offer_subject(quote):
    if quote.email_subject:
        return quote.email_subject
    presentation = presentation_for(quote.language)
    if presentation.get("default_subject"):
        return presentation["default_subject"]
    label = presentation.get("labels", {}).get("offer", "Car rental offer")
    return f"{label} {quote.quote_number}"


def readable_terms(content):
    """Separate sentences for display without rewriting the stored conditions."""
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+(?=[A-ZА-Я\u0590-\u05ff])|\n+", content)
            if part.strip()]


def apply_order_details(block, presentation, language):
    """Use the current checklist for saved offers that carry an older default."""
    stored = [block.title, block.content.replace('\r\n', '\n').strip()]
    if stored not in presentation.get('previous_order_details', []):
        return
    template = QuoteTemplate.objects.filter(language=language, is_active=True).first()
    current = template.blocks.filter(block_key='ORDER_DETAILS', is_active=True).first() if template else None
    if current and current.content:
        block.title, block.content = current.title, current.content


def apply_offer_reading_guidance(block, presentation):
    """Add the template's current guidance without rewriting a saved offer."""
    sections = presentation.get('offer_reading_guidance')
    guidance = sections.get(block.block_key) if isinstance(sections, dict) else None
    if not isinstance(guidance, dict):
        return
    block.document_notice = guidance.get('notice', '')
    old_content = guidance.get('previous_default')
    new_content = guidance.get('default_content')
    if old_content and new_content and block.content.replace('\r\n', '\n').strip() == old_content:
        block.content = new_content

    block.article_links = []
    seen = set()
    https_url = URLValidator(schemes=['https'])
    links = guidance.get('links', [])
    if not isinstance(links, list):
        return
    for link in links:
        if not isinstance(link, dict) or not all(isinstance(link.get(key), str) for key in ('label', 'url')):
            continue
        label = link['label'].strip()
        url = link['url'].strip()
        if not label or url in seen:
            continue
        try:
            https_url(url)
        except ValidationError:
            continue
        block.article_links.append({'label': label, 'url': url})
        seen.add(url)


def signature_display(content):
    """Style existing contact lines without changing their stored wording."""
    rows = []
    for index, line in enumerate(line.strip() for line in content.splitlines() if line.strip()):
        row = {"text": line, "kind": "name" if index == 1 else "text"}
        if re.fullmatch(r"https?://[^\s<>]+", line):
            row.update(kind="website", href=line, text=re.sub(r"^https?://", "", line).rstrip("/"))
        elif re.fullmatch(r"[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+", line):
            row.update(kind="email", href="mailto:" + line)
        else:
            phone = re.search(r"\+\d[\d ()-]{6,}\d", line)
            if phone:
                row.update(kind="phone", text=phone.group(), label=line[:phone.start()].strip(),
                           suffix=line[phone.end():].strip(), href="tel:" + re.sub(r"[^+\d]", "", phone.group()))
        rows.append(row)
    return rows


def prepare_calculation_display(options, language):
    """Add translated display fields without changing price/source snapshots."""
    presentation = presentation_for(language)
    for option in options:
        option["display_comparison_name"] = translate_text(option["comparison"].name, presentation)
        option["display_group_name"] = translate_text(option["group"].group_name, presentation)
        for key in ("body_type_label", "fuel_type_label", "transmission_label", "luggage_info"):
            option[f"display_{key}"] = translate_text(option.get(key, ""), presentation)
        for line in option.get("extra_lines", []):
            line["display_name"] = translate_text(line["name"], presentation)
