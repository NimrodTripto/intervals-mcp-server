"""Read strength sets out of the FIT file inside a Garmin activity archive."""

import io
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from garmin_fit_sdk import Decoder, Profile, Stream


class FitSetsError(ValueError):
    """The activity archive or its FIT file can't be read."""


@dataclass
class StrengthSet:
    """One active set as the watch recorded it."""

    exercise: str
    reps: int | None
    weight_kg: float | None
    duration_s: float | None


def _first(value: Any) -> Any:
    """Garmin sends a list of guesses, best first; return the best one."""
    if isinstance(value, list):
        return next((item for item in value if item is not None), None)
    return value


def _exercise_name(message: Mapping[str, Any]) -> str:
    """Name the exercise, as precisely as the file allows."""
    category = _first(message.get("category"))
    subtype = _first(message.get("category_subtype"))
    if category is None:
        return "unknown exercise"
    if not isinstance(category, str):
        return f"unknown exercise (category {category})"
    names = Profile["types"].get(f"{category}_exercise_name", {})
    name = names.get(subtype)
    return str(name or category).replace("_", " ")


def _extract_fit(archive: bytes) -> bytes:
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as opened:
            name = next((n for n in opened.namelist() if n.lower().endswith(".fit")), None)
            if name is None:
                raise FitSetsError("the activity has no FIT file (it may have been added by hand)")
            return opened.read(name)
    except zipfile.BadZipFile as exc:
        raise FitSetsError("Garmin's download wasn't a ZIP archive") from exc


def sets_from_messages(messages: Sequence[Mapping[str, Any]]) -> list[StrengthSet]:
    """Convert decoded FIT set messages to active sets, dropping rests."""
    return [
        StrengthSet(
            exercise=_exercise_name(message),
            reps=message.get("repetitions"),
            weight_kg=message.get("weight"),
            duration_s=message.get("duration"),
        )
        for message in messages
        if message.get("set_type") == "active"
    ]


def read_strength_sets(archive: bytes) -> list[StrengthSet]:
    """Return the active sets of a downloaded activity archive.

    Raises:
        FitSetsError: If the archive or the FIT file can't be read.
    """
    decoder = Decoder(Stream.from_byte_array(bytearray(_extract_fit(archive))))
    if not decoder.is_fit():
        raise FitSetsError("the downloaded file isn't a FIT file")
    messages, errors = decoder.read()
    if errors:
        raise FitSetsError("the FIT file is damaged")
    return sets_from_messages(messages.get("set_mesgs", []))
