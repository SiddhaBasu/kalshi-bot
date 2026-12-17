"""
Control the real-money kill switch.   python -m backend.core.live_switch status|on|off|reset

  status : show every flag that decides whether a real order can be placed
  on     : turn the DB switch ON (asks you to type a confirmation)
  off    : turn it OFF immediately
  ping   : send a test message to your Discord webhook (places nothing)
  balance: read-only check that your Kalshi API key works (places nothing)
  reset  : clear a HALT. The $ total-loss limit is cumulative, so if you reset without raising
           BTC_LIVE_TOTAL_LOSS_LIMIT it will simply halt again.
"""
import asyncio
import sys

from backend.config import settings
from backend.models.database import SessionLocal, BtcLiveTrade, init_db
from backend.core.btc_live_trading import _get_or_create_state


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "ping":
        from backend.core.notify import notify
        if not settings.DISCORD_WEBHOOK_URL:
            print("DISCORD_WEBHOOK_URL is not set in .env")
            return
        asyncio.run(notify("Test message", "Discord reporting works. No trading has happened."))
        print("Sent. Check your Discord channel.")
        return
    if cmd == "balance":
        from backend.core.btc_live_trading import get_available_balance_usd
        try:
            print(f"Kalshi key works. Available balance: ${asyncio.run(get_available_balance_usd()):.2f}")
        except Exception as e:
            print(f"Could not read the balance: {e}")
        return
    init_db()
    db = SessionLocal()
    try:
        state = _get_or_create_state(db)
        if cmd == "on":
            if input("Type ENABLE REAL TRADING to allow real orders (when the code switch is also on): ").strip() != "ENABLE REAL TRADING":
                print("Not enabled.")
                return
            state.enabled = True
        elif cmd == "off":
            state.enabled = False
        elif cmd == "reset":
            state.halted_at, state.halted_reason = None, None
        elif cmd != "status":
            print(__doc__)
            return
        db.commit()
        settled = db.query(BtcLiveTrade).filter(BtcLiveTrade.settled == True, BtcLiveTrade.pnl.isnot(None)).all()
        net = sum(t.pnl for t in settled)
        real = settings.BTC_LIVE_TRADING_ENABLED and state.enabled and not settings.BTC_LIVE_DRY_RUN and not state.halted_at
        print(f"BTC_LIVE_TRADING_ENABLED (env/code) : {settings.BTC_LIVE_TRADING_ENABLED}")
        print(f"BTC_LIVE_DRY_RUN                    : {settings.BTC_LIVE_DRY_RUN}")
        print(f"DB switch enabled                   : {state.enabled}")
        print(f"Halted                              : {state.halted_reason if state.halted_at else 'no'}")
        print(f"Limits                              : 1 contract/window, <= ${settings.BTC_LIVE_MAX_SPEND_PER_WINDOW:.2f}/window, "
              f"total loss limit ${settings.BTC_LIVE_TOTAL_LOSS_LIMIT:.2f}")
        print(f"Live trades settled / net P&L       : {len(settled)} / ${net:+.2f}")
        print("=> REAL ORDERS CAN BE PLACED" if real else "=> no real order can be placed right now")
    finally:
        db.close()


if __name__ == "__main__":
    main(sys.argv)
