"""Workspace conversion, phase 1: clean up after apps that were deleted from the project.

The `shipping` and `camera_view` apps no longer exist, so Django will never touch their
tables again. They must not be left behind: `shipping_shipment` holds a foreign key to
`sales_order`, which would block deleting any order that once had a shipment.

Also folds the removed "delivery" order type into "takeaway" so no stored order is left
holding a value the model no longer offers.
"""
from django.db import migrations

REMOVED_APPS = ('shipping', 'camera_view')
# Children first, so no foreign key ever points at a table that is already gone.
REMOVED_TABLES = (
    'shipping_shipmentlog',
    'shipping_shipment',
    'shipping_shippingcompany',
    'camera_view_camera',
)


def drop_removed_app_tables(apps, schema_editor):
    connection = schema_editor.connection
    cascade = ' CASCADE' if connection.vendor == 'postgresql' else ''
    existing = set(connection.introspection.table_names())
    for table in REMOVED_TABLES:
        if table in existing:
            schema_editor.execute(
                f'DROP TABLE {schema_editor.quote_name(table)}{cascade}'
            )

    # Their content types (and, by cascade, their permissions) and migration history.
    ContentType = apps.get_model('contenttypes', 'ContentType')
    ContentType.objects.filter(app_label__in=REMOVED_APPS).delete()
    placeholders = ', '.join(['%s'] * len(REMOVED_APPS))
    with connection.cursor() as cursor:
        cursor.execute(
            f'DELETE FROM django_migrations WHERE app IN ({placeholders})', list(REMOVED_APPS)
        )


def fold_delivery_into_takeaway(apps, schema_editor):
    Order = apps.get_model('sales', 'Order')
    Order.objects.filter(order_type='delivery').update(order_type='takeaway')


class Migration(migrations.Migration):

    dependencies = [
        ('contenttypes', '0002_remove_content_type_name'),
        ('auth', '0012_alter_user_first_name_max_length'),
        ('admin', '0003_logentry_add_action_flag_choices'),
        ('sales', '0054_expense_add_advance_category'),
    ]

    operations = [
        migrations.RunPython(drop_removed_app_tables, migrations.RunPython.noop),
        migrations.RunPython(fold_delivery_into_takeaway, migrations.RunPython.noop),
    ]
