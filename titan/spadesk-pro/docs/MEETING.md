# SpaDesk Pro — Team Meeting Transcript

Product planning session for the TITAN software line. Participants:
Product Lead (PL), Domain Engineer (DE), QA Lead (QA), Packaging (PK).
All names, businesses and data discussed are fictional.

---

**PL:** Next product in the Desk line: spas and wellness centers.
What makes a spa different from a salon or a yoga studio?

**DE:** Three things. First, safety: heat, deep pressure and prenatal
work have real contraindications, and therapists need certifications
that expire. Second, rooms are typed — a hammam ritual cannot happen
in a facial room, and couples treatments need a couples room plus two
therapists at once. Third, money shapes: treatment packages with
credits, gift cards, and retail oils on the shelf.

**PL:** So the booking engine has to refuse unsafe combinations, not
just overlapping ones.

**DE:** Exactly. Design: services declare required specialty,
required certification, required room type, contraindicated health
flags, and markers — couples, prenatal, heat, deep-pressure. Heat and
deep-pressure get built-in contraindication lists on top of whatever
the catalog says, defense in depth. Prenatal requires a pregnant
client and an unexpired prenatal certification; booking a prenatal
treatment for a non-pregnant client is refused as a catalog error
waiting to happen.

**QA:** Consent forms?

**DE:** Intake/consent signed date plus expiry, checked against the
appointment date. Configurable off for businesses that handle paper
forms. Allergies are tokens; add-ons carry allergen tags and a clash
blocks the booking.

**PL:** Packages and credits — same ledger pattern as the other Desk
products?

**DE:** Yes: grant/consume/refund/expire/forfeit/adjust, never
negative, earliest-expiring first, freeze within an allowance that
extends expiry. Credits are reserved at booking so two terminals
cannot promise the same last credit. Credit cost per service, so a
hammam ritual can cost two credits.

**QA:** Cancellation policy is where spas argue with clients. We need
it boring and predictable.

**DE:** Free window (default 24h), late fee, no-show fee,
spa-initiated and excused always refund in full. Settlement: void the
appointment invoice, refund money paid minus the fee, gift-card money
back to the card first, fee on its own invoice so revenue reports
stay clean. Late/no-show forfeits the reserved credits.

**PL:** Gift cards are the classic accounting trap.

**DE:** Issuing a card creates no invoice and no revenue — it's a
liability. Revenue lands when the card pays a real invoice. Cash
refunds are capped at cash actually paid, so nobody converts a gift
card into cash through a refund. Card refunds restore the card.

**QA:** Concurrency tests: last credit, last room slot, last stock
item, gift-card balance, invoice payment — two connections racing,
exactly one winner. Plus buffer conflicts, couples atomicity (second
therapist busy means no partial booking, no orphan invoice),
waitlist promotion skipping an ineligible entry, VAT round-half-up,
CSV formula injection, backup tampering.

**PK:** Packaging as usual: launcher, install/run/build-exe batch
files, English README, demo data with a fictional spa, read-only
localhost dashboard, JSON CLI with a clock override. Price band
$19–$49 per listings; final price set at the publish gate.

**PL:** Decisions recorded:

1. Safety rules are enforced in the service layer inside the same
   `BEGIN IMMEDIATE` transaction as the booking — never UI-only.
2. Money is integer cents, prices net of tax, VAT in basis points.
3. Credits reserved at booking; earliest-expiring package first.
4. Gift cards are a liability until redeemed.
5. Room capacity qualifies couples rooms; a room still hosts one
   appointment at a time.
6. Cleanup buffer may pass closing time; the treatment may not.
7. No deletes — deactivate, cancel, void, write off. Audit trail
   stays intact.

**QA:** And we ship only when the full suite is green and a smoke run
(seed, book, summary, dashboard) is recorded in the report.
