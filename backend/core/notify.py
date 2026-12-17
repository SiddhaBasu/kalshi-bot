"""Discord notifications for real-money events. Never raises: a failed notification must not affect trading."""
import logging
from datetime import datetime

import httpx

from backend.config import settings

logger = logging.getLogger("trading_bot")

GREEN, RED, AMBER, BLUE = 0x2ECC71, 0xE74C3C, 0xF1C40F, 0x5865F2


async def notify(title: str, description: str, color: int = BLUE, fields: list = None) -> None:
    url = settings.DISCORD_WEBHOOK_URL
    if not url:
        return
    embed = {"title": title, "description": description, "color": color,
             "timestamp": datetime.utcnow().isoformat() + "Z"}
    if fields:
        embed["fields"] = [{"name": n, "value": str(v), "inline": True} for n, v in fields]
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(url, json={"embeds": [embed]})
    except Exception as e:
        logger.debug(f"Discord notification failed: {e}")
