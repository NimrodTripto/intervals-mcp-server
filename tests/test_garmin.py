"""Tests for the Garmin Connect Personal API client and tools."""

import base64
import datetime
import io
import json
import os
import pathlib
import sys
import time
import zipfile

import httpx
import pytest
from garmin_fit_sdk import Encoder

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("API_KEY", "test")
os.environ.setdefault("ATHLETE_ID", "i1")

from intervals_mcp_server.api import garmin as api  # noqa: E402
from intervals_mcp_server.config import Config  # noqa: E402
from intervals_mcp_server.tools.garmin import (  # noqa: E402
    get_garmin_daily_calories,
    get_garmin_strength_sets,
)

KEY = "secret-garmin-key"
REAL_ASYNC_CLIENT = httpx.AsyncClient


def _jwt(name: str, lifetime: int = 86400) -> str:
    claims = json.dumps({"exp": time.time() + lifetime, "n": name}).encode()
    return f"eyJ.{base64.urlsafe_b64encode(claims).decode().rstrip('=')}.sig"


def _fit_archive() -> bytes:
    start = datetime.datetime(2026, 12, 22, 16, 0, tzinfo=datetime.UTC)
    encoder = Encoder()
    encoder.write_mesg(
        {"mesg_num": 0, "type": "activity", "manufacturer": "garmin", "time_created": start}
    )
    common = {"mesg_num": 225, "timestamp": start, "start_time": start}
    encoder.write_mesg(
        {
            **common,
            "duration": 41.5,
            "repetitions": 8,
            "weight": 12.5,
            "set_type": "active",
            "category": ["pull_up"],
            "category_subtype": [24],
        }
    )
    encoder.write_mesg({**common, "duration": 120.0, "set_type": "rest"})
    encoder.write_mesg({**common, "duration": 45.0, "set_type": "active", "category": ["plank"]})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("1_ACTIVITY.fit", bytes(encoder.close()))
    return buffer.getvalue()


class FakeGarmin:
    """Answers like Garmin and records the requests."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.key_status = 200
        self.revoked: set[str] = set()
        self.exchanges = 0
        self.archive = _fit_archive()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.startswith("/personalapitoken-service"):
            assert request.headers["Authorization"] == f"ApiKey {KEY}"
            self.exchanges += 1
            return httpx.Response(self.key_status, text=_jwt(str(self.exchanges)))
        if request.headers["Authorization"].removeprefix("Bearer ") in self.revoked:
            return httpx.Response(401)
        if path == "/usersummary-service/v2/dailysummaries":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "calendarDate": "2026-12-22",
                            "calories": {
                                "burnedTotal": 2650.4,
                                "burnedResting": 1800,
                                "burnedActive": 850.4,
                            },
                        },
                        {"calendarDate": "2026-12-21", "calories": None},
                    ]
                },
            )
        if path == "/activitylist-service/activities/search/activities":
            return httpx.Response(
                200,
                json=[
                    {
                        "activityId": 11,
                        "activityName": "Calisthenics A",
                        "startTimeLocal": "2026-12-22 18:00:00",
                        "activityType": {"typeKey": "strength_training"},
                    },
                    {"activityId": 12, "activityType": {"typeKey": "running"}},
                ],
            )
        if path == "/download-service/files/activity/11":
            return httpx.Response(200, content=self.archive)
        return httpx.Response(404)


@pytest.fixture(name="garmin")
def _garmin(monkeypatch):
    fake = FakeGarmin()
    monkeypatch.setattr(
        api.httpx,
        "AsyncClient",
        lambda **kw: REAL_ASYNC_CLIENT(transport=httpx.MockTransport(fake), **kw),
    )
    monkeypatch.setattr(api, "_cache", api._TokenCache())
    monkeypatch.setattr(api, "get_config", lambda: Config("k", "i1", "", "ua", KEY))
    return fake


@pytest.mark.asyncio
async def test_daily_calories(garmin):
    result = await get_garmin_daily_calories("2026-12-21", "2026-12-22")
    assert "2026-12-22 | total 2650 | resting 1800 | active 850" in result
    assert "2026-12-21 | total n/a | resting n/a | active n/a" in result
    assert dict(garmin.requests[-1].url.params) == {
        "startDate": "2026-12-21",
        "endDate": "2026-12-22",
    }


@pytest.mark.asyncio
async def test_strength_sets_skip_runs_and_rests(garmin):
    result = await get_garmin_strength_sets("2026-12-22", "2026-12-22")
    assert "Calisthenics A (Garmin ID:11)" in result
    assert "1. weighted pull up: 8 reps, 12.5 kg, 42 s" in result
    assert "2. plank: 45 s" in result
    assert "3." not in result
    assert not any(r.url.path.endswith("/12") for r in garmin.requests)


@pytest.mark.asyncio
async def test_unreadable_file_is_reported(garmin):
    garmin.archive = b"not a zip"
    assert "wasn't a ZIP archive" in await get_garmin_strength_sets(activity_id="11")


@pytest.mark.asyncio
async def test_activity_id_must_be_digits(garmin):
    assert "digits only" in await get_garmin_strength_sets(activity_id="i226476920")
    assert not garmin.requests


@pytest.mark.asyncio
async def test_token_is_reused_and_replaced_after_401(garmin):
    await get_garmin_daily_calories()
    await get_garmin_daily_calories()
    assert garmin.exchanges == 1
    garmin.revoked.add(api._cache.token)
    assert "total 2650" in await get_garmin_daily_calories()
    assert garmin.exchanges == 2


@pytest.mark.asyncio
async def test_rejected_key_is_explained_without_leaking_it(garmin):
    garmin.key_status = 401
    result = await get_garmin_daily_calories()
    assert "rejected the personal API key" in result
    assert KEY not in result


@pytest.mark.asyncio
async def test_missing_key(garmin, monkeypatch):
    monkeypatch.setattr(api, "get_config", lambda: Config("k", "i1", "", "ua"))
    assert "GARMIN_PERSONAL_API_KEY" in await get_garmin_daily_calories()
    assert not garmin.requests
