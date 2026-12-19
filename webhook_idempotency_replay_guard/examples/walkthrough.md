# Walkthrough

Synthetic data only. Run from the skill root.

```bash
python3 scripts/webhook_guard.py init --ledger /tmp/guard-ledger.json

# First delivery: claim, process, complete.
python3 scripts/webhook_guard.py claim --ledger /tmp/guard-ledger.json \
  --source billing --payload examples/payload.example.json \
  --key-field id --event-field type
# -> decision CLAIMED, exit 0. Note entry_id and claim_token.

python3 scripts/webhook_guard.py complete --ledger /tmp/guard-ledger.json \
  --entry-id <entry_id> --claim-token <claim_token>
# -> decision COMPLETED, exit 0.

# Provider retries the same delivery: skipped, ack 200.
python3 scripts/webhook_guard.py claim --ledger /tmp/guard-ledger.json \
  --source billing --payload examples/payload.example.json \
  --key-field id --event-field type
# -> decision DUPLICATE_DONE, exit 2. The invoice is not issued twice.

# Same event id but a changed amount: blocked and escalated.
# (Edit amount_minor in a copy of the payload, keep the same id.)
python3 scripts/webhook_guard.py claim --ledger /tmp/guard-ledger.json \
  --source billing --payload /tmp/tampered.json --key-field id
# -> decision CONFLICT, exit 3.

python3 scripts/webhook_guard.py report --ledger /tmp/guard-ledger.json \
  --format markdown
# -> 1 entry, 1 duplicate hit skipped, 1 conflict blocked,
#    terminal success 1/1 with a small-sample warning.
```

Signature check (secret via environment only):

```bash
export WEBHOOK_SECRET='replace-with-provider-secret'
SIG=$(python3 - <<'PY'
import hashlib, hmac, os
raw = open('examples/payload.example.json', 'rb').read()
print(hmac.new(os.environ['WEBHOOK_SECRET'].encode(), raw,
               hashlib.sha256).hexdigest())
PY
)
python3 scripts/webhook_guard.py verify-signature \
  --payload examples/payload.example.json --signature "$SIG" \
  --secret-env WEBHOOK_SECRET
# -> decision SIGNATURE_OK, exit 0.
```
