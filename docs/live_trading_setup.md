# Real-money trading: setup, limits, kill switch

**Status: built and tested with fakes only. It has never placed a real order. The strategy has no proven edge; expect to lose money on average. Only use money you can afford to lose.**

## What it does
- One contract per 15-minute window, only in the last 75 s, only when the settlement-aware fair price beats the ask by >= 5% after fee.
- Cost per window = price + fee, hard-capped at $1.00 (default; always satisfied by one contract priced <= 97c).
- Halts for good (until you reset) once net realized live loss reaches **$10** (`BTC_LIVE_TOTAL_LOSS_LIMIT`). It also refuses any trade whose worst case would cross that line.
- Posts to Discord: every real trade, every result with running net P&L and loss budget left, a daily summary, and any halt.

## Safety layers (all must pass before an order is sent)
1. `BTC_LIVE_TRADING_ENABLED=true` (env) **and** DB switch on (`python -m backend.core.live_switch on`).
2. `BTC_LIVE_DRY_RUN=false` (default is true: it only logs "LIVE DRY-RUN ... would buy").
3. Circuit breaker (daily loss, drawdown) and the $10 total-loss limit.
4. No duplicate: local DB + Kalshi's order list (fails closed) + deterministic client order id.
5. Unfilled orders are cancelled after 6 s and always before the window closes.

## Setup on the PC (never paste keys into chat)
1. Kalshi: Account -> API keys -> create a key. Save the private key as `C:\Users\Siddh\kalshi-keys\kalshi.pem` (NOT in OneDrive, NOT in the repo). Note the key ID.
2. Discord: channel -> Edit -> Integrations -> Webhooks -> copy the webhook URL.
3. Create `C:\Users\Siddh\kalshi-collector\.env` (see `.env.example`). Start with `BTC_LIVE_DRY_RUN=true`.
4. `git pull`, then restart the collector (stop `python.exe`, run the Startup launcher again).
5. Watch `collector.log` for `LIVE DRY-RUN` lines for a day or two. Check Discord receives the daily summary.
6. To go live: set `BTC_LIVE_DRY_RUN=false`, run `python -m backend.core.live_switch on`, then `python -m backend.core.live_switch status` and confirm it says `REAL ORDERS CAN BE PLACED`. Restart.

## Kill switch
- Test first: `live_switch ping` (Discord) and `live_switch balance` (Kalshi key, read-only).
- Instant: `python -m backend.core.live_switch off` (read every 5 s).
- Or set `BTC_LIVE_TRADING_ENABLED=false` and restart. Or delete the API key in Kalshi.
