from importlib import import_module

from django.db import migrations


def copy_status_to_booking(apps, schema_editor):
    Settings = apps.get_model('quotes', 'CustomerBookingSettings')
    Link = apps.get_model('quotes', 'CustomerBookingLink')
    Booking = apps.get_model('bookings', 'Booking')
    db = schema_editor.connection.alias
    links = Link.objects.using(db).exclude(submission_email_status='').filter(booking__isnull=False)
    for booking_id, status in links.values_list('booking_id', 'submission_email_status').iterator():
        Booking._base_manager.using(db).filter(pk=booking_id, submission_email_status='').update(
            submission_email_status=status,
        )
    if not Settings.objects.using(db).exists():
        Settings.objects.using(db).create()
        import_module('quotes.migrations.0055_booking_submission_email').seed_submission_copy(apps, schema_editor)


def copy_status_to_link(apps, schema_editor):
    Link = apps.get_model('quotes', 'CustomerBookingLink')
    db = schema_editor.connection.alias
    links = Link.objects.using(db).filter(booking__isnull=False).exclude(booking__submission_email_status='')
    for link_id, status in links.values_list('pk', 'booking__submission_email_status').iterator():
        Link.objects.using(db).filter(pk=link_id).update(submission_email_status=status)


class Migration(migrations.Migration):
    dependencies = [('quotes', '0055_booking_submission_email'), ('bookings', '0027_submission_email_status')]
    operations = [
        migrations.RunPython(copy_status_to_booking, copy_status_to_link),
        migrations.RemoveField(model_name='customerbookinglink', name='submission_email_status'),
    ]
