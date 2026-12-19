from django.db import migrations


def add_car_free_guide(apps, schema_editor):
    Configuration = apps.get_model('partners', 'PortalConfiguration')
    configurations = Configuration.objects.using(schema_editor.connection.alias)
    config = configurations.first() or configurations.create()
    content = dict(config.content or {})
    guides = content.setdefault('child_seat_guides_when_uploaded', {})
    guides.setdefault('Car Free', [
        'Car Free', 'private:Car_Free_Child_Seat.pdf', 'Car-Free-child-seats.pdf',
    ])
    config.content = content
    config.save(update_fields=['content'])


class Migration(migrations.Migration):
    dependencies = [('partners', '0013_kaizen_vehicle_age')]
    operations = [migrations.RunPython(add_car_free_guide, migrations.RunPython.noop)]
