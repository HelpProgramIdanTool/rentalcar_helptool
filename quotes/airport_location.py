"""Recognize explicit airport locations without treating airport hotels as terminals."""
import re


AIRPORT_WORDS = re.compile(
    r'\bairport\b|\blotnisko\b|\bport\s+lotniczy\b|аэропорт|שדה\s*(?:ה)?תעופה|נמל\s*(?:ה)?תעופה',
    re.IGNORECASE,
)
ACCOMMODATION_WORDS = re.compile(
    r'\b(?:hotels?|motels?|hostels?|inns?|resorts?|guest[\s-]*houses?|apartments?|pensjonat)\b'
    r'|отел|гостиниц|מלון',
    re.IGNORECASE,
)


def is_accommodation_location(value):
    return bool(ACCOMMODATION_WORDS.search(value or ''))


def is_airport_location(value):
    return bool(AIRPORT_WORDS.search(value or '')) and not is_accommodation_location(value)


def airport_service_conflicts(data):
    return [side for side in ('pickup', 'return')
            if data.get(side+'_service') == 'ADDRESS'
            and is_airport_location(data.get(side+'_address'))]
