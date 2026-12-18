# Leumi Trade Portfolio Research

Use this skill when reviewing a US-stock portfolio held through Leumi Trade, doing earnings homework, sizing a possible trade, or preparing a buy, trim or exit proposal for the user to approve.

## Start from the verified portfolio

- Read the latest portfolio snapshot the user supplied, with its date and time in Asia/Jerusalem, before you calculate anything. Treat an older snapshot as stale and say so.
- Separate free cash, invested value and cumulative profit or loss. Never treat a buying-power or ceiling figure on a broker screen as free cash.
- Record each position value, its share of the portfolio and its profit or loss from the snapshot. Recompute the shares yourself instead of copying a rounded figure.
- Flag concentration before stock picking. Name the largest position, the top two combined and any position too small to matter after commissions.

## Do the homework before the opinion

- Check the live price and the session it belongs to, pre-market, regular or after hours, and state the time of the quote. Never present a stale close as a live price.
- For an earnings event, read the reported revenue and earnings against expectations, the guidance change and the market reaction as three separate facts. A beat with weak guidance is not the same story as a beat with raised guidance.
- State what would change the view for each holding, such as a report date, a guidance cut or a thesis break. Give every hold a review trigger, not just a feeling.
- Distinguish verified facts, estimates and your recommendation in the report. Never present a research suggestion as a decision the user already made.

## Size every trade against the commission

- Verify the current minimum commission before sizing, and treat the last known figure only as a default to recheck. A small position can lose more to the minimum commission than to the market.
- Show the arithmetic for every proposed trade. Include shares, price, gross amount, commission, total cost and the commission as a percentage of the trade.
- Refuse to size a trade that does not fit the verified free cash. When there is no free cash, say which sale would fund a buy and wait for approval on both legs.
- Compare trimming toward a target weight in stages against selling at once, and show the commission cost of each route.

## Keep the approval gate hard

- Recommend, prepare and explain, but never place or queue a buy or sell yourself, with or without approval. Execution is always the user's own action in the app.
- Treat approval as valid only for the exact ticker, direction, quantity and price basis approved. If the price or quantity changes, the approval expires and you ask again. A blanket or standing approval is never valid for a trade.
- Present each proposal as one decision with the ticker, direction, size, price basis, commission and reason, so the user can approve or reject it in one reply.
- After approval, give exact in-app steps for Leumi Trade, including the USD account choice and a limit order where price matters, and ask the user to confirm the executed price and quantity.
- Record the outcome only from the user's confirmation or a fresh snapshot. An approved proposal is not an executed trade.

## Report on a cadence without noise

- For a recurring check, report only what changed since the last check, such as a price move that matters, a new report, a guidance change or a proposal becoming due.
- Keep a dated ledger of snapshots, proposals, approvals and confirmed executions, so a later run never repeats a stale proposal as new.
- Close each report with the decisions still waiting for the user, in one short list, and nothing else that needs a reply.

## Available connectors

- Never connect to the user's brokerage account, never collect or store brokerage credentials, and never build a connector that can trade. Work from snapshots the user supplies and public market data only.

- Use `muse.connector_search` to find other connectors and `muse.skill_search` to find related skills.

## Helper

- Run `python3 ~/workspace/custom-skills/leumi_trade_portfolio_research/scripts/portfolio_analyzer.py --help` to compute concentration, commission drag and trade sizing from a JSON snapshot. See `docs/protocol.md` for the full method and `templates/` for report shapes.
