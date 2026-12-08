"""Keep the entered unit when handing child-seat details to the operator or supplier."""


def child_seat_age(details, prefix):
    for field, unit in (('age_years', 'years'), ('age_months', 'months')):
        value = details.get(prefix + field)
        if value not in (None, ''):
            return f'{value} {unit}'
    return ''
