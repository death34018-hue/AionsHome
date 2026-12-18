from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path as ApiPath, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints

from english_corner import (
    EnglishCornerNotFoundError,
    EnglishCornerValidationError,
    STYLES,
    THEMES,
    delete_roleplay_session,
    delete_vocab_entry,
    finish_roleplay_session,
    generate_learning_pack,
    get_context_options,
    get_or_create_word_audio,
    get_roleplay_session,
    get_utterance_audio,
    list_card_practice,
    list_cards,
    list_roleplay_sessions,
    list_vocab_book,
    lookup_word_in_context,
    retry_utterance_audio,
    review_vocab_entry,
    save_vocab_entry,
    set_card_status,
    start_roleplay_session,
    submit_card_practice,
    submit_roleplay_turn,
    update_vocab_entry,
)


router = APIRouter(prefix="/api/english-corner", tags=["english-corner"])


def get_english_corner_db_path():
    return None


def get_english_corner_audio_dir():
    return None


ActorId = Literal["aion", "connor"]
CardStatus = Literal["learning", "learned"]
VocabMastery = Literal["new", "learning", "mastered"]
VocabFilter = Literal["all", "due", "new", "learning", "mastered"]
ReviewRating = Literal["again", "hard", "good", "easy"]
PracticeKind = Literal["fill_blank", "quick_translate"]
RequestId = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
]
VoiceId = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=512),
]


class LearningPackRequest(BaseModel):
    actor: ActorId
    context_limit: int = Field(ge=0, le=10_000)
    request_id: RequestId
    tts_voice: VoiceId
    learning_day_end: float | None = Field(default=None, gt=0)
    theme: str = Field(default="", max_length=64)
    style: str = Field(default="", max_length=64)
    custom_topic: str = Field(default="", max_length=120)
    role_voices: dict[str, str] | None = None


class CardStatusRequest(BaseModel):
    status: CardStatus


class WordLookupRequest(BaseModel):
    term: str = Field(min_length=1, max_length=120)
    sentence_en: str = Field(default="", max_length=500)
    sentence_zh: str = Field(default="", max_length=500)
    actor: ActorId = "aion"


class VocabCreateRequest(BaseModel):
    term: str = Field(min_length=1, max_length=120)
    ipa: str = Field(default="", max_length=120)
    part_of_speech: str = Field(default="", max_length=64)
    meaning: str = Field(default="", max_length=300)
    example_en: str = Field(default="", max_length=500)
    example_zh: str = Field(default="", max_length=500)
    note: str = Field(default="", max_length=500)
    source_type: str = Field(default="manual", max_length=40)
    source_id: int | None = None
    auto_enrich: bool = False
    actor: ActorId = "aion"


class VocabUpdateRequest(BaseModel):
    meaning: str | None = Field(default=None, max_length=300)
    note: str | None = Field(default=None, max_length=500)
    example_en: str | None = Field(default=None, max_length=500)
    example_zh: str | None = Field(default=None, max_length=500)
    mastery: VocabMastery | None = None


class VocabReviewRequest(BaseModel):
    rating: ReviewRating


class CardPracticeRequest(BaseModel):
    kind: PracticeKind
    user_answer: str = Field(min_length=1, max_length=600)
    prompt: str = Field(default="", max_length=500)
    expected_answer: str = Field(default="", max_length=200)
    actor: ActorId = "aion"


class RoleplayCreateRequest(BaseModel):
    actor: ActorId = "aion"
    card_id: int | None = Field(default=None, ge=1)
    max_rounds: int = Field(default=4, ge=2, le=6)
    custom_scenario: str = Field(default="", max_length=300)
    title: str = Field(default="", max_length=120)


class RoleplayTurnRequest(BaseModel):
    english: str = Field(min_length=1, max_length=600)


def serialize_public_english_corner_payload(value):
    """Strip internal persistence fields from every JSON response."""
    if isinstance(value, list):
        return [
            serialize_public_english_corner_payload(item)
            for item in value
        ]
    if not isinstance(value, dict):
        return value

    is_audio_record = (
        "utterance_id" in value
        and "status" in value
        and any(
            key in value
            for key in ("voice", "file_path", "error")
        )
    )
    if is_audio_record:
        audio = {
            "id": value["id"],
            "utterance_id": value["utterance_id"],
            "status": value["status"],
        }
        if value["status"] == "ready":
            audio["url"] = (
                f"/api/english-corner/audio/{value['utterance_id']}"
            )
        elif value["status"] == "failed":
            audio["message"] = (
                "Audio is unavailable; retry is available."
            )
            audio["retry_url"] = (
                f"/api/english-corner/audio/{value['utterance_id']}/retry"
            )
        return audio

    private_fields = {
        "model_key",
        "tts_voice",
        "tts_voices_json",
        "role_voices",
        "voice",
        "file_path",
        "error",
        "audio_path",
        "audio_voice",
    }
    return {
        key: serialize_public_english_corner_payload(item)
        for key, item in value.items()
        if key not in private_fields
    }


def _public_participant_display_data() -> list[dict]:
    from chatroom import get_chatroom_names

    user_name, aion_name, connor_name = get_chatroom_names()
    return [
        {
            "id": "user",
            "name": user_name or "User",
            "avatar_url": "/public/UserIcon.png",
        },
        {
            "id": "aion",
            "name": aion_name or "AI",
            "avatar_url": "/public/gropicon1.png",
        },
        {
            "id": "connor",
            "name": connor_name or "Second AI",
            "avatar_url": "/public/codexicon.png",
        },
    ]


@router.get("/overview")
async def get_overview_route(
    db_path=Depends(get_english_corner_db_path),
):
    learning = await list_cards(
        "learning",
        limit=0,
        offset=0,
        db_path=db_path,
    )
    learned = await list_cards(
        "learned",
        limit=0,
        offset=0,
        db_path=db_path,
    )
    vocab = await list_vocab_book(limit=0, offset=0, db_path=db_path)
    roleplays = await list_roleplay_sessions(limit=0, offset=0, db_path=db_path)
    participants = _public_participant_display_data()
    return {
        "counts": {
            "learning": learning["total"],
            "learned": learned["total"],
        },
        "vocab_counts": vocab["counts"],
        "roleplay_count": roleplays["total"],
        "themes": THEMES,
        "styles": STYLES,
        "participants": participants,
        "actors": [
            participant
            for participant in participants
            if participant["id"] in {"aion", "connor"}
        ],
    }


@router.get("/voices")
async def get_english_corner_voices_route():
    configured_voices = []
    error = ""
    try:
        from routes.settings import tts_voice_list

        res = await tts_voice_list()
        if isinstance(res, dict):
            configured_voices = list(res.get("voices") or [])
            error = str(res.get("error") or "")
    except Exception:
        configured_voices = []

    seen = set()
    merged = []
    for voice in configured_voices:
        if not isinstance(voice, dict):
            continue
        uri = str(voice.get("uri") or "").strip()
        provider = str(voice.get("provider") or "").strip().lower()
        if not uri or uri in seen or uri.startswith("edge:") or provider == "edge":
            continue
        seen.add(uri)
        merged.append(voice)
    return {"voices": merged, "error": error}


@router.get("/cards")
async def list_cards_route(
    status: CardStatus = Query(...),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=1_000_000),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return serialize_public_english_corner_payload(
            await list_cards(
                status,
                limit=limit,
                offset=offset,
                db_path=db_path,
            )
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/context-options")
async def get_context_options_route(actor: ActorId = Query(...)):
    try:
        return await get_context_options(actor)
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/packs")
async def generate_learning_pack_route(body: LearningPackRequest):
    try:
        return serialize_public_english_corner_payload(
            await generate_learning_pack(
                body.actor,
                body.context_limit,
                body.request_id,
                tts_voice=body.tts_voice,
                theme=body.theme,
                style=body.style,
                custom_topic=body.custom_topic,
                role_voices=body.role_voices,
                snapshot_end=body.learning_day_end,
            )
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to generate the English learning pack; please retry.",
        ) from exc


@router.patch("/cards/{card_id}/status")
async def set_card_status_route(
    body: CardStatusRequest,
    card_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return serialize_public_english_corner_payload(
            await set_card_status(
                card_id,
                body.status,
                db_path=db_path,
            )
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/cards/{card_id}/practice")
async def submit_card_practice_route(
    body: CardPracticeRequest,
    card_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await submit_card_practice(
            card_id,
            kind=body.kind,
            user_answer=body.user_answer,
            prompt=body.prompt,
            expected_answer=body.expected_answer,
            actor=body.actor,
            db_path=db_path,
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to evaluate practice answer; please retry.",
        ) from exc


@router.get("/cards/{card_id}/practice")
async def list_card_practice_route(
    card_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return {"items": await list_card_practice(card_id, db_path=db_path)}
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/lookup")
async def lookup_word_route(
    body: WordLookupRequest,
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await lookup_word_in_context(
            body.term,
            sentence_en=body.sentence_en,
            sentence_zh=body.sentence_zh,
            actor=body.actor,
            db_path=db_path,
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to look up word right now; please retry.",
        ) from exc


@router.get("/wordbook")
async def list_wordbook_route(
    mastery: VocabFilter = Query("all"),
    q: str = Query("", max_length=120),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0, le=1_000_000),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await list_vocab_book(
            mastery=mastery,
            q=q,
            limit=limit,
            offset=offset,
            db_path=db_path,
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/wordbook")
async def save_wordbook_route(
    body: VocabCreateRequest,
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await save_vocab_entry(
            term=body.term,
            ipa=body.ipa,
            part_of_speech=body.part_of_speech,
            meaning=body.meaning,
            example_en=body.example_en,
            example_zh=body.example_zh,
            note=body.note,
            source_type=body.source_type,
            source_id=body.source_id,
            auto_enrich=body.auto_enrich,
            actor=body.actor,
            db_path=db_path,
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to save vocabulary entry right now; please retry.",
        ) from exc


@router.patch("/wordbook/{entry_id}")
async def update_wordbook_route(
    body: VocabUpdateRequest,
    entry_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await update_vocab_entry(
            entry_id,
            meaning=body.meaning,
            note=body.note,
            example_en=body.example_en,
            example_zh=body.example_zh,
            mastery=body.mastery,
            db_path=db_path,
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/wordbook/{entry_id}")
async def delete_wordbook_route(
    entry_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await delete_vocab_entry(entry_id, db_path=db_path)
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/wordbook/{entry_id}/review")
async def review_wordbook_route(
    body: VocabReviewRequest,
    entry_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await review_vocab_entry(entry_id, body.rating, db_path=db_path)
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.head("/word-audio")
@router.get("/word-audio")
async def get_word_audio_route(
    term: str = Query(..., min_length=1, max_length=120),
    voice: str = Query("", max_length=512),
    accent: Literal["us", "uk"] = Query("us"),
    db_path=Depends(get_english_corner_db_path),
    audio_dir=Depends(get_english_corner_audio_dir),
):
    try:
        path = await get_or_create_word_audio(
            term, voice=voice, accent=accent, audio_dir=audio_dir, db_path=db_path
        )
        return FileResponse(path, media_type="audio/mpeg")
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Word audio is unavailable right now.",
        ) from exc


@router.get("/roleplay/sessions")
async def list_roleplay_sessions_route(
    card_id: int | None = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=1_000_000),
    db_path=Depends(get_english_corner_db_path),
):
    return await list_roleplay_sessions(
        card_id=card_id, limit=limit, offset=offset, db_path=db_path
    )


@router.post("/roleplay/sessions")
async def start_roleplay_session_route(
    body: RoleplayCreateRequest,
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await start_roleplay_session(
            actor=body.actor,
            card_id=body.card_id,
            max_rounds=body.max_rounds,
            custom_scenario=body.custom_scenario,
            title=body.title,
            db_path=db_path,
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to start roleplay session; please retry.",
        ) from exc


@router.get("/roleplay/sessions/{session_id}")
async def get_roleplay_session_route(
    session_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await get_roleplay_session(session_id, db_path=db_path)
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/roleplay/sessions/{session_id}/turns")
async def submit_roleplay_turn_route(
    body: RoleplayTurnRequest,
    session_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await submit_roleplay_turn(
            session_id, body.english, db_path=db_path
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to continue roleplay; please retry.",
        ) from exc


@router.post("/roleplay/sessions/{session_id}/finish")
async def finish_roleplay_session_route(
    session_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await finish_roleplay_session(session_id, db_path=db_path)
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/roleplay/sessions/{session_id}")
async def delete_roleplay_session_route(
    session_id: int = ApiPath(..., ge=1),
    db_path=Depends(get_english_corner_db_path),
):
    try:
        return await delete_roleplay_session(session_id, db_path=db_path)
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/audio/{utterance_id}/retry")
async def retry_utterance_audio_route(
    utterance_id: int,
    db_path=Depends(get_english_corner_db_path),
    audio_dir=Depends(get_english_corner_audio_dir),
):
    try:
        return serialize_public_english_corner_payload(
            await retry_utterance_audio(
                utterance_id,
                db_path=db_path,
                audio_dir=audio_dir,
            )
        )
    except EnglishCornerValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EnglishCornerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.head("/audio/{utterance_id}")
@router.get("/audio/{utterance_id}")
async def get_utterance_audio_route(
    utterance_id: int,
    db_path=Depends(get_english_corner_db_path),
):
    audio = await get_utterance_audio(utterance_id, db_path=db_path)
    if audio is None:
        raise HTTPException(
            status_code=404,
            detail=f"Audio not found for utterance {utterance_id}.",
        )
    if (
        audio["status"] != "ready"
        or not Path(audio["file_path"]).is_file()
    ):
        raise HTTPException(
            status_code=404,
            detail=serialize_public_english_corner_payload(audio),
        )
    return FileResponse(audio["file_path"], media_type="audio/mpeg")
