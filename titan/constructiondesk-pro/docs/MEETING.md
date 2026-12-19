# ConstructionDesk Pro - Design Meeting Record

This is a design record of decisions taken for the ConstructionDesk Pro 1.0.0
build. Participants are listed by role. It records what was decided and why;
it does not claim test results, customers or sales.

Participants: Product Lead, Core Engineer, CLI/Reports Engineer, Web Engineer,
Docs Engineer, QA, Security Reviewer.

## 1. Product shape

**Product Lead:** Small contractors keep asking the same money questions from
spreadsheets: what is the job worth after changes, what is invoiced, who is
late, what material is missing. The cloud suites answer them with a per-user
subscription and the contractor's data on someone else's server. We will do
the opposite: local-first, one SQLite file, no account, no telemetry, $49
one-time. If a feature needs a server, it is out of scope for 1.0.

**Core Engineer:** Then the stack is Python standard library only. SQLite is
in the standard library, argparse is in the standard library, http.server is
enough for a local dashboard. Zero runtime dependencies means the install
story is "Python 3.11 or newer" and nothing else, and there is no supply chain
to audit.

**QA:** Zero dependencies also means our tests run anywhere. Agreed, provided
the guards are in one service layer so CLI, web and CSV import cannot drift
apart.

Decision: local-first, no cloud, Python >= 3.11 standard library only, SQLite,
$49 one-time, MIT license.

## 2. Money as integer cents

**Core Engineer:** Every amount is stored as integer cents. Users type
decimals like `1250.50`; parsing converts the string to cents exactly, with at
most two decimal places. Floats never touch money, in storage, sums or CSV.
CSV money columns are integer cents with a `_cents` suffix so export and
import round-trip exactly.

**CLI/Reports Engineer:** JSON output will carry both `*_cents` integers and
formatted strings, so scripts never parse display text and never reintroduce
floats.

**QA:** I will test the awkward inputs: `0.01`, `999999.99`, three decimal
places (refused), thousands separators (refused), negative amounts where they
are not allowed.

Decision: integer cents everywhere; decimal input at the edges only.

## 3. Change orders and the revised contract

**Product Lead:** The classic dispute: extra work done on a verbal okay, then
an argument about whether the contract grew. Change orders get a workflow:
draft, submitted, approved, rejected. Only approved ones change the money.

**Core Engineer:** Revised contract is derived, never stored: contract value
plus the sum of approved change orders. Approved and rejected are terminal;
you cannot un-approve, you issue an offsetting change order, so the history
stays honest. Negative change orders are allowed for deductions.

**QA:** Edge case: approving a large negative change order after invoicing
could push the revised contract below what is already invoiced. Approval must
be refused in that case, and also if it would go below zero.

Decision: derived revised contract; approved-only adjustment; approval guards
against going below zero or below total invoiced.

## 4. Invoice cap and payments

**CLI/Reports Engineer:** Progress invoices get automatic sequential numbers,
INV-0001 and so on, never reused even after a void. The cap rule: total
non-voided invoiced for a project can never exceed the revised contract. The
refusal message must state how much room is left, otherwise users will guess.

**Product Lead:** And payments attach to a specific invoice, never to a vague
project balance, so arrears can name the exact unpaid document. Overpayment
is refused with the outstanding balance in the message. If a client genuinely
pays ahead, that is a deposit against the next progress invoice, recorded
when that invoice exists; we will not invent a credit-balance feature in 1.0.

**QA:** Voiding an invoice frees cap room but must be refused once payments
exist against it. Same for expenses: void with a reason, never delete, and
voided rows leave every total.

Decision: invoice cap against revised contract, sequential numbers, payments
per invoice with no overpayment, void-with-reason instead of deletion.

## 5. Tasks, dependencies and materials

**Core Engineer:** Tasks carry percent-complete progress and one optional
dependency in the same project. Dependency gating: progress above 0 is refused
until the dependency is at 100%, and pulling a dependency back below 100% is
refused while a dependent task has started. Cycles and self-dependency are
refused at creation.

**Product Lead:** Materials mirror the site: planned, received, used. On hand
is received minus used; you cannot use what has not arrived. Shortage means
still to receive (planned minus received), which is the number the buyer
needs before the crew runs out.

**QA:** I want the blocked state visible in the schedule report, not just a
refusal at entry time, and overdue flags on tasks, invoices and safety checks.

Decision: dependency gating both directions; material receive/use guards;
shortage defined as planned minus received.

## 6. Web dashboard and security

**Web Engineer:** The dashboard shows totals, projects, arrears and
shortages, with forms for everyday entry: clients, projects, tasks, expenses,
change orders, invoices, payments, safety checks and daily logs. The forms
call the same service layer as the CLI, so there is still one set of guards;
nobody can invoice past the revised contract from a browser either.

**Security Reviewer:** Conditions. Bind 127.0.0.1 by default and refuse a
non-loopback bind without a token. Token compared in constant time, supplied
by flag or environment variable, never baked into the Docker image. Session
cookie HttpOnly and SameSite=Strict, CSRF token on state-changing requests,
and a Host allowlist so a malicious website cannot DNS-rebind its way to the
local dashboard. Restrictive CSP, nosniff, frame denial, no-store on
authenticated pages, and escape every user-entered string in HTML. Plain HTTP
is for localhost or a trusted LAN only; we say so plainly instead of implying
internet safety.

**Web Engineer:** Accepted. The sign-in page is the only unauthenticated
page, which also gives Docker a health-check target that returns no data.

Decision: token-authenticated, loopback-first dashboard with CSRF, Host and
header protections as specified in SECURITY.md; all forms enforce the same
service-layer guards as the CLI.

## 7. CSV and spreadsheet safety

**CLI/Reports Engineer:** Export is one CSV per table; import validates
headers, foreign keys and domain rules in a single transaction, and
overwriting existing data needs an explicit `--replace`.

**Security Reviewer:** Contractors will open exports in spreadsheets. A client
name starting with `=` must not become a formula. Prefix cells starting with
`=`, `+`, `-`, `@`, tab or carriage return with a single quote on export.

Decision: transactional CSV import, formula escaping on export.

## 8. Packaging and honesty

**Docs Engineer:** The user guide must run end to end in order against a fresh
`demo.db` with IDs starting at 1, respecting the invoice cap, dependency
gating and no-overpayment rules, so a buyer can copy commands and see the
promised numbers: revised contract 128500.00, invoiced 55000.00, paid
40000.00, outstanding 15000.00.

**Product Lead:** Windows zip ships install.bat, run.bat and build-exe.bat.
No prebuilt EXE: the build machine is Linux without Wine, so we cannot produce
or test a genuine Windows binary there. The docs state that honestly and the
batch file builds it on the buyer's machine.

**QA:** Demo data is fictional and labelled as such, in the seed and in
examples/demo-data.json. No invented testimonials, results or sales anywhere
in the package.

Decision: $49 zip with docs, examples and Windows scripts; honest no-EXE note;
fictional demo data only.

## 9. Open items for later versions

- Deposits and credit balances, if buyers ask for them.
- Attachments (delivery notes, photos) with a managed folder next to the
  database.
- Richer dashboard editing (budget lines, materials) behind the same service
  guards.
