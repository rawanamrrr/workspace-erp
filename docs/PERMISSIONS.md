# Permission Matrix (Phase 3.1)

RBAC is enforced via `@require_permission(module, action)` (see `accounts/permissions.py`).
Master accounts (`profile.is_master`) and Django superusers bypass all checks.

Permission data lives on **Role.permissions** (JSON) and **UserProfile.direct_permissions**,
merged by `UserProfile.get_all_permissions()`. A module key with action `all` grants every
action in that module.

## Modules & actions now enforced

| Module | Actions | Applied to |
|--------|---------|-----------|
| `pos` | view, create | POS screens, checkout, shift open/close/print |
| `sales` | edit, delete, refund | edit invoice, void invoice, refund — **managers only** |
| `financial` | view, manage | view = dashboards/accounts/transactions/statements; manage = create accounts, withdrawals, add transactions, salaries, deals |
| `crm` | view, create, edit, delete | customer screens; pay-debt requires `edit`; delete requires `delete` |
| `shipping` | view, edit | shipping dashboard/labels = view; create/update/delete = edit |
| `products` | view, add, edit | (pre-existing) product/inventory management |
| `dashboard` | view | (pre-existing) |
| `users` | view, create, edit, delete | (pre-existing) account management |
| `settings` | view | (pre-existing) |

## Workspace module (`workspace`)

Every action `workspace/views.py` checks has its own tick-box on the role / user screen
(الصلاحيات → «مساحة العمل (الجلسات والحجوزات)»), so reception can run the floor without
being able to change prices, undo a closed visit or see revenue.

| Action | Tick-box label | What it unlocks |
|--------|----------------|-----------------|
| `view` | (module access) | The live floor board, a visit's page (read only), visit history, customer search |
| `checkin` | تسجيل دخول / إيقاف / نقل | Open the reception screen, «بدء الآن», register a new customer there, start a booked visit («وصل — بدء الآن»), pause / resume, move to another place, add or remove a person, attach a subscription |
| `checkout` | إنهاء الجلسة والحساب | «إنهاء وحساب»: close the time and put it on the visit's bill |
| `manage_sessions` | تعديل وقت الخروج / إعادة فتح / إلغاء جلسة | Type a different leaving time at checkout, reopen a closed visit, cancel a visit |
| `bookings` | الحجز لموعد لاحق (إنشاء / تعديل / إلغاء) | Open the reception screen, book a later time, edit / cancel a booking, mark «لم يحضر» |
| `sell` | بيع وتجديد الاشتراكات والباقات | Customer subscriptions list and page, sell, renew |
| `manage_subscriptions` | تجميد / تعديل / إيقاف اشتراك | Freeze / unfreeze, adjust hours, cancel, reactivate |
| `setup` | إعداد المساحات والخطط والأسعار | Spaces (type, capacity, hourly rate, per-person or whole-space, bookable) and plans |
| `reports` | تقارير مساحة العمل | Workspace revenue / occupancy reports |

Notes:

- **The reception screen opens with `checkin` OR `bookings`.** It is one screen for both
  jobs; what a person can do on it still follows the table (check-in-only staff see
  today's bookings and can start them, but the «حجز لموعد لاحق» button and the
  edit / cancel buttons are hidden and the server refuses them).
- **Cafe items on a visit** go through the bill screen, which needs `waiter.view`
  (the «طلب كافيه» button is hidden without it). **Taking payment** uses the normal
  invoice permissions (`pos`).
- Suggested roles: *Reception* = `view, checkin, checkout, bookings, sell` + `waiter.view`
  + `pos.view, pos.create`. *Floor manager* = reception + `manage_sessions,
  manage_subscriptions, reports`. *Owner / admin* = also `setup`.

## Design rules

- **Destructive / money-moving actions** (`sales.delete`, `sales.refund`, `sales.edit`,
  `financial.manage`) are intentionally NOT granted to any current cashier role, so only
  owners (superusers/master) can perform them. Create a manager Role with these actions to
  delegate without giving superuser.
- **Cashiers keep**: `pos.view`, `pos.create` (sell + shift). They lost the ability to
  delete invoices, issue refunds, and view profit — which they previously had implicitly
  because those views were unprotected.
- **Server-side warehouse restriction**: checkout rejects a warehouse the cashier is not
  assigned to (`UserProfile.allowed_warehouses`), not just hidden in the dropdown.

## Suggested manager role JSON

```json
{
  "pos": ["view", "create"],
  "sales": ["edit", "delete", "refund"],
  "financial": ["view", "manage"],
  "crm": ["view", "create", "edit", "delete"],
  "shipping": ["view", "edit"],
  "products": ["view", "add", "edit"],
  "dashboard": ["view"]
}
```

## Follow-ups (later phases)

- Remove `@csrf_exempt` from POS AJAX endpoints once the frontend sends the CSRF token
  (kept for now to avoid breaking the live POS without browser testing).
- Per-user operational flags (max discount %, sell below cost, backdate) — Phase 3.2.
- Approval workflow for refunds/voids above a threshold — Phase 3.4.
