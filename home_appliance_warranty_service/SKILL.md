# Home Appliance Warranty & Service

Use this skill when a home appliance breaks, when the user asks about a
warranty, receipt, service provider or technician for an appliance, when a
new appliance is bought or installed, or when checking which warranties are
about to expire.

## Start from the registry, never from memory

- Read the appliance registry before you answer. For the owner it is
  `~/workspace/your_files/home-appliances-service-registry.md`; the machine
  readable copy is a JSON registry in the format of
  `examples/registry.example.json`. If the two disagree, the receipt wins.
- Every field is either verified from a receipt, warranty certificate or the
  appliance's own model sticker, or marked missing. Never invent a model,
  serial number, purchase date, warranty end date or service phone number.
- When a receipt is missing, search the connected mailbox first (brand,
  model, seller, and Hebrew terms such as קבלה, חשבונית, אחריות, הזמנה),
  save the PDF, and extract seller, order/invoice number, date, price and
  service provider into the registry in the same turn.
- When no receipt exists, say exactly what is missing and ask for the one
  thing that unblocks it: a photo of the model sticker (usually inside the
  door or on the back) plus roughly when and where it was bought. From the
  brand alone you can usually identify the importer and service provider;
  do not guess them before you have the brand.

## Gate every repair on the warranty terms

- Before recommending any technician, check who is authorized. An extended
  warranty typically covers only the provider's own technicians: an outside
  technician without the provider's prior written approval can void the
  coverage and will not be reimbursed. Run the gate instead of eyeballing
  it: `scripts/warranty_registry.py check-repair` exits 0 on ALLOW and 3 on
  BLOCK with the reason.
- If the warranty status is unknown, verify it before any paid repair. A
  repair done one week before discovering free coverage is money lost, and
  an unauthorized repair can destroy coverage that did exist.
- Separate user maintenance from faults. Cleaning a drain-pump filter,
  descaling, or replacing a user-replaceable part does not void a warranty;
  opening sealed systems, gas lines or electrical panels does. Suggest the
  safe user-level check first, name the error code that means "stop and
  call the provider", and never present a DIY fix as warranty-safe when it
  is not.
- Gas and fixed electrical installation is never DIY. A gas hob connection
  requires a certified technician from the service provider, and the
  warranty is usually conditional on that certified connection. Say so
  plainly and route to the provider even when the user wants it done today.

## Prepare the service call, do not impersonate the user

- Give the user a ready-to-send Hebrew message (template:
  `templates/service-call-message-he.md`) containing appliance, model,
  serial number, warranty provider and end date, invoice/order number and
  a one-line fault description, plus the provider's phone, star number and
  WhatsApp link from the registry.
- Do not call the provider from the user's phone line and do not send
  WhatsApp messages in the user's name. Offer the ready message and the
  direct link, and confirm the channel the user wants before any outreach.
- A service call is booked only when the provider confirms a date or case
  number. Log the fault with `log-fault` as reported, then booked, visited
  and resolved as each actually happens; never report a visit as arranged
  because a message was drafted.

## Watch expiry before it costs money

- Run `scripts/warranty_registry.py alerts --within-days 90` on any
  registry review. At 90, 30 and 7 days before expiry, surface one
  decision: extend, or self-insure. Extended warranties often must be
  bought while coverage is still active, so a quote requested after expiry
  may not exist at any price.
- Compare an extension quote against the appliance's age, replacement
  price and repair history from the fault log, and show the arithmetic.
  Do not recommend extending by default.
- When coverage has expired, compare a repair quote against replacement
  before booking: if the repair approaches half the replacement price on
  an old appliance, say so and let the user decide with both numbers.

## Keep the registry alive

- Every purchase, installation, fault, service visit and warranty change
  updates the registry in the same turn, with the date it was verified.
- Record what a visit actually found and replaced, not only that it
  happened; the next fault on the same appliance starts from that history.
- Close any appliance report with what is still missing (for example an
  appliance with no receipt) in one short list, so gaps stay visible
  instead of being rediscovered during the next breakdown.

## Available connectors

- [Gmail](/opt/hatch/connectors/gmail/CONNECTOR.md) for finding receipts,
  invoices and warranty documents in the connected mailbox.

- Use `muse.connector_search` to find other connectors and
  `muse.skill_search` to find related skills. Smart-home control of an
  appliance is the `home_control` skill, not this one; this skill covers
  ownership, warranty and repair.

## Helper

- Run `python3 ~/workspace/custom-skills/home_appliance_warranty_service/scripts/warranty_registry.py --help`
  for `validate`, `status`, `alerts`, `check-repair`, `message` and
  `log-fault` over a JSON registry. See `docs/protocol.md` for the full
  protocol and `templates/` for the Hebrew message shapes.
