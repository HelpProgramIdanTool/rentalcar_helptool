from datetime import datetime

from django import forms


class DottedDateInput(forms.DateInput):
    """Show day first in every locale. Keep native ISO form values compatible."""

    def __init__(self):
        super().__init__(format='%d.%m.%Y', attrs={
            'placeholder': 'ДД.ММ.ГГГГ', 'autocomplete': 'off',
            'dir': 'ltr', 'data-dotted-date': '1',
        })

    @staticmethod
    def parse(value):
        if isinstance(value, str):
            for pattern in ('%d.%m.%Y', '%Y-%m-%d', '%d-%m-%Y'):
                try:
                    return datetime.strptime(value.strip(), pattern).date()
                except ValueError:
                    continue
        return value

    def format_value(self, value):
        return super().format_value(self.parse(value))

    def value_from_datadict(self, data, files, name):
        return self.parse(super().value_from_datadict(data, files, name))
