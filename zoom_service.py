"""Zoom meetings via a Server-to-Server OAuth app."""
import base64
import re
import logging
import time
from datetime import datetime

import httpx

from config import TIMEZONE, ZOOM_ACCOUNT_ID, ZOOM_CLIENT_ID, ZOOM_CLIENT_SECRET

logger = logging.getLogger(__name__)

_token: dict = {"value": None, "expires": 0.0}


def is_configured() -> bool:
    return bool(ZOOM_ACCOUNT_ID and ZOOM_CLIENT_ID and ZOOM_CLIENT_SECRET)


async def _access_token(client: httpx.AsyncClient) -> str:
    if _token["value"] and time.time() < _token["expires"] - 60:
        return _token["value"]
    basic = base64.b64encode(f"{ZOOM_CLIENT_ID}:{ZOOM_CLIENT_SECRET}".encode()).decode()
    resp = await client.post(
        "https://zoom.us/oauth/token",
        params={"grant_type": "account_credentials", "account_id": ZOOM_ACCOUNT_ID},
        headers={"Authorization": f"Basic {basic}"},
    )
    resp.raise_for_status()
    data = resp.json()
    _token["value"] = data["access_token"]
    _token["expires"] = time.time() + int(data.get("expires_in", 3600))
    return _token["value"]


async def create_meeting(topic: str, start_iso: str, end_iso: str) -> str:
    """Create a meeting and return its join URL. start/end are local ISO without offset."""
    if not is_configured():
        raise RuntimeError("Zoom не подключён: нет ключей ZOOM_* в настройках бота")

    start = datetime.fromisoformat(start_iso)
    end = datetime.fromisoformat(end_iso)
    duration = max(15, int((end - start).total_seconds() // 60))

    async with httpx.AsyncClient(timeout=20) as client:
        token = await _access_token(client)
        resp = await client.post(
            "https://api.zoom.us/v2/users/me/meetings",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "topic": topic[:200],
                "type": 2,  # scheduled
                "start_time": start.strftime("%Y-%m-%dT%H:%M:%S"),
                "timezone": TIMEZONE,
                "duration": duration,
                "settings": {
                    "waiting_room": False,
                    "join_before_host": True,
                    "jbh_time": 0,
                },
            },
        )
        resp.raise_for_status()
        meeting = resp.json()
    logger.info("Zoom meeting created id=%s", meeting.get("id"))
    return meeting["join_url"]


async def delete_meeting(link: str) -> bool:
    """Delete the meeting behind a zoom.us/j/<id> link. False if it is not ours or already gone."""
    m = re.search(r"zoom\.us/j/(\d+)", link or "")
    if not m or not is_configured():
        return False
    async with httpx.AsyncClient(timeout=20) as client:
        token = await _access_token(client)
        resp = await client.delete(
            f"https://api.zoom.us/v2/meetings/{m.group(1)}",
            headers={"Authorization": f"Bearer {token}"},
        )
    logger.info("Zoom meeting %s delete: %s", m.group(1), resp.status_code)
    return resp.status_code == 204
