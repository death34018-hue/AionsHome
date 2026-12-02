"""API routes for user mood/status badge."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from user_mood_status import (
    MAX_EMOJI_CHARS,
    MAX_LABEL_CHARS,
    MAX_TEXT_CHARS,
    clear_mood_status,
    get_mood_status_snapshot,
    set_default_duration_hours,
    set_mood_status,
)

router = APIRouter(prefix="/api/mood-status", tags=["mood-status"])


class MoodStatusPayload(BaseModel):
    emoji: str = Field(default="", max_length=MAX_EMOJI_CHARS)
    mood_label: str = Field(default="", max_length=MAX_LABEL_CHARS)
    text: str = Field(default="", max_length=MAX_TEXT_CHARS)
    duration_hours: float | None = Field(default=None)


class MoodStatusSettingsPayload(BaseModel):
    default_duration_hours: float


@router.get("")
async def get_mood_status():
    return await get_mood_status_snapshot()


@router.post("")
async def save_mood_status(body: MoodStatusPayload):
    try:
        return await set_mood_status(
            emoji=body.emoji,
            mood_label=body.mood_label,
            text=body.text,
            duration_hours=body.duration_hours,
            remember_default=body.duration_hours is not None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("")
async def delete_mood_status():
    return await clear_mood_status()


@router.put("/settings")
async def update_mood_status_settings(body: MoodStatusSettingsPayload):
    try:
        hours = set_default_duration_hours(body.default_duration_hours)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    snapshot = await get_mood_status_snapshot()
    snapshot["default_duration_hours"] = hours
    return snapshot
