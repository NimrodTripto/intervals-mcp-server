"""
Garmin Connect MCP tools.

These read what Intervals.icu doesn't pass on from Garmin: the daily calorie
split, and the exercises, reps and weights of strength workouts. They need
GARMIN_PERSONAL_API_KEY; every other tool works without it.
"""

import asyncio
from typing import Any

from mcp.types import ToolAnnotations

from intervals_mcp_server.api.garmin import GarminError, garmin_download, garmin_get_json
from intervals_mcp_server.mcp_instance import mcp
from intervals_mcp_server.utils.fit_sets import FitSetsError, StrengthSet, read_strength_sets
from intervals_mcp_server.utils.validation import resolve_date_params, validate_date

_MAX_WORKOUTS = 10
_SEARCH_LIMIT = 100


def _rows(result: Any) -> list[dict[str, Any]]:
    """Garmin answers some lists bare and others under "data"."""
    if isinstance(result, dict):
        result = result.get("data")
    return [row for row in result or [] if isinstance(row, dict)]


def _dates(start_date: str, end_date: str) -> tuple[str, str]:
    start, end = resolve_date_params(start_date or None, end_date or None, 7)
    return validate_date(start), validate_date(end)


def _kcal(value: Any) -> str:
    return "n/a" if value is None else f"{round(value)}"


def _is_strength(activity: dict[str, Any]) -> bool:
    kind = activity.get("activityType") or {}
    return "strength" in str(kind.get("typeKey", "")).lower()


def _format_set(number: int, item: StrengthSet) -> str:
    parts = []
    if item.reps is not None:
        parts.append(f"{item.reps} reps")
    if item.weight_kg:
        parts.append(f"{item.weight_kg:g} kg")
    if item.duration_s is not None:
        parts.append(f"{round(item.duration_s)} s")
    return f"  {number}. {item.exercise}: {', '.join(parts) or 'no details'}"


async def _describe_workout(activity_id: int, title: str) -> str:
    try:
        archive = await garmin_download(activity_id)
        sets = await asyncio.to_thread(read_strength_sets, archive)
    except (GarminError, FitSetsError) as exc:
        return f"{title}\n  Couldn't read the sets: {exc}"
    if not sets:
        return f"{title}\n  No sets recorded."
    return "\n".join([title, *(_format_set(i, item) for i, item in enumerate(sets, 1))])


@mcp.tool(
    annotations=ToolAnnotations(
        title="Get Garmin Daily Calories", read_only_hint=True, destructive_hint=False
    )
)
async def get_garmin_daily_calories(start_date: str = "", end_date: str = "") -> str:
    """
    Get calories burned per day from Garmin Connect: total, resting and active.

    Today's numbers are partial until the day is over and the watch has synced.

    Args:
        start_date: Start date in YYYY-MM-DD format (optional, defaults to 7 days ago)
        end_date: End date in YYYY-MM-DD format (optional, defaults to today)
    """
    try:
        start, end = _dates(start_date, end_date)
        result = await garmin_get_json(
            "/usersummary-service/v2/dailysummaries", {"startDate": start, "endDate": end}
        )
    except (GarminError, ValueError) as exc:
        return f"Error fetching Garmin calories: {exc}"

    lines = []
    for day in _rows(result):
        calories = day.get("calories") or {}
        lines.append(
            f"{day.get('calendarDate', 'unknown date')} | "
            f"total {_kcal(calories.get('burnedTotal'))} | "
            f"resting {_kcal(calories.get('burnedResting'))} | "
            f"active {_kcal(calories.get('burnedActive'))}"
        )
    if not lines:
        return f"No Garmin daily data from {start} to {end}."
    return "Garmin calories burned (kcal):\n" + "\n".join(sorted(lines))


@mcp.tool(
    annotations=ToolAnnotations(
        title="Get Garmin Strength Sets", read_only_hint=True, destructive_hint=False
    )
)
async def get_garmin_strength_sets(
    start_date: str = "", end_date: str = "", activity_id: str = ""
) -> str:
    """
    Get the exercises, reps and weights of strength workouts from Garmin Connect.

    Reads the original watch file, so edits made later in the Garmin Connect app
    may not show. Exercise names are the watch's own guesses unless the athlete
    picked them. Returns at most the 10 newest strength workouts of the range.

    Args:
        start_date: Start date in YYYY-MM-DD format (optional, defaults to 7 days ago)
        end_date: End date in YYYY-MM-DD format (optional, defaults to today)
        activity_id: Garmin Connect activity ID, to read one workout and ignore the dates
            (optional; this is not the Intervals.icu activity ID)
    """
    if activity_id:
        if not activity_id.isdecimal():
            return "Error: activity_id must be a Garmin Connect ID (digits only)."
        return await _describe_workout(int(activity_id), f"Garmin activity {activity_id}")

    try:
        start, end = _dates(start_date, end_date)
        result = await garmin_get_json(
            "/activitylist-service/activities/search/activities",
            {"start": 0, "limit": _SEARCH_LIMIT, "startDate": start, "endDate": end},
        )
    except (GarminError, ValueError) as exc:
        return f"Error fetching Garmin activities: {exc}"

    workouts = [row for row in _rows(result) if _is_strength(row) and row.get("activityId")]
    if not workouts:
        return f"No Garmin strength workouts from {start} to {end}."
    sections = []
    for workout in workouts[:_MAX_WORKOUTS]:
        title = (
            f"{workout.get('startTimeLocal', 'unknown time')} | "
            f"{workout.get('activityName') or 'Strength'} (Garmin ID:{workout['activityId']})"
        )
        sections.append(await _describe_workout(int(workout["activityId"]), title))
    if len(workouts) > _MAX_WORKOUTS:
        sections.append(
            f"{len(workouts) - _MAX_WORKOUTS} older workouts left out; use a shorter date range."
        )
    return "\n\n".join(sections)
