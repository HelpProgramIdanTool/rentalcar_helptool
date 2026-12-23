"""Private operator follow-up, independent of supplier mail, settlement and vouchers."""
from django import forms
from quotes.date_widgets import DottedDateInput
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .attention import visible_bookings
from .models import BookingHistoryEvent, BookingNote, BookingTask, BookingTaskFile
from .workspace import PrivateDocumentField


class NoteForm(forms.ModelForm):
    class Meta:
        model = BookingNote
        fields = ['text']
        widgets = {'text': forms.Textarea(attrs={'rows': 2, 'dir': 'auto'})}


class TaskForm(forms.ModelForm):
    kind = forms.ChoiceField(choices=[('', 'Выберите тему'), *BookingTask.Kind.choices], label='Тема')
    file = PrivateDocumentField(required=False, label='Чек или документ', widget=forms.FileInput(
        attrs={'accept': '.pdf,.jpg,.jpeg,.png'}))

    class Meta:
        model = BookingTask
        fields = ['kind', 'description', 'due']
        labels = {'description': 'Что нужно сделать', 'due': 'Напомнить'}
        widgets = {
            'due': DottedDateInput(),
            'description': forms.Textarea(attrs={'rows': 2, 'dir': 'auto'}),
        }


def task_panel(request, booking):
    """Called under the booking row lock. Return a context or the post-save redirect."""
    action = request.POST.get('task_action')
    if not visible_bookings(request.user).filter(pk=booking.pk).exists():
        if action:
            raise Http404
        return {}
    note_form = NoteForm(request.POST if action == 'note' else None, prefix='note')
    if action == 'note':
        if note_form.is_valid():
            BookingNote.objects.create(
                booking=booking, text=note_form.cleaned_data['text'], created_by=request.user,
                supplier_name=booking.supplier.supplier_name, reservation=booking.supplier_booking_number,
                vehicle=booking.vehicle_group.supplier_display_name if booking.vehicle_group else '',
            )
            return redirect(reverse('quotes:booking_detail', args=[booking.pk]) + '#customer-notes')
        action = None
    today = timezone.localdate()
    tasks = list(booking.followups.select_related('created_by', 'resolved_by').prefetch_related('attachments'))
    target = None
    if action:
        if action not in ('create', 'save', 'resolve', 'reopen'):
            raise Http404
        if action != 'create':
            target = next((t for t in tasks if str(t.pk) == request.POST.get('task_id')), None)
            if not target or bool(target.resolved_at) != (action == 'reopen'):
                raise Http404
    create = TaskForm(request.POST if action == 'create' else None, request.FILES if action == 'create' else None,
                      initial={'due': today}, auto_id='new_%s')
    for task in tasks:
        task.editor = TaskForm(request.POST if task == target and action == 'save' else None,
            request.FILES if task == target and action == 'save' else None, instance=task,
            auto_id=f'task_{task.pk}_%s')
    if action:
        task = target
        if action == 'resolve':
            task.resolved_at = timezone.now()
            task.resolved_by = request.user
            task.outcome = request.POST.get('outcome', '').strip()
            if len(task.outcome) > 2000:
                raise Http404
            task.save(update_fields=['resolved_by', 'resolved_at', 'outcome'])
        elif action == 'reopen':
            task.resolved_at = task.resolved_by = None
            task.due = today
            task.save(update_fields=['resolved_at', 'resolved_by', 'due'])
        else:
            editor = create if action == 'create' else task.editor
            if editor.is_valid():
                task = editor.save(commit=False)
                if action == 'create':
                    task.booking, task.created_by = booking, request.user
                task.save()
                upload = editor.cleaned_data['file']
                if upload:
                    BookingTaskFile.objects.create(task=task, file=upload, filename=upload.name,
                                                   uploaded_by=request.user)
            else:
                task = None
        if task:
            booking.log_history(BookingHistoryEvent.EventType.NOTE, 'Booking follow-up ' + action,
                changes={'task_id': task.pk, 'operator_user_id': request.user.pk})
            return redirect(reverse('quotes:booking_detail', args=[booking.pk]) + '#followups')
    return {'note_form': note_form, 'order_notes': booking.customer_notes.all(),
            'new_task': create, 'today': today, 'pending_tasks': [t for t in tasks if not t.resolved_at],
            'finished_tasks': [t for t in tasks if t.resolved_at]}


@login_required
@require_GET
@never_cache
def download_task_file(request, pk, file_id):
    document = get_object_or_404(BookingTaskFile, pk=file_id, task__booking_id=pk,
                                 task__booking__in=visible_bookings(request.user))
    response = FileResponse(document.file.open('rb'), as_attachment=True, filename=document.filename)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response
