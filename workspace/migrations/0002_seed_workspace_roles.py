from django.db import migrations


# Ready-made roles for a workspace. Created only when a role of the same name does not
# exist yet, so nothing an admin already set up is ever overwritten.
#
# Reception needs the 'waiter' module too: a visit's invoice (cafe items, payment, split)
# is the open-bill screen, which restaurant/views.py guards with waiter:*. It also gets
# pos view/create so it can open its own shift and ring up a walk-in cafe sale.
ROLES = [
    {
        'name': 'استقبال',
        'description': 'يسجّل دخول وخروج الزوار، يضيف طلبات الكافيه على الفاتورة، يحصّل، يحجز الغرف ويبيع الاشتراكات.',
        'permissions': {
            'workspace': ['view', 'checkin', 'checkout', 'bookings', 'sell'],
            'waiter': ['view', 'create', 'edit', 'add_customer'],
            'pos': ['view', 'create'],
            'crm': ['view', 'create', 'edit'],
        },
    },
    {
        'name': 'باريستا',
        'description': 'يتابع شاشة تحضير الطلبات ويحدّث حالتها.',
        'permissions': {
            'kitchen': ['view', 'edit'],
        },
    },
    {
        'name': 'مدير مساحة العمل',
        'description': 'كل صلاحيات مساحة العمل والكافيه: تعديل الجلسات، الاشتراكات، الأسعار والتقارير.',
        'permissions': {
            'dashboard': ['view'],
            'workspace': ['all'],
            'waiter': ['all'],
            'kitchen': ['all'],
            'pos': ['all'],
            'sales': ['view', 'view_all', 'refund'],
            'financial': ['view'],
            'products': ['view'],
            'crm': ['all'],
        },
    },
]


def seed_roles(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    for r in ROLES:
        Role.objects.get_or_create(
            name=r['name'],
            defaults={'description': r['description'], 'permissions': r['permissions']},
        )


class Migration(migrations.Migration):

    dependencies = [
        ('workspace', '0001_workspace_module'),
        ('accounts', '0021_backfill_shift_checkboxes'),
    ]

    operations = [
        # Reverse is a no-op on purpose: a role may have been edited or assigned to users.
        migrations.RunPython(seed_roles, migrations.RunPython.noop),
    ]
