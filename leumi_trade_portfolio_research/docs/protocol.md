# Portfolio Research Protocol

## Snapshot discipline

- Every review starts from a dated snapshot supplied by the user or read from a confirmed source. Record the date, time and currency with the figures.
- Free cash, invested value and cumulative profit or loss are three different numbers. A broker buying-power ceiling is none of them.
- When a snapshot is older than the last market session, label every derived figure as based on that snapshot date.

## Snapshot schema

- A snapshot is JSON with `as_of` (ISO time), `currency`, `free_cash` and `positions`, where each position has `ticker`, `value` in the snapshot currency and optional `pnl_pct`. See `examples/portfolio.example.json`.
- Position weight means value divided by the whole portfolio, invested value plus free cash. Sale proceeds stay in the portfolio as cash, so a trim target uses that same denominator. The analyzer also reports invested-only weights for concentration reading.
- A snapshot older than 24 hours is flagged stale by the analyzer. Label every figure derived from it with its date.

## Concentration first

- Compute each position weight and the top-two combined weight before discussing any single stock.
- A top-two weight above roughly 80 percent means the portfolio is effectively two bets. Say that plainly before any buy idea.
- A position whose minimum-commission drag exceeds roughly 5 percent of its value needs an explicit keep or exit decision, because trading it is expensive relative to its size.

## Earnings homework

- Report three separate facts: results versus expectations, guidance change, and market reaction with its session and time.
- Name the next catalyst or review trigger for each holding, such as the next report date.
- Keep facts, estimates and recommendations visibly separate. A suggestion is never recorded as the user's decision.

## Sizing and commissions

- Verify the current minimum commission before sizing. Treat any remembered figure as a default to recheck, not as a fact.
- Show shares, price, gross, commission, total and commission percentage for every proposal.
- No free cash means no buy proposal without naming the funding sale. Both legs need approval.

## Approval gate

- One proposal equals one decision: ticker, direction, size, price basis, commission, reason.
- Execution is recorded only from the user's confirmation or a fresh snapshot. Approval alone is not execution.
- After approval, give exact Leumi Trade steps, including choosing the USD account and using a limit order when price matters.

## Cadence and ledger

- Recurring checks report only changes since the last check, plus the open decisions list.
- Keep a dated ledger of snapshots, proposals, approvals and confirmed executions in the workspace for this work, outside user-facing files.
- Never repeat a stale proposal as new. If nothing changed, say so in one line.
