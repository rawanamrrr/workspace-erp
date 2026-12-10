from django.db import migrations, models


def rename_untouched(apps, schema_editor):
    # Only the product's own default name; a place that typed its name keeps it.
    apps.get_model('settings', 'SystemSetting').objects.filter(shop_name='DigiFlow').update(shop_name='DigiSpace')


class Migration(migrations.Migration):
    dependencies = [('settings', '0024_clear_shop_return_policy')]

    operations = [
        migrations.AlterField(
            model_name='systemsetting', name='shop_name',
            field=models.CharField(default='DigiSpace', max_length=200, verbose_name='اسم المحل'),
        ),
        migrations.RunPython(rename_untouched, migrations.RunPython.noop),
    ]
