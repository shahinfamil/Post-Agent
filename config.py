import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    bot_token: str
    content_channel_id: int
    owner_ids: frozenset[int]
    cobalt_api: str


def load_settings() -> Settings:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN is required")

    channel = os.getenv("CONTENT_CHANNEL_ID", "").strip()
    if not channel:
        raise RuntimeError("CONTENT_CHANNEL_ID is required")

    owners: set[int] = set()
    for part in os.getenv("OWNER_IDS", "").replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            owners.add(int(part))

    cobalt = os.getenv("COBALT_API", "https://api.cobalt.tools").strip().rstrip("/")

    return Settings(
        bot_token=token,
        content_channel_id=int(channel),
        owner_ids=frozenset(owners),
        cobalt_api=cobalt or "https://api.cobalt.tools",
    )