"""Price a proposed change without updating the confirmed reservation."""
from datetime import datetime
from string import Template

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.formats import number_format
from django.utils.translation import gettext_lazy as _, override
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from config.driver_eligibility import conditional_driver_details
from quotes.airport_location import airport_service_conflicts
from quotes.forms import FirstInquiryForm
from quotes.localization import presentation_for, translate_text
from suppliers.models import VehicleGroup

from .amendments import amendment_vehicle_groups, calculate_amendment, initial_data, pending_amendment
from .attention import visible_bookings
from .models import Booking
from .tariff_protection import protected_booking_tariff
from .vehicle_history import booking_vehicle_label


LANGUAGE_CODES = {'Hebrew': 'he', 'English': 'en', 'Russian': 'ru', 'Polish': 'pl'}


class AmendmentEstimateForm(forms.Form):
    vehicle_group = forms.ModelChoiceField(label=_('Класс автомобиля'), queryset=VehicleGroup.objects.none())
    pickup_date = forms.DateField(label=_('Дата получения'), input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    pickup_time = forms.TimeField(label=_('Время получения'),
        widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}))
    return_date = forms.DateField(label=_('Дата возврата'), input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    return_time = forms.TimeField(label=_('Время возврата'),
        widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}))
    preferred_language = forms.ChoiceField(label=_('Язык ответа клиенту'),
        choices=[(value, _(label)) for value, label in FirstInquiryForm.LANGUAGE_CHOICES])

    def __init__(self, *args, booking, groups, **kwargs):
        super().__init__(*args, **kwargs)
        self.booking = booking
        self.fields['vehicle_group'].queryset = groups

    def clean(self):
        data = super().clean()
        for side in ('pickup', 'return'):
            day, time = data.get(f'{side}_date'), data.get(f'{side}_time')
            if day and time:
                name = f'{side}_datetime'
                saved = getattr(self.booking, name)
                requested = datetime.combine(day, time)
                saved_minute = timezone.localtime(saved).replace(tzinfo=None, second=0, microsecond=0) if saved else None
                data[name] = saved if requested == saved_minute else forms.utils.from_current_timezone(requested)
        start, end = data.get('pickup_datetime'), data.get('return_datetime')
        if start and end and end <= start:
            self.add_error('return_date', _('Возврат должен быть позже получения.'))
        return data


def _reply_language(booking, initial):
    languages = (
        initial.get('preferred_language'),
        booking.source_quote.language if booking.source_quote_id else None,
        booking.customer.preferred_language,
    )
    return next((language for language in languages if language in LANGUAGE_CODES), 'Hebrew')


def _imported_class(label, groups):
    """Suggest a class only when the old label has one exact catalogue match."""
    def normalized(value):
        return ' '.join(value.casefold().split())

    original = normalized(label)
    if not original:
        return None
    matches = [
        group.pk for group in groups if original in {
            normalized(name) for name in (
                group.group_code, group.group_name, group.customer_name_en, group.customer_name_he,
                f'{group.group_name} {group.get_transmission_display()}',
            )
        }
    ]
    return matches[0] if len(matches) == 1 else None


def _pricing_inputs(booking, initial, changes):
    data = {**initial, **changes, 'sub_agent': booking.sub_agent, 'driver_detail_mode': 'conditional'}
    services = dict(FirstInquiryForm.SERVICE_CHOICES)
    for side in ('pickup', 'return'):
        city_key, service_key = f'{side}_city', f'{side}_service'
        if data.get(city_key) == 'OTHER' and data.get(f'{side}_other_city') and data.get(f'{side}_other_country'):
            data[city_key] = f"{data[f'{side}_other_city']}, {data[f'{side}_other_country']}"
        if data.get(city_key) in (None, '', 'OTHER') or data.get(service_key) not in services:
            raise forms.ValidationError(_('Уточните город и способ выдачи и возврата в карточке заказа.'))
    if airport_service_conflicts(data):
        raise forms.ValidationError(_('Проверьте способ обслуживания в карточке заказа. В адресе указан аэропорт.'))
    try:
        data['driver_requirements'] = conditional_driver_details(data, data['driver_count'])
    except ValueError as error:
        raise forms.ValidationError(_('Проверьте возраст и стаж водителей в карточке заказа.')) from error
    return data


def price_difference(original, original_currency, new, new_currency):
    if original is None or original_currency != new_currency:
        return 'unavailable', None
    difference = new - original
    if difference > 0:
        return 'increase', difference
    if difference < 0:
        return 'saving', -difference
    return 'unchanged', difference


def _customer_reply(booking, data, result, original, difference_kind, difference):
    language = data['preferred_language']
    presentation = presentation_for(language)
    wording = presentation.get('amendment_reply', {})
    group = result['group']
    hebrew_title = result.get('hebrew_vehicle_class') or group.supplier_display_name
    vehicle = translate_text(
        hebrew_title if language in ('Hebrew', 'Russian') else group.supplier_display_name, presentation,
    )
    with override(LANGUAGE_CODES[language]):
        def money(amount, currency):
            return f'{number_format(amount, decimal_pos=2, force_grouping=True)} {currency}'

        values = {
            'reference': booking.supplier_booking_number or booking.booking_number,
            'vehicle': vehicle,
            'pickup': timezone.localtime(data['pickup_datetime']).strftime('%d.%m.%Y %H:%M'),
            'return': timezone.localtime(data['return_datetime']).strftime('%d.%m.%Y %H:%M'),
            'total': money(result['total'], result['currency']),
            'original': money(original, booking.currency) if original is not None else wording.get('unknown', ''),
            'deposit': money(result['deposit_amount'], result['deposit_currency']),
            'difference': money(difference, result['currency']) if difference is not None else '',
        }
        try:
            values['comparison'] = Template(wording[difference_kind]).substitute(values)
            return Template(wording['body']).substitute(values).strip()
        except (KeyError, TypeError, ValueError):
            return ''


@login_required
@require_http_methods(['GET', 'POST'])
@never_cache
@transaction.atomic
def amendment_estimate(request, pk):
    booking = get_object_or_404(visible_bookings(request.user).select_for_update(of=('self',)).select_related(
        'supplier', 'customer', 'source_quote', 'vehicle_group', 'sub_agent', 'pickup_location', 'return_location',
    ).prefetch_related('drivers'), pk=pk, status=Booking.Status.CONFIRMED)
    pending = pending_amendment(booking)
    initial = initial_data(booking)
    initial['preferred_language'] = _reply_language(booking, initial)
    original = booking.total_price_gross
    if booking.source_quote_snapshot.get('historical_import', {}).get('amount_unknown'):
        original = None
    error, result, reply, difference_kind, difference = '', None, '', None, None
    price_list_id = None
    try:
        price_list_id = protected_booking_tariff(booking, booking.supplier)
    except forms.ValidationError as exc:
        error = ' '.join(exc.messages)
    groups = amendment_vehicle_groups(booking, price_list_id)
    imported_class = ''
    if not booking.vehicle_group_id:
        imported_class, _code = booking_vehicle_label(booking)
        if imported_class and request.method == 'GET' and not pending and not error:
            match = _imported_class(imported_class, booking.supplier.vehicle_groups.all())
            if match and groups.filter(pk=match).exists():
                initial['vehicle_group'] = match
    form = AmendmentEstimateForm(request.POST if request.method == 'POST' else None,
                                 initial=initial, booking=booking, groups=groups)
    if request.method == 'POST' and not pending and not error and form.is_valid():
        try:
            data = _pricing_inputs(booking, initial, form.cleaned_data)
            _, result = calculate_amendment(booking, data)
            difference_kind, difference = price_difference(original, booking.currency, result['total'], result['currency'])
            reply = _customer_reply(booking, data, result, original, difference_kind, difference)
        except forms.ValidationError as exc:
            form.add_error(None, exc)
    context = {
        'booking': booking, 'form': form, 'initial_route': initial, 'imported_class': imported_class,
        'pending': pending, 'tariff_error': error,
        'original_total': original, 'result': result, 'reply': reply, 'difference_kind': difference_kind,
        'difference': difference, 'reply_language': LANGUAGE_CODES[form['preferred_language'].value()]
        if reply else '', 'active_menu': 'orders',
        'error_summary': list(dict.fromkeys(str(message) for errors in form.errors.values() for message in errors))
        if request.method == 'POST' and not pending and not error else [],
    }
    template = ('bookings/amendment_estimate_result.html' if request.headers.get('X-Amendment-Estimate') == '1'
                else 'bookings/amendment_estimate.html')
    return render(request, template, context)
