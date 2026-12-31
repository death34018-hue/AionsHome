"""
Aion Chat — 入口文件
FastAPI app 创建、lifespan、静态文件挂载、路由注册
"""

import asyncio, json, logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
import sys

if __name__ == "__main__" and "--scheduled" in sys.argv:
    from scheduled_home import run
    run(Path(__file__).resolve())
    raise SystemExit(0)

_visitor_lounge_src = Path(__file__).resolve().parents[1] / "AionsHome-Visitor-Lounge" / "src"
if str(_visitor_lounge_src) not in sys.path:
    sys.path.insert(0, str(_visitor_lounge_src))

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
import mimetypes

# 过滤高频轮询路径的 access log，避免淹没有用的日志
class _QuietCamFilter(logging.Filter):
    _noisy = ("/api/cam/frame", "/api/cam/status")
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(p in msg for p in self._noisy)

logging.getLogger("uvicorn.access").addFilter(_QuietCamFilter())

# 静默 Windows asyncio ProactorEventLoop 连接重置的噪音日志
logging.getLogger("asyncio").setLevel(logging.CRITICAL)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from config import BASE_DIR, DATA_DIR, PUBLIC_DIR, UPLOADS_DIR, ALBUM_IMAGES_DIR, IMAGE_ANCHORS_DIR, SONGS_DIR, CODEX_UPLOADS_DIR, SCREENSHOTS_DIR, ALARM_TTS_DIR, load_cam_config
from database import init_db, get_db
from active_window_state import restore_active_windows
from agy_usage import UsageMonitor, monitor as agy_usage_monitor
from antigravity_acp import shutdown as shutdown_antigravity_acp
from antigravity_cli import update_loop as agy_update_loop
from codex_app_server import query_codex_quota
from ws import manager
from system_logs import router as system_logs_router
from security_access import SecurityAccessMiddleware, SecurityAccessService
from camera import cam
from voice import voice
from schedule import schedule_mgr

from routes import chat, cam as cam_routes, files, settings, memories
from routes import memory_library
from routes import user_profile
import post_sentinel
import kitchen_sentinel
from routes import kitchen as kitchen_routes
from routes import voice as voice_routes
from routes import music as music_routes
from routes import music_station as music_station_routes
from routes import taobao as taobao_routes
from routes import album as album_routes
from routes import schedule as schedule_routes
from routes import routines as routines_routes
from routes import private_memos as private_memos_routes
from routes import widget_control as widget_control_routes
from routes import location as location_routes
from routes import heart_whispers as heart_whispers_routes
from routes import moments as moments_routes
from routes import diary as diary_routes
from routes import activity as activity_routes
from routes import book as book_routes
from routes import theater as theater_routes
from routes import date_theater as date_theater_routes
from routes import ghost_forest as ghost_forest_routes
from routes import gift as gift_routes
from routes import fund as fund_routes
from routes import wallpaper as wallpaper_routes
from routes import playground as playground_routes
from routes import chatroom as chatroom_routes
from capabilities import pat_router
from chat_ambience import router as chat_ambience_router
from rps import router as rps_router
from routes import doudizhu as doudizhu_routes
from routes import table_games as table_games_routes
from routes import undercover as undercover_routes
from routes import seeky as seeky_routes
from routes import wallet as wallet_routes
from routes import connor_wallet as connor_wallet_routes
from routes import health as health_routes
from routes import band_commands as band_commands_routes
from routes import phone_screen as phone_screen_routes
from routes import floating_chat as floating_chat_routes
from routes import phone_camera as phone_camera_routes
from routes import search as search_routes
from routes import autonomy as autonomy_routes
from routes import persona_evolution as persona_evolution_routes
from routes import wishes as wishes_routes
from routes import doodle_board as doodle_board_routes
from routes import image_studio as image_studio_routes
from routes import xhs_lite as xhs_lite_routes
from routes import capabilities as capabilities_routes
from routes import english_corner as english_corner_routes
from routes import wechat as wechat_routes
from routes import sync as sync_routes
from routes import app_supervision as app_supervision_routes
from routes import homecoming as homecoming_routes
from routes import lounge_friends as lounge_friends_routes
from visitor_lounge.home_board import create_home_board_router, live_chat_enabled
from routes import lounge_context_bridge as lounge_context_bridge_routes
from lounge_context_bridge import get_bridge_token
from routes.security_access import create_security_access_router
from routes.security_access_report import create_security_access_report_router
from activity import pc_tracker, pc_display_tracker
from memory import auto_digest, close_embedding_client
from memory_compression import migrate_legacy_daily_capsules
from memory_compression_scheduler import auto_calendar_compression_loop
from chatroom import _connor_1v1_auto_digest_loop, get_chatroom_names
from fund import fund_scheduler
from music_station import init_music_station
from autonomy import idle_autonomy_mgr
from visitor_lounge.board_patrol import board_patrol_mgr
from persona_evolution import main_ai_persona_evolution_loop, connor_persona_evolution_loop
from asset_manifest import get_client_asset_manifest
from home_assistant_events import ha_event_listener
from ble_scale import ble_scale_listener
from wechat_openclaw_runtime import openclaw_weixin_runtime
from wechat_mode_dispatcher import wechat_mode_dispatcher
from qq_social_process import supervise as supervise_qq_social
from routes import qq_social as qq_social_routes
from routes import mood_status as mood_status_routes
from routes import desktop_presence as desktop_presence_routes
from desktop_presence import desktop_presence_mgr


security_access_service = SecurityAccessService(DATA_DIR / "security_access")
codex_usage_monitor = UsageMonitor(query_codex_quota, "Codex")


# ── 自动记忆总结定时任务 ──────────────────────────
AUTO_DIGEST_CHECK_INTERVAL_SECONDS = 20 * 60
AUTO_DIGEST_IDLE_SECONDS = 30 * 60
AUTO_DIGEST_FAILURE_COOLDOWN_SECONDS = 30 * 60


def _auto_digest_needs_retry(result: dict | None) -> bool:
    if not isinstance(result, dict) or not result.get("ok"):
        return True
    message = str(result.get("message") or "")
    return "锚点停在" in message or "锚点未变" in message


async def _run_auto_digest_check(
    state: dict,
    *,
    now_ts: float | None = None,
    get_db_fn=None,
    auto_digest_fn=None,
) -> str:
    import aiosqlite, time as _time

    db_getter = get_db_fn or get_db
    digest_call = auto_digest_fn or auto_digest
    latest_ts = 0.0
    async with db_getter() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT created_at FROM messages WHERE role='user' ORDER BY created_at DESC LIMIT 1"
        )
        row = await cur.fetchone()
        if row:
            latest_ts = max(latest_ts, float(row["created_at"]))
        cur = await db.execute(
            "SELECT m.created_at FROM chatroom_messages m "
            "JOIN chatroom_rooms r ON r.id = m.room_id "
            "WHERE (m.sender='user' AND r.type='group') OR r.type='peer_dm' "
            "ORDER BY m.created_at DESC LIMIT 1"
        )
        row = await cur.fetchone()
        if row:
            latest_ts = max(latest_ts, float(row["created_at"]))
    if latest_ts == 0:
        return "empty"
    if latest_ts <= float(state.get("settled_ts") or 0.0):
        return "already_settled"
    now = _time.time() if now_ts is None else float(now_ts)
    elapsed = now - latest_ts
    if elapsed < AUTO_DIGEST_IDLE_SECONDS:
        return "active"
    if now < float(state.get("retry_after") or 0.0):
        return "cooldown"
    print(f"[auto_digest] 用户已 {elapsed/60:.0f} 分钟未对话，开始自动总结")
    result = await digest_call()
    print(f"[auto_digest] {result.get('message', '')}")
    if _auto_digest_needs_retry(result):
        state["retry_after"] = now + AUTO_DIGEST_FAILURE_COOLDOWN_SECONDS
        return "retry_scheduled"
    state["settled_ts"] = latest_ts
    state["retry_after"] = 0.0
    return "settled"


async def _auto_digest_loop():
    """每 20 分钟检查一次，若用户已 30 分钟未发消息（Aion 私聊+群聊）则自动总结"""
    import time as _time

    state = {"settled_ts": 0.0, "retry_after": 0.0}
    while True:
        await asyncio.sleep(AUTO_DIGEST_CHECK_INTERVAL_SECONDS)
        try:
            await _run_auto_digest_check(state)
        except asyncio.CancelledError:
            break
        except Exception as e:
            state["retry_after"] = _time.time() + AUTO_DIGEST_FAILURE_COOLDOWN_SECONDS
            print(f"[auto_digest] ❌ 异常: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    from routine_schedule import init_routine_storage
    await init_routine_storage()
    from image_anchors import migrate_anchor_images
    await migrate_anchor_images()
    from expressive_voice import archive_legacy_audio
    await asyncio.to_thread(archive_legacy_audio)
    try:
        await post_sentinel.start()
    except Exception:
        logging.getLogger(__name__).exception("Post-sentinel startup skipped")
    await kitchen_sentinel.start()
    imported_music_requests = await init_music_station()
    if imported_music_requests:
        print(f"[music_station] 已补入 {imported_music_requests} 条历史点歌记录")
    await restore_active_windows()
    migrated_legacy_capsules = await migrate_legacy_daily_capsules()
    if migrated_legacy_capsules["main"] or migrated_legacy_capsules["chatroom"]:
        print(
            "[memory_compression] 旧版日常已登记为单日胶囊："
            f"主记忆 {migrated_legacy_capsules['main']} 条，"
            f"聊天室 {migrated_legacy_capsules['chatroom']} 条"
        )
    loop = asyncio.get_event_loop()
    cam.set_event_loop(loop)
    cam_cfg = load_cam_config()
    if cam_cfg.get("monitor_enabled"):
        if cam_cfg.get("active_source") == "esp32":
            cam.open_esp32()
        elif cam_cfg.get("active_source") == "phone":
            # Android camera arming is intentionally not restored after a
            # process restart; monitoring may run and report capture failure.
            cam.running = False
        else:
            cam.open_camera(cam_cfg["camera_index"])
        cam.start_monitoring()
    # 语音模块初始化
    voice.set_event_loop(loop)
    voice.set_ws_manager(manager)
    # 日程/闹铃模块初始化
    schedule_mgr.set_event_loop(loop)
    schedule_mgr.start()
    # PC 活动采集
    pc_tracker.set_event_loop(loop)
    try:
        pc_tracker.start()
    except Exception as e:
        print(f"[PCActivity] ❌ 启动异常: {e}")
    try:
        pc_display_tracker.start()
    except Exception as e:
        print(f"[PCDisplay] ❌ 启动异常: {e}")
    # 基金监控定时任务
    fund_scheduler.set_event_loop(loop)
    fund_scheduler.start()
    # 自动记忆总结定时任务
    digest_task = asyncio.create_task(_auto_digest_loop())
    cr_digest_task = asyncio.create_task(_connor_1v1_auto_digest_loop())
    from peer_dm import resume_pending, stop as stop_peer_dm
    await resume_pending()
    compression_task = asyncio.create_task(auto_calendar_compression_loop())
    persona_evolution_task = asyncio.create_task(main_ai_persona_evolution_loop())
    connor_persona_evolution_task = asyncio.create_task(connor_persona_evolution_loop())
    idle_autonomy_mgr.start()
    board_patrol_mgr.start()
    ha_event_listener.start()
    ble_scale_listener.start()
    wechat_mode_dispatcher.start()
    openclaw_weixin_runtime.start()
    qq_social_task = asyncio.create_task(supervise_qq_social())
    agy_update_task = asyncio.create_task(agy_update_loop())
    from agy_handoff import agy_handoff_mgr
    agy_handoff_mgr.start_scheduler()
    security_access_service.start(manager.broadcast)
    try:
        from billiards.service import get_service as billiards_service
        await billiards_service().start()
    except Exception as exc:
        print(f"[billiards] recovery skipped: {type(exc).__name__}")
    try:
        yield
    finally:
        await stop_peer_dm()
        await shutdown_antigravity_acp()
        qq_social_task.cancel()
        agy_update_task.cancel()
        await asyncio.gather(qq_social_task, agy_update_task, return_exceptions=True)
        from sentinel_dispatch import stop as stop_sentinel_dispatch
        await stop_sentinel_dispatch()
        await kitchen_sentinel.stop()
        await post_sentinel.stop()
        try:
            from billiards.service import get_service as billiards_service
            await billiards_service().stop()
        except Exception:
            pass
        try:
            await security_access_service.stop()
            await openclaw_weixin_runtime.stop()
            await wechat_mode_dispatcher.stop()
            await ha_event_listener.stop()
            await ble_scale_listener.stop()
            idle_autonomy_mgr.stop()
            await board_patrol_mgr.stop()
            connor_persona_evolution_task.cancel()
            persona_evolution_task.cancel()
            cr_digest_task.cancel()
            digest_task.cancel()
            compression_task.cancel()
            await asyncio.gather(
                connor_persona_evolution_task, persona_evolution_task,
                cr_digest_task, digest_task, compression_task,
                return_exceptions=True,
            )
            fund_scheduler.stop()
            pc_display_tracker.stop()
            pc_tracker.stop()
            schedule_mgr.stop()
            voice.stop()
            cam.close_camera()
        finally:
            await agy_handoff_mgr.stop_scheduler()
            await close_embedding_client()


app = FastAPI(lifespan=lifespan)

# 维修室 owns its routes and independent worker; companion chat is unchanged.
from repair_routes import router as repair_router
app.include_router(repair_router)

# Static files keep their existing URLs, so browsers must revalidate them. The
# Android app additionally uses /api/client-assets to share verified objects
# between LAN, Tailscale, and Cloudflare origins.
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import Response

_LOCAL_PREFIXES = ("127.", "192.168.", "::1", "localhost")

class NoCacheStaticMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # 壁纸大文件只允许本地 IP 访问，远程设备不需要也避免占带宽
        if request.url.path.startswith("/public/wallpaper/"):
            client_ip = request.client.host if request.client else ""
            if not any(client_ip.startswith(p) for p in _LOCAL_PREFIXES):
                return Response("wallpaper only available on local network", status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            if (request.url.path.startswith("/static/vendor/strudel-1.3.0/")
                    and response.status_code in (200, 206, 304)):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable, no-transform"
            else:
                response.headers["Cache-Control"] = "public, max-age=0, must-revalidate, no-transform"
        elif response.headers.get("content-type", "").split(";", 1)[0] == "text/html":
            # Cloudflare's injected analytics changes the document hash and
            # prevents Android from activating the entire verified asset bundle.
            cache_control = response.headers.get("Cache-Control", "no-store")
            if "no-transform" not in cache_control.lower():
                response.headers["Cache-Control"] = cache_control + ", no-transform"
        return response

app.add_middleware(NoCacheStaticMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
app.add_middleware(SecurityAccessMiddleware, service=security_access_service)

# 静态文件
mimetypes.add_type("application/vnd.android.package-archive", ".apk")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.mount("/entertainment-assets", StaticFiles(directory=str(BASE_DIR / "entertainment"), check_dir=False), name="entertainment-assets")
# 更具体的相册挂载必须在 /uploads 之前；URL 兼容聊天附件，磁盘目录独立。
app.mount("/uploads/album", StaticFiles(directory=str(ALBUM_IMAGES_DIR)), name="album-images")
app.mount("/image-anchors", StaticFiles(directory=str(IMAGE_ANCHORS_DIR)), name="image-anchors")
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")
app.mount("/songs", StaticFiles(directory=str(SONGS_DIR)), name="songs")
app.mount("/cr-uploads", StaticFiles(directory=str(CODEX_UPLOADS_DIR)), name="cr-uploads")
app.mount("/public", StaticFiles(directory=str(PUBLIC_DIR)), name="public")
app.mount("/alarm-tts", StaticFiles(directory=str(ALARM_TTS_DIR)), name="alarm-tts")
app.mount("/screenshots", StaticFiles(directory=str(SCREENSHOTS_DIR)), name="screenshots")
app.mount("/aion-pet", StaticFiles(directory=str(BASE_DIR.parent / "AionPet")), name="aion-pet")

# 路由
app.include_router(chat.router)
app.include_router(system_logs_router)
app.include_router(cam_routes.router)
app.include_router(files.router)
from network_check import router as network_check_router
app.include_router(network_check_router)
from chat_thumbnails import create_router as create_chat_thumbnail_router
app.include_router(create_chat_thumbnail_router({
    "/uploads/album/": ALBUM_IMAGES_DIR,
    "/uploads/": UPLOADS_DIR,
    "/cr-uploads/": CODEX_UPLOADS_DIR,
    "/public/": PUBLIC_DIR,
    "/screenshots/": SCREENSHOTS_DIR,
}, DATA_DIR / "chat_thumbnails"))
app.include_router(settings.router)
app.include_router(memories.router)
app.include_router(memory_library.router)
app.include_router(user_profile.router)
app.include_router(kitchen_routes.router)
app.include_router(voice_routes.router)
app.include_router(music_routes.router)
app.include_router(music_station_routes.router)
app.include_router(taobao_routes.router)
app.include_router(album_routes.router)
app.include_router(schedule_routes.router)
app.include_router(routines_routes.router)
app.include_router(private_memos_routes.router)
app.include_router(widget_control_routes.router)
app.include_router(location_routes.router)
app.include_router(heart_whispers_routes.router)
app.include_router(moments_routes.router)
app.include_router(diary_routes.router)
app.include_router(activity_routes.router)
app.include_router(book_routes.router)
app.include_router(theater_routes.router)
app.include_router(date_theater_routes.router)
app.include_router(ghost_forest_routes.router)
app.include_router(gift_routes.router)
app.include_router(fund_routes.router)
app.include_router(wallpaper_routes.router)
app.include_router(playground_routes.router)
app.include_router(chatroom_routes.router)
app.include_router(pat_router)
app.include_router(chat_ambience_router)
app.include_router(desktop_presence_routes.router)
from routes import agy_handoff as agy_handoff_routes
app.include_router(agy_handoff_routes.router)
app.include_router(rps_router)
app.include_router(doudizhu_routes.router)
app.include_router(table_games_routes.router)
app.include_router(undercover_routes.router)
# Optional game: failures must not prevent the rest of the home from starting.
try:
    from billiards.routes import install as install_billiards
    install_billiards(app)
    from asset_manifest import enable_billiards_assets
    enable_billiards_assets()
except Exception as exc:
    print(f"[billiards] module unavailable: {type(exc).__name__}")
try:
    from hologram_avatar_bridge import router as hologram_avatar_router
    app.include_router(hologram_avatar_router)
except Exception as exc:
    print(f"[hologram_avatar] module unavailable: {type(exc).__name__}")
app.include_router(seeky_routes.router)
app.include_router(wallet_routes.router)
app.include_router(connor_wallet_routes.router)
app.include_router(health_routes.router)
app.include_router(band_commands_routes.router)
app.include_router(phone_screen_routes.router)
app.include_router(floating_chat_routes.router)
app.include_router(phone_camera_routes.router)
app.include_router(search_routes.router)
app.include_router(autonomy_routes.router)
app.include_router(persona_evolution_routes.router)
app.include_router(wishes_routes.router)
app.include_router(doodle_board_routes.router)
app.include_router(image_studio_routes.router)
app.include_router(xhs_lite_routes.router)
app.include_router(capabilities_routes.router)
from routes import compositions as composition_routes
app.include_router(composition_routes.router)
from routes import web_cards as web_card_routes
app.include_router(web_card_routes.router)
app.include_router(english_corner_routes.router)
app.include_router(wechat_routes.router)
app.include_router(qq_social_routes.router)
app.include_router(mood_status_routes.router)
app.include_router(sync_routes.router)
app.include_router(app_supervision_routes.router)
app.include_router(homecoming_routes.router)
app.include_router(lounge_friends_routes.router)
app.include_router(create_home_board_router())
get_bridge_token()
app.include_router(lounge_context_bridge_routes.router)
app.include_router(create_security_access_router(security_access_service))
app.include_router(create_security_access_report_router(DATA_DIR / "security_access", BASE_DIR / "security-access-report.html"))


@app.get("/api/client-assets")
async def client_assets():
    return JSONResponse(
        get_client_asset_manifest(),
        headers={"Cache-Control": "no-store"},
    )


# 页面
@app.get('/kitchen')
async def kitchen_page():
    return FileResponse(BASE_DIR / 'static' / 'kitchen.html', headers={'Cache-Control': 'no-cache, no-store'})


@app.get("/")
async def home():
    return FileResponse(BASE_DIR / "static" / "home.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/chat")
async def chat_page():
    return FileResponse(BASE_DIR / "static" / "chat.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/toys")
@app.get("/whisper")
async def whisper_page():
    return FileResponse(BASE_DIR / "static" / "whisper.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/toys/sosexy")
@app.get("/whisper/sosexy")
async def sosexy_toy_page():
    return FileResponse(BASE_DIR / "static" / "toy-sosexy.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/toys/ankni")
async def ankni_toy_page():
    return FileResponse(BASE_DIR / "static" / "toy-ankni.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/toys/svakom")
@app.get("/whisper/svakom")
async def svakom_toy_page():
    return FileResponse(BASE_DIR / "static" / "toy-svakom.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/album")
async def album_page():
    return FileResponse(BASE_DIR / "static" / "album.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/music-station")
async def music_station_page():
    return FileResponse(BASE_DIR / "static" / "music-station.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/music-box")
async def music_box_page():
    return FileResponse(BASE_DIR / "static" / "music-box.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/taobao")
async def taobao_page():
    return FileResponse(BASE_DIR / "static" / "taobao.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/settings")
async def settings_page():
    return FileResponse(BASE_DIR / "static" / "settings.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/usage")
async def usage_page():
    return FileResponse(BASE_DIR / "static" / "usage.html", headers={"Cache-Control": "no-store"})

@app.get("/api/usage/agy")
async def get_agy_usage():
    return JSONResponse(agy_usage_monitor.snapshot, headers={"Cache-Control": "no-store"})

@app.get("/api/usage")
async def get_usage():
    _, ai_name, companion_name = get_chatroom_names()
    return JSONResponse({
        "agy": {**agy_usage_monitor.snapshot, "display_name": ai_name},
        "codex": {**codex_usage_monitor.snapshot, "display_name": companion_name},
    }, headers={"Cache-Control": "no-store"})

@app.post("/api/usage/{source}/refresh")
async def refresh_usage(source: Literal["agy", "codex"]):
    monitor = agy_usage_monitor if source == "agy" else codex_usage_monitor
    await monitor.refresh()
    return JSONResponse(monitor.snapshot, headers={"Cache-Control": "no-store"})

@app.get("/tts-test")
async def tts_test_page():
    return FileResponse(BASE_DIR / "static" / "tts-test.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/lounge-friends")
async def lounge_friends_page():
    if not live_chat_enabled():
        return RedirectResponse("/lounge-board", status_code=307)
    return FileResponse(BASE_DIR / "static" / "lounge-friends.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/capabilities")
async def capabilities_page():
    return FileResponse(BASE_DIR / "static" / "capabilities.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/english-corner")
async def english_corner_page():
    return FileResponse(BASE_DIR / "static" / "english-corner.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/app-supervision")
async def app_supervision_page():
    return FileResponse(BASE_DIR / "static" / "app-supervision.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/worldbook")
async def worldbook_page():
    return FileResponse(BASE_DIR / "static" / "worldbook.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/memory")
async def memory_page():
    return FileResponse(BASE_DIR / "static" / "memory.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/user-profile")
async def user_profile_page():
    return FileResponse(BASE_DIR / "static" / "user-profile.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/memory-compression")
async def memory_compression_page():
    return FileResponse(BASE_DIR / "static" / "memory-compression.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/schedule")
async def schedule_page():
    return FileResponse(BASE_DIR / "static" / "schedule.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/camera")
async def camera_page():
    return FileResponse(BASE_DIR / "static" / "camera.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/monitor-logs")
async def monitor_logs_page():
    return FileResponse(BASE_DIR / "static" / "monitor-logs.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/location")
async def location_page():
    return FileResponse(BASE_DIR / "static" / "location.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/heart-whispers")
async def heart_whispers_page():
    return FileResponse(BASE_DIR / "static" / "heart-whispers.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/moments")
async def moments_page():
    return FileResponse(BASE_DIR / "static" / "moments.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/diary")
async def diary_page():
    return FileResponse(BASE_DIR / "static" / "diary.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/activity-logs")
async def activity_logs_page():
    return FileResponse(BASE_DIR / "static" / "activity-logs.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/family-dynamics")
async def family_dynamics_page():
    return FileResponse(BASE_DIR / "static" / "family-dynamics.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/reading")
async def reading_page():
    return FileResponse(BASE_DIR / "static" / "reading.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/theater")
async def theater_page():
    return FileResponse(BASE_DIR / "static" / "theater.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/date-theater")
async def date_theater_page():
    return FileResponse(BASE_DIR / "static" / "date_theater.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/ghost-forest")
async def ghost_forest_page():
    return FileResponse(BASE_DIR / "static" / "ghost-forest.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/gift")
async def gift_page():
    return FileResponse(BASE_DIR / "static" / "gift.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/fund")
async def fund_page():
    return FileResponse(BASE_DIR / "static" / "fund.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/wallpaper")
async def wallpaper_page():
    return FileResponse(BASE_DIR / "static" / "wallpaper.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/playground")
async def playground_page():
    lobby = BASE_DIR / "entertainment" / "lobby.html"
    return FileResponse(lobby if lobby.is_file() else BASE_DIR / "static" / "playground.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/playground/explore")
async def playground_explore_page():
    return FileResponse(BASE_DIR / "static" / "playground.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/chatroom")
async def chatroom_page():
    return FileResponse(BASE_DIR / "static" / "chatroom.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/doudizhu")
async def doudizhu_page():
    return FileResponse(BASE_DIR / "static" / "doudizhu.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/liars-dice")
@app.get("/texas-holdem")
async def table_games_page():
    return FileResponse(BASE_DIR / "static" / "table-games.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/undercover")
async def undercover_page():
    return FileResponse(BASE_DIR / "static" / "undercover.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/seeky")
async def seeky_page():
    return FileResponse(BASE_DIR / "static" / "seeky.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/wishes")
async def wishes_page():
    return FileResponse(BASE_DIR / "static" / "wishes.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/doodle-board")
async def doodle_board_page():
    return FileResponse(BASE_DIR / "static" / "doodle-board.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/image-studio")
async def image_studio_page():
    return FileResponse(BASE_DIR / "static" / "image-studio.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/xhs-lite")
async def xhs_lite_page():
    return FileResponse(BASE_DIR / "static" / "xhs-lite.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/xhs-lite-logs")
async def xhs_lite_logs_page():
    return FileResponse(BASE_DIR / "static" / "xhs-lite-logs.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/health")
async def health_page():
    return FileResponse(BASE_DIR / "static" / "health.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/hug")
async def hug_page():
    return FileResponse(BASE_DIR / "static" / "hug.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/pet")
async def pet_page():
    return FileResponse(BASE_DIR / "static" / "pet.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

# PWA：Service Worker 必须从根路径提供，作用域才能覆盖所有页面
@app.get("/sw.js")
async def service_worker():
    return FileResponse(BASE_DIR / "static" / "sw.js", media_type="application/javascript")

@app.get("/manifest.json")
async def manifest():
    return FileResponse(BASE_DIR / "static" / "manifest.json", media_type="application/manifest+json")

# WebSocket
@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await manager.connect(ws)
    try:
        while True:
            text = await ws.receive_text()
            try:
                msg = json.loads(text)
                if msg.get("type") == "ping":
                    await ws.send_text(json.dumps({"type": "pong"}))
                elif msg.get("type") == "tts_state":
                    try:
                        active_at = float(msg.get("active_at")) if msg.get("active_at") is not None else None
                    except (TypeError, ValueError):
                        active_at = None
                    manager.set_tts_state(
                        ws,
                        msg.get("enabled", False),
                        msg.get("voice", ""),
                        can_play=msg.get("can_play", True),
                        active_at=active_at,
                    )
                elif msg.get("type") == "tts_handoff_background":
                    await manager.handoff_tts_to_background(ws, msg.get("items") or [])
                elif msg.get("type") == "register_client":
                    manager.register_client_id(ws, msg.get("client_id", ""))
                    await manager.flush_pending_background_handoff(ws)
                elif msg.get("type") == "pet_state":
                    manager.set_pet_state(ws, msg.get("enabled", False))
                elif msg.get("type") == "desktop_state":
                    manager.set_desktop_state(ws, msg.get("data") if msg.get("enabled", True) else None)
                    await manager.broadcast({
                        "type": "capability_config_changed",
                        "data": {"key": "desktop_presence"},
                    })
                elif msg.get("type") == "desktop_heartbeat":
                    desktop_presence_mgr.handle_heartbeat(msg.get("data") or {})
                elif msg.get("type") == "desktop_event":
                    await desktop_presence_mgr.handle_desktop_event(msg.get("data") or {})
                elif msg.get("type") == "web_music_playing":
                    await desktop_presence_mgr.handle_web_music_playing(
                        source=str(msg.get("source") or "web")
                    )
                elif msg.get("type") == "step_diag":
                    # 手机回传的步数传感器诊断 → 转发给所有浏览器客户端
                    await manager.broadcast(msg, exclude=ws)
                elif msg.get("type") == "alarm_dismissed":
                    await manager.broadcast(
                        {"type": "schedule_alarm_dismissed", "data": {"id": str(msg.get("id") or "")}},
                        exclude=ws,
                    )
            except (json.JSONDecodeError, Exception):
                pass
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logging.getLogger("ws").warning("WS endpoint error: %s", e)
    finally:
        was_desktop = ws in manager.desktop_clients
        manager.disconnect(ws)
        if was_desktop:
            try:
                await manager.broadcast({
                    "type": "capability_config_changed",
                    "data": {"key": "desktop_presence"},
                })
            except Exception:
                pass


if __name__ == "__main__":
    import uvicorn
    import sys
    if "--reload" in sys.argv:
        uvicorn.run("main:app", host="0.0.0.0", port=8080, reload=True)
    else:
        uvicorn.run("main:app", host="0.0.0.0", port=8080, reload=False)
