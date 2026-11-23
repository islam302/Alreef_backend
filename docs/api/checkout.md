# Checkout

Base path: `/api/v1/checkout/`

Source: `apps/checkout/{urls,views,serializers,services}.py`. Both endpoints serve signed-in customers (body below) **and guests** (see [Guest checkout](#guest-checkout)). A request carrying a valid Bearer token always takes the signed-in path.

## Why totals are always server-computed

`CheckoutSummaryView` and `CheckoutCreateView` share the exact same `calculate_totals()` function (`apps/checkout/services.py`). The frontend never computes or sends prices/totals — it only sends *choices* (address, shipping method, payment method, coupon code); the backend is the sole source of truth for money math (spec §36), which also means the summary preview and the final order total can never disagree as long as cart contents/address/method are unchanged between the two calls.

## Request body — both endpoints

`CheckoutInputSerializer`:

| Field | Type | Required | Notes |
|---|---|---|---|
| `address_id` | int | yes | must belong to `request.user` (`apps.users.models.Address`) |
| `shipping_method_id` | int | yes | must resolve to an available `ShippingMethod` for the address's governorate (`docs/api/shipping.md`) |
| `payment_method` | string | yes | one of `card \| mobile_wallet \| instapay \| cod`. **Do not hard-code this list** — ask `GET /payments/methods/`, which returns only the methods this installation can actually complete. An unavailable method is a 400 `PAYMENT_METHOD_NOT_AVAILABLE`. |
| `coupon_code` | string | no | applied on top of/instead of any coupon already on the cart |
| `notes` | string | no | free-text order note, max 500 chars |

```json
{
  "address_id": 12,
  "shipping_method_id": 2,
  "payment_method": "cod",
  "coupon_code": "WELCOME10",
  "notes": "Please call before delivery."
}
```

## POST /api/v1/checkout/summary/

Preview-only — **no side effects** (no order, no stock reservation, no cart mutation). Safe to call repeatedly as the user changes address/shipping/payment/coupon in the UI.

Response (`CheckoutTotalsSerializer`), all money fields as decimal strings:

```json
{
  "success": true, "message": "Success",
  "data": {
    "subtotal": "900.00",
    "coupon_discount": "90.00",
    "promotion_discount": "0.00",
    "tax_total": "0.00",
    "shipping_total": "45.00",
    "cod_fee": "15.00",
    "grand_total": "870.00",
    "currency": "EGP",
    "free_shipping": false,
    "free_shipping_threshold": "1000.00",
    "free_shipping_remaining": "100.00"
  },
  "errors": null
}
```

Totals breakdown (`apps/checkout/services.py:calculate_totals`):
1. `subtotal` = sum of cart line totals (`unit_price_snapshot × quantity`)
2. `promotion_discount` = automatic promotions engine result (`apps.promotions.services.compute_promotions_for_items`) — may also flag `free_shipping`
3. `coupon_discount` = if `coupon_code` given, computed via `apps.coupons.services.compute_discount`; a coupon of `discount_type=free_shipping` also forces `free_shipping=true`
4. The discounts are capped at the subtotal — `promotion_discount` first, `coupon_discount` takes what is left — so `coupon_discount + promotion_discount ≤ subtotal`, and `discounted_subtotal = subtotal − coupon_discount − promotion_discount` (never below 0). The stored discounts are the capped ones, so the order always reconciles.
5. `tax_total` = VAT on what the customer actually pays for each line. The order-level discounts are allocated across the lines they apply to (a scoped coupon/promotion only over its own products) in proportion to the line totals, rounded to piastres with the remainder on the last line; each line then pays `(line_total − its discount share) × EGYPT_VAT_RATE` (default 14%, rounded per line) **only** if its product has `tax_category=standard` (`zero_rated`/`exempt` contribute 0). Each order item stores its share in `discount_amount` and its VAT in `tax_amount`; a return refunds `(line_total − discount_amount + tax_amount)` pro rata to the quantity returned, capped at what was captured.
6. `shipping_total` = quote from `apps.shipping.services.get_quote_for_method` for the chosen method + address governorate, unless `free_shipping` is true (then 0)
7. `cod_fee` = flat `COD_FEE_AMOUNT` (default 15.00 EGP) only when `payment_method=cod`; raises if COD is disabled server-side
8. `grand_total = discounted_subtotal + tax_total + shipping_total + cod_fee`

`free_shipping_threshold` is the chosen rate's threshold (`null` when it has none). The rate turns free when the **gross `subtotal`** (step 1, before coupon/promotion discounts, VAT and the COD fee) is `>=` it. `free_shipping_remaining = max(threshold − subtotal, 0)`, `"0.00"` once delivery is free by any route (threshold met, `free` rate, free-shipping promotion/coupon); `null` with the threshold. `free_shipping` stays the promotion/coupon flag only. The COD fee is charged even when delivery is free.

Every amount is printed with two decimals (`"0.00"`, never `"0"`), the same shape as the created order.

Errors: `CART_EMPTY` (400), `ADDRESS_NOT_FOUND` (404), `SHIPPING_METHOD_NOT_FOUND` (404), `SHIPPING_UNAVAILABLE` (409), `INVALID_COUPON` / `COUPON_EXPIRED` / `COUPON_USAGE_LIMIT_REACHED` / `COUPON_MINIMUM_NOT_MET` / `COUPON_NOT_APPLICABLE`, `PAYMENT_PROVIDER_UNAVAILABLE` (503, COD disabled).

## POST /api/v1/checkout/

Creates the `Order`. **Requires the `Idempotency-Key` header** (see `docs/api/errors.md` for the general contract). Throttle scope `checkout` (**30/min**).

### Why Idempotency-Key is mandatory here

Placing an order has real side effects — it reserves stock, creates immutable order/line-item snapshots, and (for non-COD methods) round-trips to a payment provider. A dropped response on a flaky mobile connection must never let the client's automatic retry create a second order for the same purchase. The client should generate one UUID per checkout attempt and resend it unchanged on retry; the server replays the exact stored response for a repeated key + identical body, and returns `IDEMPOTENCY_KEY_CONFLICT` (409) if the same key is reused with a **different** body, or if the original request is still in flight.

```
POST /api/v1/checkout/
Idempotency-Key: 8f14e45f-ceea-467e-b4bd-e5b3f6b7c34d
Content-Type: application/json

{ "address_id": 12, "shipping_method_id": 2, "payment_method": "cod", "coupon_code": "WELCOME10" }
```

What happens server-side (`apps/checkout/services.py:create_order_from_cart`), inside one DB transaction:
1. Recompute totals (same `calculate_totals` as the summary endpoint) — if the cart is empty, aborts with `CART_EMPTY`.
2. Create the `Order` with immutable snapshots of the address, customer contact info, and all totals — later changes to the product catalog, addresses, or prices never retroactively affect this order.
3. Reserve stock per line item (`apps.inventory.services.reserve_stock`) and create `OrderItem` rows with their own price/name/SKU snapshots.
4. Create a `Payment` via the provider mapped from `payment_method` (see `docs/api/payments.md` for which providers are actually wired up; unsupported/unimplemented providers surface as `PAYMENT_PROVIDER_UNAVAILABLE`).
5. Mark the cart `status=converted`.
6. If `payment_method=cod`, immediately mark the payment `captured` — this also transitions the order `pending → confirmed`, consumes the stock reservation, records coupon usage, and fires order/payment confirmation emails.

Success `201` (`CheckoutResultSerializer`):

```json
{
  "success": true,
  "message": "Order created.",
  "data": {
    "order": {
      "id": 331, "order_number": "ORD-20260814-00042", "status": "confirmed", "currency": "EGP",
      "customer_name": "Sara Mostafa", "customer_email": "sara.mostafa@example.com", "customer_phone": "+201001234567",
      "shipping_address_snapshot": { "label": "home", "full_name": "Sara Mostafa", "phone": "+201001234567", "governorate": "Cairo", "city": "Nasr City", "district": "Nasr City", "street": "Makram Ebeid St.", "building": "12", "floor": "4", "apartment": "9", "landmark": "Near City Stars", "postal_code": "11371", "notes": "" },
      "shipping_method_name": "Standard", "shipping_method_name_ar": "توصيل عادي", "payment_method": "cod",
      "subtotal": "900.00", "coupon_code": "WELCOME10", "coupon_discount": "90.00", "promotion_discount": "0.00",
      "loyalty_discount": "0.00", "gift_card_amount_used": "0.00", "store_credit_amount_used": "0.00",
      "tax_total": "0.00", "shipping_total": "45.00", "cod_fee": "15.00", "grand_total": "870.00",
      "notes": "Please call before delivery.", "cancel_reason": "",
      "items": [ { "id": 900, "product": 101, "variant": 501, "product_name_snapshot": "Sidr Honey", "variant_name_snapshot": "500g", "sku_snapshot": "HNY-SDR-001-500G", "unit_price": "450.00", "quantity": 2, "discount_amount": "0.00", "tax_amount": "0.00", "line_total": "900.00" } ],
      "status_history": [ { "from_status": "", "to_status": "pending", "note": "", "created_at": "2026-08-14T10:20:00Z" }, { "from_status": "pending", "to_status": "confirmed", "note": "", "created_at": "2026-08-14T10:20:01Z" } ],
      "confirmed_at": "2026-08-14T10:20:01Z", "shipped_at": null, "delivered_at": null, "cancelled_at": null,
      "created_at": "2026-08-14T10:20:00Z"
    },
    "payment": {
      "id": 210, "provider": "cod", "status": "captured",
      "redirect_url": "", "iframe_url": "", "provider_reference": ""
    }
  },
  "errors": null
}
```

For a non-COD `payment_method` whose provider is actually implemented, `payment.status` would be `pending`/`authorized` and `redirect_url`/`iframe_url` would carry the gateway's hosted checkout URL for the frontend to redirect the customer to; the client then polls `GET /api/v1/payments/{id}/status/` (see `docs/api/payments.md`). **As of this writing only `cod` completes end-to-end** — see `docs/api/payments.md` for the status of the other gateways.

Errors (in addition to the summary endpoint's list): `IDEMPOTENCY_KEY_REQUIRED` (400, header missing), `IDEMPOTENCY_KEY_CONFLICT` (409), `INSUFFICIENT_STOCK` / `NO_VALID_BATCH` (409, stock reservation failed), `PAYMENT_FAILED` (402, provider rejected payment creation), `PAYMENT_PROVIDER_UNAVAILABLE` (503, unimplemented/disabled provider — the whole order creation is rolled back).


## Guest checkout

Customers can order without an account. A request with no Bearer token is a guest request: the cart is the one on the Django session cookie (`credentials: 'include'`), and the body carries contact details and an inline address instead of `address_id`. Same cart lock, same server-computed totals, same coupon rules, same `checkout` throttle, same mandatory `Idempotency-Key`. Switch off with `GUEST_CHECKOUT_ENABLED = False` (guests then get 401, as before).

`POST /api/v1/checkout/` — `GuestCheckoutInputSerializer`:

```json
{
  "contact": {"full_name": "Mona Ali", "phone": "01001234567", "email": "mona@example.com"},
  "address": {"governorate": 1, "city": 4, "district": "", "street": "12 Tahrir St", "building": "3",
              "floor": "", "apartment": "", "landmark": "", "postal_code": "", "notes": ""},
  "shipping_method_id": 2,
  "payment_method": "cod",
  "coupon_code": "",
  "notes": ""
}
```

* `contact.phone` is required (Egyptian numbers in any common form; stored as E.164). `contact.email` is optional — without it the guest gets no emails.
* `address.governorate` / `address.city` are ids (active only); the city must be in the governorate. The address is **not** saved to any address book.
* Sending `address_id` as a guest is refused with 404 `ADDRESS_NOT_FOUND` — guests can never name a saved address.
* A coupon's per-customer limit is counted per **phone** for guests (every order placed with that phone).

The 201 response is the usual `{order, payment}` plus **`access_token`**: a signed token for this one order, shown once. Keep it (the storefront keeps it in the browser) — it is how the guest gets back to the order: `POST /api/v1/orders/lookup/` (see `docs/api/orders.md`).

`POST /api/v1/checkout/summary/` for a guest takes `governorate` (id), `shipping_method_id`, `payment_method`, `coupon_code`, and optionally `phone` (so the coupon's per-customer limit is checked before ordering).

Online payment: the gateway return page (`/order/payment-return`) is account-only today, so the storefront offers guests only the methods that do not redirect (COD, InstaPay transfer). The API itself does not restrict methods for guests, and a guest can follow a payment through the lookup endpoint with their token, which reconciles an open payment with the gateway the same way `GET /payments/{id}/status/` does.

## Coupon uses are reserved at checkout

The coupon's use (`CouponUsage`) is written when the order is created, inside the same transaction that locks the coupon row — not when it is confirmed. A pending card or InstaPay order therefore counts against `usage_limit` and `per_user_limit` while the customer is paying. Cancelling the order (customer, staff, or the unpaid-order sweep) releases the use.
