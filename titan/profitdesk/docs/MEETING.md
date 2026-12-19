# ProfitDesk - Team Design Meeting Transcript

Attendees: Product Lead (PL), Domain Engineer (DE), Web Engineer
(WE), QA Lead (QA). Topic: design sign-off for ProfitDesk v1.0.
All names are roles; the demo data discussed is fictional.

PL: Sellers keep asking one question: after everything, do I make
money on this product, and how much can I spend on ads? That is the
whole product. Per product, per order, no fluff.

DE: Then the model has to be explicit. Inputs are gross amounts as
paid, including VAT. Authorized dealer: divide revenue and costs by
1.18, modelling reclaimable input VAT. Exempt dealer: face value.
One divisor switch, everything else identical, so both regimes share
one code path and one test matrix.

QA: And the rounding? If the breakdown does not add up on paper,
sellers will not trust it.

DE: Each component is quantized to agorot before summing. The
printed lines always sum exactly to the printed profit. Floats are
rejected at the boundary; Decimal everywhere; SQLite stores TEXT.

PL: Returns. Sellers feel returns as lost shipping and lost ads, but
the product comes back.

DE: Expected-value model: revenue and product cost scale by
one-minus-returns, fulfilment and acquisition are sunk. Conservative
and explainable in one sentence in the guide.

WE: Ad ceiling is the headline number. Max ad spend gross, so it
compares with what the ad platform charges, and minimum ROAS as
gross over gross. Negative max means it loses money even with free
ads - we show the negative number instead of hiding it, and minimum
ROAS becomes "none".

QA: Traffic light thresholds?

PL: Green at 20% margin, yellow from 5%, red below. Simple,
memorable, documented. No configuration in v1; thresholds are
constants with boundary tests.

WE: Web UI is Hebrew RTL, no JavaScript. What-if is a server
round-trip preview, so the browser never computes its own numbers.
Token auth like the sibling products: environment-only token,
session cookie, CSRF HMAC, Host allowlist, strict CSP.

QA: Test plan: hand-verified examples for both VAT modes, returns,
payment fee, platform spread, break-even at exactly max ad spend,
traffic-light boundaries, store persistence, CSV round-trip with
atomic failure, CLI end-to-end, and web auth over real HTTP.
Target: well over 100 tests, all passing.

PL: Demo data must be obviously fictional and seeding must refuse
to clobber a real catalogue. CSV backup includes settings so a
restore is complete.

DE: Agreed. One open modelling note for the guide: foreign ad
platforms may not charge VAT; we document entering the
VAT-inclusive equivalent rather than adding a per-cost VAT flag in
v1.

PL: Sign-off. Build it, test it, package it. Price point for the
listing: $29.
