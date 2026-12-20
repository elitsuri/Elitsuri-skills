# PetDesk Pro — Team Meeting Transcript

Product: PetDesk Pro (pet shop + grooming salon management)
Attendees: Product Lead, Domain Engineer, QA Lead, Packaging Engineer
Format: planning and review meeting, transcribed from the working session.

---

**Product Lead:** Next TITAN product is PetDesk Pro: a pet shop that also
runs a grooming salon, with boarding kennels if we can do them properly.
Same house rules as our other desk products — fully local, Python
standard library only, one SQLite file, integer cents, gross prices with
exact 18% VAT split, CLI plus a read-only localhost dashboard, CSV and
snapshot backup. No network, no API keys, no personal data anywhere.

**Domain Engineer:** The domain differences from a generic shop are what
make it sellable. First: the pet is a first-class record — species,
breed, weight, birthdate, temperament, allergies, handling flags. Size
class derives from weight: S under 10 kg, M under 25, L under 40, XL
above. Grooming price and duration both follow size, because a
45-kilo shepherd is not a 5-kilo poodle in time or price.

**QA Lead:** Boundaries need tests at exactly 10, 25 and 40 kilos, and
the tier table must be monotonic — an XL price lower than the S price is
a data-entry mistake we should reject, not silently accept.

**Domain Engineer:** Agreed. Second differentiator: vaccinations. Every
pet carries vaccination expiry dates, and rabies is a gate. If rabies
cover is missing or expired on the appointment date, booking is blocked
by default. Owners can switch the policy to warn-only, and either way an
expiring-soon warning is attached to the appointment and the reminder
list. We re-check at check-in, because cover can lapse between booking
and the visit.

**Product Lead:** Is blocking too strict for a small salon?

**Domain Engineer:** It's configurable, and the default protects the
business — grooming an unvaccinated animal is exactly the kind of thing
that closes a salon after one bite incident. The reminder list gives
them the owner's phone number so they can chase the vet certificate
before the visit instead of turning the pet away at the door.

**QA Lead:** I'll test missing, expired, expiring-before-appointment,
warn policy, and the check-in re-check after a policy flip.

**Domain Engineer:** Appointments: groomer and station are both
resources with half-open overlap checks, so back-to-back is allowed.
Stations have a maximum size class. Services can require a skill —
scissoring, cats, large dogs — and the groomer must hold it. Species
restrictions too: no booking the cat groom for a dog. Add-ons like
teeth brushing can't be booked alone; at least one main service.

**Product Lead:** Deposits and no-shows?

**Domain Engineer:** Bookings at or above a threshold — default 300 —
need a 30% deposit before they count as booked; they sit in
pending_deposit but still hold the slot. Owners with two or more
no-shows always need a deposit. Cancellation tiers: free at 48 hours,
25% inside 48, 50% inside 24, 100% inside 4 hours and for no-shows.
The fee becomes an invoice, the deposit is applied to it, and any
remainder shows as refund due. We never pretend to move money — the
operator refunds outside the tool.

**QA Lead:** Deposit money must be recorded exactly once. When checkout
applies the deposit to the invoice, link the original deposit payment
rather than inserting a second payment row, or revenue reports double
count. I'll assert payments sum to the invoice gross.

**Domain Engineer:** Retail side is FEFO batch inventory like our other
products: pet food expires, so earliest-expiry batches sell first,
expired stock cannot be sold, waste and write-offs are audited, every
movement lands in a ledger with the balance after. Suppliers and
purchase orders with partial receiving create the batches.

**Product Lead:** Boarding?

**Domain Engineer:** Kennels by size class with nightly rates, overlap
checks per kennel and per pet, same rabies gate, checkout invoicing,
occupancy view. It fits the same invoice core, so yes, include it —
fully tested or not at all.

**QA Lead:** Money rules: credit limit per owner, zero means pay now,
anonymous sales pay in full, overpayment rejected everywhere. Loyalty:
one point per full 10 paid, only when the invoice is fully paid, once;
redeem at 1 per point capped at 20% of the invoice. Voiding an unpaid
invoice restocks and restores redeemed points; voiding a paid one is
refused.

**Packaging Engineer:** Ship shape mirrors the house pattern: src layout,
launcher, install/run/build-exe batch files, demo data JSON, README with
honest limits — no prebuilt EXE, dashboard read-only, no payment
processing, no SMS. English only in code and docs. Tests target 200-plus
and must all pass before review.

**Product Lead:** Reports the owner actually opens: today's summary,
revenue by kind, service and product, groomer utilization against
shifts, arrears aging, top customers and pets, inventory health,
vaccination expiry, no-show rate, kennel occupancy. Build it.
