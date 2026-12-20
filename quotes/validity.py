"""Owner controls for individual offers; resending does not renew the deadline."""
from datetime import timedelta

from django import forms
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from employees.models import Employee
from django.db import transaction
from .models import Quote, QuoteEdit


def can_change_validity(user):
    return user.is_superuser or Employee.objects.filter(
        login_user=user, role=Employee.Role.OWNER_ADMIN, status=Employee.Status.ACTIVE).exists()


class OfferValidityForm(forms.Form):
    validity_days = forms.TypedChoiceField(choices=[(7, '7'), (10, '10'), (14, '14')], coerce=int)


@login_required
@require_POST
@transaction.atomic
def update_validity(request, quote_number):
    if not can_change_validity(request.user):
        return HttpResponseForbidden()
    quote = get_object_or_404(Quote.objects.select_for_update(), quote_number=quote_number)
    form = OfferValidityForm(request.POST)
    if not form.is_valid():
        from django.http import HttpResponseBadRequest
        return HttpResponseBadRequest('Choose 7, 10 or 14 days.')
    days = form.cleaned_data['validity_days']
    if days != quote.validity_days:
        QuoteEdit.objects.create(quote=quote, actor=request.user, section='validity')
    # Keep the original issue time even after repeated sends.
    if quote.valid_until:
        quote.valid_until += timedelta(days=days - quote.validity_days)
    quote.validity_days = days
    quote.save(update_fields=['validity_days', 'valid_until', 'updated_at'])
    return redirect('quotes:quote_preview', quote_number=quote.quote_number)
