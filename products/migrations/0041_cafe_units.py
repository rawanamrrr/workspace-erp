"""Swap the old fabric units (متر / ياردة / رول) for cafe ones on the «وحدات القياس» page.
A fabric unit is only removed when no item uses it; the cafe units are added if missing."""
from django.db import migrations

FABRIC = ('MTR', 'YRD', 'ROLL')
CAFE = [('قطعة', 'PCS'), ('كيلوجرام', 'KG'), ('جرام', 'G'), ('لتر', 'L'), ('مللي', 'ML'),
        ('علبة', 'PACK'), ('كيس', 'BAG'), ('زجاجة', 'BOTTLE')]


def forwards(apps, schema_editor):
    Unit = apps.get_model('products', 'UnitOfMeasure')
    Product = apps.get_model('products', 'Product')
    for u in Unit.objects.filter(abbreviation__in=FABRIC):
        used = (Product.objects.filter(unit_measure=u.abbreviation).exists()
                or Product.objects.filter(sub_unit=u).exists())
        if not used:
            u.delete()
    have = set(Unit.objects.values_list('abbreviation', flat=True))
    for name, abbr in CAFE:
        if abbr not in have:
            Unit.objects.create(name=name, abbreviation=abbr)


class Migration(migrations.Migration):
    dependencies = [('products', '0040_product_track_stock_help')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
