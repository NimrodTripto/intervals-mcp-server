"""
Client for Garmin's Connect Personal API (read-only).

The personal API key is exchanged for a bearer token that lasts about a day.
The token is kept in memory only, so nothing is written to disk. Neither the
key nor the token is ever logged or returned.
"""

import base64
import json
import logging
import time
from typing import Any

import httpx

from intervals_mcp_server.config import get_config

logger = logging.getLogger("intervals_icu_mcp_server")

GARMIN_BASE_URL = "https://personal.connectapi.garmin.com"
GARMIN_KEY_PAGE = "https://connect.garmin.com/app/settings/personalApiToken"
_TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
_REFRESH_MARGIN_SECONDS = 3600
_TIMEOUT_SECONDS = 60.0


class GarminError(Exception):
    """A Garmin request failed; the message is safe to show to the user."""


class _TokenCache:  # pylint: disable=too-few-public-methods
    """Bearer token shared by all requests of this process."""

    def __init__(self) -> None:
        self.api_key = ""
        self.token = ""
        self.expires_at = 0.0

    def is_valid_for(self, api_key: str) -> bool:
        """Return True if the cached token can still be used with this key."""
        return (
            bool(self.token)
            and self.api_key == api_key
            and self.expires_at - time.time() > _REFRESH_MARGIN_SECONDS
        )


_cache = _TokenCache()


def _jwt_expiration(token: str) -> float:
    """Read the ``exp`` claim of a JWT without verifying it."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise GarminError("Garmin returned an unexpected token response. Try again later.") from exc


async def _bearer_token(client: httpx.AsyncClient, *, rejected_token: str = "") -> str:
    """Return a usable bearer token, exchanging the API key when needed."""
    api_key = get_config().garmin_api_key
    if not api_key:
        raise GarminError(
            "Garmin isn't connected: set GARMIN_PERSONAL_API_KEY on the server. "
            f"Create the key at {GARMIN_KEY_PAGE}"
        )
    if _cache.is_valid_for(api_key) and _cache.token != rejected_token:
        return _cache.token

    response = await client.post(
        f"{GARMIN_BASE_URL}{_TOKEN_PATH}",
        headers={"Accept": "*/*", "Authorization": f"ApiKey {api_key}"},
    )
    if response.status_code in (400, 401, 403):
        raise GarminError(
            f"Garmin rejected the personal API key (HTTP {response.status_code}). It may have "
            f"expired or been deleted. Create a new one at {GARMIN_KEY_PAGE}"
        )
    if response.is_error:
        raise GarminError(f"Garmin's token service answered HTTP {response.status_code}.")
    token = response.text.strip()
    _cache.expires_at = _jwt_expiration(token)
    _cache.api_key = api_key
    _cache.token = token
    return token


async def _get(path: str, params: dict[str, Any] | None = None) -> httpx.Response:
    """GET a Personal API path, retrying once with a fresh token after a 401."""
    user_agent = get_config().user_agent
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            token = await _bearer_token(client)
            for attempt in range(2):
                response = await client.get(
                    f"{GARMIN_BASE_URL}{path}",
                    params=params,
                    headers={"Authorization": f"Bearer {token}", "User-Agent": user_agent},
                )
                if response.status_code != 401 or attempt:
                    break
                token = await _bearer_token(client, rejected_token=token)
    except httpx.HTTPError as exc:
        logger.error("Garmin request to %s failed: %s", path, type(exc).__name__)
        raise GarminError(f"Couldn't reach Garmin ({type(exc).__name__}).") from exc
    if response.status_code == 429:
        raise GarminError("Garmin's rate limit is reached. Wait a few minutes and try again.")
    if response.is_error:
        logger.error("Garmin request to %s answered HTTP %s", path, response.status_code)
        raise GarminError(f"Garmin answered HTTP {response.status_code} for {path}.")
    return response


async def garmin_get_json(path: str, params: dict[str, Any] | None = None) -> Any:
    """GET a Personal API path and return its JSON, or None for an empty answer.

    Raises:
        GarminError: If Garmin can't be reached or refuses the request.
    """
    response = await _get(path, params)
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise GarminError("Garmin's answer wasn't JSON. Try again later.") from exc


async def garmin_download(activity_id: int) -> bytes:
    """Download the ZIP archive that holds an activity's original file."""
    response = await _get(f"/download-service/files/activity/{activity_id}")
    return response.content
