from django.db import migrations, models

OLD = 'البضاعة المباعة ترد وتستبدل خلال 14 يوم'


def clear_shop_line(apps, schema_editor):
    # The shop-era «goods returned within 14 days» line printed on every workspace
    # receipt. Only the untouched default is cleared; a policy the owner typed stays.
    apps.get_model('settings', 'SystemSetting').objects.filter(return_policy=OLD).update(return_policy='')


class Migration(migrations.Migration):
    dependencies = [('settings', '0023_single_workspace_profile')]

    operations = [
        migrations.AlterField(
            model_name='systemsetting', name='return_policy',
            field=models.TextField(blank=True, default='', verbose_name='سياسة الاسترجاع'),
        ),
        migrations.RunPython(clear_shop_line, migrations.RunPython.noop),
    ]
