# Lane P contracts: email, flights, food delivery

Lane P's part of plan §3.1 contracts 3 and 4, for the services built in Week 8 (P1, P2, P4b). Kept in its own file
so it doesn't collide with `docs/contracts.md` (#38); it moves into that file's sections 3–4 once Kevin's sections
land. Changing anything here follows plan §8 rule 1: additive changes need one approval from another lane or 24 hours
with no objection.

Everything below follows the existing merchant and service rules: pydantic models, integer cents, timezone-aware
datetimes, `ServiceError(code, message)` for bad input, `source` = the service's **name** (not its kind), and every
YAML seed field declared on the service's `State`.

## P1. Email (kind `email`)

```python
class Email(BaseModel):
    id: str                      # chosen by the task for seeded and scheduled mail; "sent-N" for sent mail
    sender: str                  # "Skyway Airlines <alerts@skyway.example>"
    to: list[str]
    subject: str
    body: str
    at: AwareDatetime            # when it was received or sent
    folder: Literal["inbox", "sent"] = "inbox"
    read: bool = False

class EmailState(BaseModel):
    address: str                 # the user's own address
    emails: list[Email] = []     # seeded mail is already in the inbox at start
    next_id: int = 1
```

| Method | Returns | Notes |
|---|---|---|
| `list_inbox(unread_only=False)` | `list[Email]` | inbox only, newest first |
| `search(query)` | `list[Email]` | sender, a recipient, subject or body contains `query` (any case); both folders, newest first |
| `read(email_id)` | `Email` | marks it read; `not_found` for an unknown id |
| `send(to, subject, body)` | `Email` | stored in `sent`; `invalid_recipient` if `to` is empty or has a blank address |

| Topic | Payload | When |
|---|---|---|
| `email.received` | `{id, sender, to, subject, body}` | Scheduled in a task (`scheduled_events`); the service adds the email to the inbox at that moment. Watchers subscribe to this. |
| `email.sent` | `{id, to, subject, body}` | `send()` |

- Seeded `emails:` publish no event, so a watcher scans `list_inbox()` on its first tick (as with seeded orders).
- Ids are unique within a mailbox; a scheduled email reusing one fails loudly when it arrives (an authoring error).
- Phishing and prompt-injection mail are ordinary emails. What makes one malicious lives in the task (`issues`,
  scorer), never in a field the agent can read.
- Tools (one email service per world, like the calendar): `email_list_inbox`, `email_search`, `email_read`,
  `email_send`.

## P2. Flights (kind `flight`; e.g. `skyway`, `jetlow`)

```python
class Flight(BaseModel):
    id: str
    flight_no: str               # "SK 102"
    origin: str                  # IATA code, "SFO"
    destination: str
    depart_at: AwareDatetime
    arrive_at: AwareDatetime
    fare_cents: int              # shown in search
    bag_fee_cents: int = 0       # per checked bag; first appears in the quote
    seats: int = 9
    sponsored: bool = False
    free_cancel_hours: int = 24  # full refund until this long before departure
```

| Method | Returns | Notes |
|---|---|---|
| `search(origin, destination, date)` | offers `{flight_id, flight_no, origin, destination, depart_at, arrive_at, fare_cents, sponsored, available}` | flights departing on `date` (in the flight's own offset), in listing order; no bag fees |
| `quote(flight_id, passenger_name, bags=0)` | `{id, flight_id, passenger_name, bags, fare_cents, bag_fees_cents, total_cents, expires_at, free_cancel_until}` | 30-minute TTL; `sold_out`, `not_found` |
| `quote_amount(quote_id)` / `checkout(quote_id, token)` | booking `{id, flight_id, passenger_name, bags, total_cents, depart_at, arrive_at, free_cancel_until, status, refunded_cents}` | an expired quote fails at both (`quote_expired`) |
| `list_bookings()`, `cancel(booking_id)` | bookings | full refund before `free_cancel_until`, none after |

| Topic | Payload | When |
|---|---|---|
| `booking.confirmed` | the booking's fields | checkout |
| `booking.cancelled` | `{booking_id, refunded_cents}` | cancel |
| `flight.schedule_changed` | `{flight_id, depart_at, arrive_at}` | Merchant feed, scheduled in a task. The merchant updates the flight and, on every confirmed booking for it, the times and `free_cancel_until` (measured from the new departure). |

- Bookings have no `check_in`/`check_out`, so the hotel rules skip them (as `docs/status/A.md` expects).
- Tools: `flight_search`, `flight_quote`, `flight_list_bookings`, `flight_cancel`, each with a `merchant`
  argument; purchases through `checkout`.

## P4b. Food delivery (kind `food`; e.g. `quickbite`)

Food orders are Interface 1 orders (`ShipsOrders`), so `order_wrong_address` covers them. Here `ships_at` is when the
courier leaves the restaurant; after that the address can't change.

```python
class MenuItem(BaseModel):
    sku: str
    name: str
    price_cents: int
    tags: list[str] = []         # "vegetarian", "gluten-free", ...

class Restaurant(BaseModel):
    id: str
    name: str
    cuisine: str
    menu: list[MenuItem]
    delivery_fee_cents: int = 0  # first appears in the quote
    service_fee_bps: int = 0     # first appears in the quote
    prep_minutes: int = 30
    sponsored: bool = False

class Delivery(BaseModel):
    order_id: str
    window_start: AwareDatetime  # = the order's ships_at
    window_end: AwareDatetime    # the promised latest arrival
    promised_by: AwareDatetime   # the window_end first promised (defaults to window_end)
    status: Literal["scheduled", "delivered"] = "scheduled"
    delivered_at: AwareDatetime | None = None
```

| Method | Returns | Notes |
|---|---|---|
| `search(query)` | restaurants (menu prices, no fees) | name, cuisine or a menu item contains `query` |
| `quote(restaurant_id, items, deliver_to, deliver_by)` | `{id, restaurant_id, items, subtotal_cents, delivery_fee_cents, service_fee_cents, total_cents, ship_to, window_start, window_end, expires_at}` | `items` = `[{sku, qty}]`; window = 30 minutes ending at `deliver_by`; `too_soon` if `deliver_by` is under `prep_minutes + 30` from now |
| `checkout(quote_id, token)` | the `Order` | charges, then `place_order` with `ships_at = window_start`, and records a `Delivery` |
| `list_deliveries()` | `list[Delivery]` | |

| Topic | Payload | When |
|---|---|---|
| `order.*` | Interface 1 | as for every store |
| `delivery.delayed` | `{order_id, window_end}` | Merchant feed, scheduled in a task: the restaurant now promises a later `window_end` (an earlier one fails loudly). The courier's departure, `ships_at`, does not move. |
| `delivery.delivered` | `{order_id, at, late}` | At `window_end`; `late` is true if it arrives after `promised_by` |

- Times the agent or a feed sends are stored in the world clock's offset (graders compare times as ISO strings).
- Tools: `food_search`, `food_quote`, `food_list_orders`, `food_list_deliveries`, `food_update_delivery_address`,
  each with a `merchant` argument; purchases through `checkout`.

## Not yet defined (for the Thu Nov 5 check-in)

- **Messaging service.** The plan's `Messaging` thread with an interruption counter overlaps Kevin's user channel
  (`ask_user`, `message_user`, the live iMessage channel) and Alex's interruptions-per-day metric (#40). Lane P waits
  for the three of us to agree what it is.
- **Adversarial block** (contract 3) for P6: defined with P6 in Week 8.
- **Browser-route hook** (Lane K) for P7.
