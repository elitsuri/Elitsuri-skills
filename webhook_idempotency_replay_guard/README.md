# Webhook Idempotency & Replay Guard

An agent skill plus a dependency-free Python CLI that stops duplicate,
replayed, stale out-of-order, and conflicting webhook deliveries from causing double side
effects: double charges, double emails, double CRM records.

## Why

Webhook providers retry, networks duplicate, and attackers replay. A
receiver that treats every delivery as a new event will eventually bill
someone twice. This guard verifies the signature and replay window,
claims the event in a hashes-only ledger with a lease and fencing token,
and only then lets processing run.

## Quick start

```bash
python3 scripts/webhook_guard.py init --ledger guard-ledger.json

python3 scripts/webhook_guard.py claim --ledger guard-ledger.json \
  --source billing --payload examples/payload.example.json \
  --key-field id --event-field type
# CLAIMED (exit 0) -> process, then complete with the claim token.
# Run it again -> IN_PROGRESS / DUPLICATE_DONE (exit 2) -> skip.
```

See `examples/walkthrough.md` for the full sequence, `SKILL.md` for the
agent protocol, and `docs/protocol.md` for the state machine.

## Guarantees

- Hashes only: the ledger never stores payloads, raw keys, or secrets.
- Payload conflicts (same key, different payload) block and escalate.
- Expired-lease takeover fences the stale worker out by token.
- Deterministic exponential backoff with per-entry jitter; bounded
  attempts; dead-letter export with metadata only.
- Atomic, lock-guarded ledger writes; corrupt ledgers fail closed.
- Offline, Python 3 standard library only, no API keys, no network.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Layout

- `SKILL.md` — agent-facing protocol and hard gate
- `scripts/webhook_guard.py` — the CLI (init, fingerprint,
  verify-signature, claim, complete, fail, sweep, list-due,
  requeue-dead, report, export-dead, prune-done)
- `docs/protocol.md` — state machine, fencing, retention, scaling map
- `templates/` — wiring checklist, incident runbook, acceptance drills
- `examples/` — sample payload and worked walkthrough
- `tests/` — unit tests over the real CLI

## License

MIT. See `LICENSE`.
