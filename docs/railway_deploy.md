# Deploying the collector to Railway

Run ONE instance only. Before starting it, stop the PC collector (`live_switch off`, close it) or revoke its Kalshi key.

1. railway.com -> New Project -> Deploy from GitHub repo -> `SiddhaBasu/kalshi-bot`, branch `feature/btc-15m-market-module-kul1rk`.
2. Service -> Volumes -> add a volume, mount path `/data`. (The database lands there automatically; no setting needed.)
3. Service -> Variables, add:
   - `KALSHI_API_KEY_ID`
   - `KALSHI_PRIVATE_KEY` (the whole PEM text; line breaks or literal `\n` both work)
   - `DISCORD_WEBHOOK_URL`
   - `BTC_LIVE_TRADING_ENABLED=true`
   - `BTC_LIVE_DRY_RUN=true`   <- keep true until you have seen it run
   - `BTC_LIVE_DAILY_LOSS_LIMIT=10`
4. Deploy. Health check path is `/api/health`; replicas are pinned to 1.
5. Check the deploy logs for `btc_live_signal_job`, then open `https://<your-domain>/api/health`.
   The dashboard is at `https://<your-domain>/` (the Dockerfile builds it). Every other page asks for a password: leave the username blank and enter the `KALSHI_API_KEY_ID` value (or set `DASHBOARD_PASSWORD` to use a different one).
6. Real trading needs the DB switch too (`python -m backend.core.live_switch on` in the Railway shell). It starts OFF on a new volume.
