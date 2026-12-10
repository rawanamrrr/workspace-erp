from django.urls import path

from . import views

app_name = 'restaurant'

urlpatterns = [

    # Cafe orders on a visit's bill (used by the reception screen) and paying them
    path('waiter/order/<int:order_id>/add-items/', views.waiter_add_items_no_table, name='waiter_add_items_no_table'),
    path('order-item/<int:item_id>/void/', views.void_order_item, name='void_order_item'),
    path('order/<int:order_id>/void/', views.void_order, name='void_order'),
    path('order/<int:order_id>/close/', views.close_check, name='close_check'),
    path('order/<int:order_id>/split-pay/', views.split_order_pay, name='split_order_pay'),

    # Realtime fallback fingerprint polled by base.html's window.LiveRefresh — see
    # restaurant.views.live_token for why the websocket layer alone isn't enough.
    path('live-token/', views.live_token, name='live_token'),



    # Reports
    path('reports/category-sales/', views.category_sales_report, name='category_sales_report'),
    path('reports/product-sales/', views.product_sales_report, name='product_sales_report'),
    path('reports/raw-material-usage/', views.raw_material_usage_report, name='raw_material_usage_report'),

    # Recipe (optional BOM per product, optionally per-size)
    path('menu/recipes/', views.menu_recipe_list, name='menu_recipe_list'),
    path('product/<int:product_id>/recipe/', views.recipe_edit, name='recipe_edit'),

    # Sub-recipes (وصفات فرعية) — reusable batch recipes pulled into product recipes
    path('menu/subrecipes/', views.subrecipe_list, name='subrecipe_list'),
    path('menu/subrecipes/add/', views.subrecipe_edit, name='subrecipe_create'),
    path('menu/subrecipes/<int:pk>/edit/', views.subrecipe_edit, name='subrecipe_edit'),

    # Modifier groups (مستوى السكر، إضافات...) — fixed-choice options for a menu item
    path('modifiers/', views.modifier_group_list, name='modifier_group_list'),
    path('modifiers/add/', views.modifier_group_create, name='modifier_group_create'),
    path('modifiers/<int:pk>/edit/', views.modifier_group_update, name='modifier_group_update'),
    path('modifiers/<int:pk>/delete/', views.modifier_group_delete, name='modifier_group_delete'),
    path('modifiers/option/<int:modifier_id>/recipe/', views.modifier_recipe_edit, name='modifier_recipe_edit'),
]
