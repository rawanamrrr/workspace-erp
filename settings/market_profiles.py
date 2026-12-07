"""Store profile — single source of truth for terminology and product-form exposure.

This system is a workspace management system with an in-house cafe. It used to serve several
shop types (clothes / pharmacy / electronics / grocery / cafe); those were collapsed into ONE
fixed profile, so nothing here depends on a stored "market type" any more.

Templates/forms/views read the profile via the `market_profile` context processor
(exposed as `mp`), e.g. `mp.terms.cost_label`.
"""

WORKSPACE_KEY = 'workspace'

WORKSPACE_PROFILE = {
    'key': WORKSPACE_KEY,
    'label': 'مساحة عمل وكافيه',
    'icon': 'fa-building-user',
    # Terminology shown across product form / cashier / receipts.
    'terms': {
        'cost_label':      'تكلفة التحضير',
        'retail_label':    'سعر البيع',
        'wholesale_label': 'نص جملة',
        'unit_label':      'وحدة البيع',
        'pieces_label':    'كود الصنف',
        'pieces_hint':     'كود الصنف داخل نطاق القسم',
        'specs_label':     'بيانات الصنف',
    },
    # Optional product fields. Only the cafe item block is exposed.
    'show': {
        'cafe_specs':         True,   # calories / allergens / serve temperature
        'sizes':              False,
        'pieces_per_package': False,
        'wholesale_price':    False,
        'weighted':           False,
    },
    'default_unit': 'PCS',
    'image_prefix': 'مشروب أو طبق ',
    'features': ['tables', 'kds', 'modifiers', 'recipes'],
}

MARKET_PROFILES = {WORKSPACE_KEY: WORKSPACE_PROFILE}

# The only value SystemSetting.market_type may hold.
MARKET_TYPE_CHOICES = [(WORKSPACE_KEY, WORKSPACE_PROFILE['label'])]

DEFAULT_MARKET = WORKSPACE_KEY

# Licensing keeps accepting the store types older licenses were signed with: the stored
# store_type is part of the license signature (licensing.models.SystemLicense), so those
# values must never be rewritten. They no longer change how the system behaves.
LICENSE_STORE_TYPE_CHOICES = MARKET_TYPE_CHOICES + [
    ('cafe', 'كافيه ومطعم'),
    ('clothes', 'ملابس وأقمشة'),
    ('pharmacy', 'صيدلية'),
    ('electronics', 'إلكترونيات'),
    ('grocery', 'بقالة وسوبرماركت'),
    ('general', 'متجر عام'),
]


def get_market_profile(market_type=None):
    """Return the store profile. The argument is ignored (kept for older callers)."""
    return WORKSPACE_PROFILE
