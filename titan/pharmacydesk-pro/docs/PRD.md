# PharmacyDesk Pro - Product Requirements Document

## 1. Overview

PharmacyDesk Pro is local-first management software for independent
pharmacies. It covers the daily operations of a small pharmacy -
catalogue, batch and expiry control, customers, prescriptions,
dispensing and sales, payments, purchasing, recalls, stock counts,
and reporting - in one self-contained application that runs on the
pharmacy's own computer.

- **Price:** $49 one-time.
- **Platform:** Python 3.11+, standard library only, SQLite storage.
- **Interfaces:** command line (`pharmacydesk`) and a local web UI
  (default port 8771).
- **Data:** one SQLite file owned by the pharmacy; no cloud required.

PharmacyDesk Pro is an operations tool. It is not medical advice and
not a substitute for regulated pharmacy systems where the law
requires them.

## 2. Target users

- Independent pharmacy owners who need expiry control and stock
  accuracy without a cloud subscription.
- Pharmacists and counter staff who dispense against prescriptions
  and need hard guards against over-dispensing and allergy conflicts.
- Small chains or clinics with an on-site dispensary that want a
  simple, auditable, offline-capable system.

## 3. Problems solved

1. **Expiry waste and risk** - batches expire unnoticed on shelves.
   PharmacyDesk Pro allocates stock FEFO (first-expiry, first-out),
   warns before expiry, and never sells an expired batch.
2. **Prescription errors** - dispensing without a valid prescription,
   beyond the prescribed quantity, or to the wrong customer. Every
   prescription-required or controlled item is checked against an
   active prescription belonging to the customer.
3. **Allergy conflicts** - a recorded allergy that matches a product
   name or manufacturer blocks the sale.
4. **Money drift** - floating-point rounding in totals and tax. All
   money is integer cents end to end.
5. **Lost audit trail** - deleted sales and edited history. Sales are
   voided, never deleted; every stock change writes a movement row.
6. **Stock blindness** - no reorder signal, no count discipline.
   Low-stock reports suggest order quantities; stock counts snapshot,
   record, and apply variances.

## 4. Functional requirements

### 4.1 Catalogue and suppliers
- Suppliers with contact details, lead time, and active flag.
- Products with unique SKU (case-insensitive), category, manufacturer,
  unit, price, cost, taxable, prescription-required, and controlled
  flags, plus a reorder point. Controlled implies
  prescription-required. Duplicate SKU is a conflict error.

### 4.2 Batches and stock
- Receive batches by lot and expiry date; receiving the same
  product + lot + expiry merges quantities.
- Sellable stock = active batches whose expiry date is today or
  later. A batch expiring today is sellable today.
- Quarantine and release batches; recall batches permanently.
- Manual stock adjustments with a mandatory reason and movement row.
- Stock counts: one draft at a time, snapshot expected quantities,
  record counted quantities, apply variances on completion.

### 4.3 Customers and prescriptions
- Customers with contact details, date of birth, and free-text
  allergies.
- Prescriptions with prescriber, issue and validity dates, items with
  quantity, dosage instructions, and refills.
- Lifecycle: active, partially dispensed, dispensed, expired,
  cancelled. Cancellation only before anything is dispensed. Refills
  only from dispensed status while refills remain. Bulk expiry of
  prescriptions past their validity date.

### 4.4 Sales, dispensing, and payments
- Multi-item sales; duplicate product lines merge.
- Prescription and controlled items require a valid prescription
  belonging to the customer, containing the product, with enough
  remaining quantity. Controlled items always require a customer.
- Allergy guard blocks conflicting sales.
- FEFO deduction across batches; one sale line per batch; movement
  type `sale`, or `dispense` when a prescription is attached.
- Tax computed on the taxable subtotal using a basis-point rate,
  rounded half up; total = subtotal + tax.
- Optional payment at sale time; later payments capped at the sale
  total; payments can be voided. Payment methods: cash, card,
  transfer, insurance, other.
- Voiding a sale restores stock only to batches still active and not
  expired; otherwise the quantity is written off with a reason.
  Payments remain visible so refunds owed are explicit: the balance
  of a voided sale is the negative of its non-voided payments.
- Any failure (for example insufficient sellable stock) rolls the
  whole sale back atomically.

### 4.5 Purchasing
- Purchase orders: draft, ordered, partially received, received,
  cancelled. Receiving an item creates or merges the corresponding
  batch and updates order status. Cancellation only before receipt.

### 4.6 Recalls
- Recall an active or quarantined batch with a reason; affected
  quantity is captured; recalled stock is never sellable and never
  returns to active. One open recall per batch. Recalls can be closed.

### 4.7 Reports
- Dashboard: active products, sellable units, inventory value,
  low-stock count, expiring-soon and expired batches, open recalls,
  active prescriptions, sales today and this month, arrears, open
  purchase orders.
- Low stock with suggested order quantity; expiry report with value
  at risk; sales report by category and top products; arrears with
  age; prescription status, expiring, and refillable lists; supplier
  summary; movement totals by type.

### 4.8 Data exchange
- CSV export and import for every table. Export neutralizes
  spreadsheet formula injection. Import is atomic, validates types,
  enums, dates, and foreign keys, rejects duplicate unique keys, and
  reports row errors. Importing sales does not deduct stock (this is
  documented behavior for migrations).
- Fictional demo data seed for evaluation on an empty database.

### 4.9 Interfaces
- CLI covering every workflow, with `--help` in English, money printed
  as decimal amounts, and clean `Error: ...` messages (exit code 1)
  instead of tracebacks.
- Local web UI: dashboard, products, batches, prescriptions, sales,
  reports, plus forms for adding products, receiving batches, adding
  customers, creating a single-item sale, adding payments, and
  quarantining batches.

## 5. Non-functional requirements

- **Exactness:** integer cents everywhere; no floats for money; dates
  are ISO `YYYY-MM-DD`; strict input validation with clear errors.
- **Atomicity:** every mutating operation runs in a transaction;
  partial writes never persist.
- **Security:** local-first; token authentication for the web UI;
  CSRF protection; strict security headers; HTML escaping; request
  body cap; non-localhost binding without a token is refused.
- **Portability:** standard library only; Windows install/run/
  build-exe scripts; Dockerfile; CI on every push.
- **Privacy:** no telemetry, no personal data in demo content, no
  network calls in normal operation.
- **Testability:** unit tests per module using `unittest`, runnable
  under both `pytest` and `unittest discover`.

## 6. Out of scope

- Medical advice, drug-interaction checking beyond the recorded
  allergy text match, and clinical decision support.
- Insurance claim submission, e-prescribing networks, and regulatory
  reporting integrations.
- Multi-branch synchronization and cloud hosting.
- Payment processing (payments are recorded, not charged).

## 7. Pricing and licensing

$49 one-time. MIT license, copyright TITAN Software Labs.
