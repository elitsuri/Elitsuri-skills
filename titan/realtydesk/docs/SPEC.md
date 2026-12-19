# RealtyDesk — Functional Specification

## Entities

### Client
| Field | Type | Rules |
|---|---|---|
| name | text | required |
| phone | text | required, phone-shaped (`+` allowed) |
| kind | `buyer` / `renter` | buyers match sale listings, renters match rentals |
| budget_max | int ILS | required, positive; sale price or monthly rent |
| budget_min | int ILS | optional, must not exceed budget_max |
| areas | list of text | wanted areas/cities; empty = no preference |
| rooms_min / rooms_max | float | half-room steps; max 0 = unbounded |
| requirements | feature list | hard requirements (see Features) |
| status | `new`, `in_talks`, `viewed`, `negotiating`, `closed` | closed clients never match or appear in due lists |
| follow_up_date | date | optional |
| notes | text | optional |

### Property
| Field | Type | Rules |
|---|---|---|
| address | text | required |
| area / city | text | used for area matching |
| listing_type | `sale` / `rent` | |
| price | int ILS | positive; sale price or monthly rent |
| rooms | float | half-room steps, positive |
| floor / total_floors | int | floor must not exceed total when total set |
| owner_name / owner_phone | text | phone validated when present |
| features | feature list | |
| status | `active`, `sold`, `rented`, `archived` | only active properties match |

### Features
`parking, elevator, balcony, renovated, quiet, near_school, storage,
aircon, accessible, mamad, garden, furnished` — each with a Hebrew label
used in reasons, the web UI, and WhatsApp text.

## Matching
Hard rules (any failure = no match): kind/listing compatibility, client not
closed, property active, price at most 5% over budget, rooms inside the
wanted range, every required feature present.

Score (0-100, threshold 50): budget 30 (cheaper within budget scores more;
up to 5% over budget scores low with a warning; below budget_min warns),
area 25 (exact area or city hit; no preference = 15; miss = 0 + warning),
rooms 20 (exact minimum best), features 25 (all requirements present; no
requirements = 16). Each match carries Hebrew `reasons` and `warnings`.

Both directions use the same scorer: `matches_for_client`,
`matches_for_property`, `all_matches` (sorted by score desc).

## Follow-ups
States: `overdue` (< today), `today`, `upcoming` (within 7 days), `later`,
`none`, `closed`. The call-back list contains overdue + today (optionally
upcoming), sorted by date, then pipeline stage (negotiating first), then name.

## WhatsApp text
Per match: greeting with first name, location, rooms/floor, price (sale or
monthly rent wording), feature labels, a viewing invitation, optional agent
signature. The owner's phone is never included. Text only — never sent.

## Dashboard
Client totals, pipeline counts per status, active listings split sale/rent,
total matches, clients/properties with matches, open clients without a
match, overdue/due-today/upcoming counts, top 10 matches, call-back list.

## CSV
UTF-8 with BOM on export (Excel/Hebrew friendly). List fields joined by `;`.
Import validates every row through the domain model, imports good rows,
reports bad rows with line numbers, caps at 10,000 rows.

## Interfaces
CLI commands: `init, seed-demo, add-client, add-property, list-clients,
list-properties, set-client-status, set-follow-up, set-property-status,
delete-client, delete-property, matches, whatsapp, due, dashboard, report,
export, import, serve`. Web UI (Hebrew RTL): `/` dashboard, `/clients`,
`/properties`, `/matches`, `/due`, `/report`, `POST /login`, `POST /logout`,
`POST /clients`, `POST /properties`.
