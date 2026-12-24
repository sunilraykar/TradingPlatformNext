import asyncio
import logging
import webbrowser
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.account import router as account_router
from app.api.accumulation import router as accumulation_router
from app.api.apiplatform_auth import router as apiplatform_auth_router
from app.api.apiplatform_blast import router as apiplatform_blast_router
from app.api.apiplatform_blast import run_idaddy_blast_refresh_scheduler
from app.api.apiplatform_option_chain import router as apiplatform_option_chain_router
from app.api.market_regime import router as market_regime_router
from app.api.apiplatform_swing import router as apiplatform_swing_router
from app.api.auth import router as auth_router
from app.api.autotrender_auth import router as autotrender_auth_router
from app.api.autotrender_market_data import router as autotrender_market_data_router
from app.api.kite_instruments import router as kite_instruments_router
from app.api.notifications import router as notifications_router
from app.api.routes import router
from app.api.subscription_test import router as subscription_test_router
from app.api.system_logs import ensure_logs_schema, record_event
from app.api.system_logs import router as system_logs_router
from app.api.telegram import router as telegram_router
from app.api.trades import ensure_live_exit_schema
from app.api.trades import router as trades_router
from app.auth.security import get_session_user, verify_csrf_token
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.providers.apiplatform.registry import configure_apiplatform, shutdown_apiplatform
from app.providers.autotrender.auth import AutoTrenderAuth
from app.providers.kite.client import KiteAuthenticationError, KiteProvider, KiteProviderError
from app.providers.kite.registry import (
    clear_active_kite_session,
    configure_active_kite_session,
)
from app.services import (
    auto_exit_profitable_trades,
    autotrender_cache_snapshot,
    autotrender_exit_monitor,
    autotrender_kite_execution,
    autotrender_paper_trade_worker,
    kite_trade_notifications,
    live_market_data,
    market_regime_worker,
    notification_scheduler,
    paper_option_market_close,
    swing_accumulation,
    swing_cash_oi_worker,
    swing_futures_oi_worker,
    swing_trade_worker,
    system_alerts,
    telegram_dispatcher,
    trade_terminal,
)
from app.services.apiplatform_symbol_master import run_startup_symbol_master_refresh
from app.services.autotrender_cache import AutoTrenderCache
from app.services.kite_instrument_master import run_daily_instrument_refresh_scheduler
from app.services.kite_portfolio_snapshots import (
    ensure_portfolio_snapshot_schema,
    run_daily_portfolio_snapshot_scheduler,
)
from app.services.kite_pnl_calendar import ensure_pnl_calendar_schema, run_pnl_calendar_scheduler
from app.services.kite_session_reset import run_daily_reset_scheduler
from app.services.kite_sessions import (
    KiteSessionStoreError,
    load_session,
    reset_sessions,
)
from app.services.live_quotes import live_quotes
from app.services.notification_events import ensure_notification_schema

logger = logging.getLogger(__name__)


async def _restore_kite_session() -> None:
    settings = get_settings()
    if not settings.kite_api_key:
        logger.warning("KITE_API_KEY is not configured; automatic Kite login is unavailable")
        return
    try:
        saved = load_session()
    except KiteSessionStoreError:
        logger.exception("Unable to restore the saved Kite session")
        saved = None

    if saved:
        user_id, access_token = saved
        configure_active_kite_session(access_token)
        try:
            profile = KiteProvider(settings.kite_api_key, access_token).profile()
            logger.info("Restored saved Kite session for user %s", profile.get("user_id", user_id))
            try:
                live_market_data.start()
            except Exception:
                logger.exception("Kite session restored but WebSocket startup failed")
            return
        except KiteAuthenticationError:
            logger.info("Saved Kite session was rejected by Kite; login is required")
            try:
                reset_sessions()
            except KiteSessionStoreError:
                logger.exception("Could not mark the invalid saved Kite session as expired")
            clear_active_kite_session()
        except KiteProviderError:
            # A gateway/network failure does not prove that the saved token is invalid.
            # Preserve it so a transient Kite outage cannot silently log the user out.
            logger.warning(
                "Could not validate saved Kite session because Kite API is unavailable; preserving session"
            )
            try:
                live_market_data.start()
            except Exception:
                logger.exception("Saved Kite session retained but WebSocket startup failed")
            return
    elif settings.kite_access_token:
        try:
            KiteProvider(settings.kite_api_key, settings.kite_access_token).profile()
            logger.info("Using configured Kite access token")
            configure_active_kite_session(settings.kite_access_token)
            try:
                live_market_data.start()
            except Exception:
                logger.exception("Configured Kite access token is valid but WebSocket startup failed")
            return
        except KiteAuthenticationError:
            logger.info("Configured Kite access token was rejected; login is required")
        except KiteProviderError:
            logger.warning(
                "Could not validate configured Kite access token because Kite API is unavailable; preserving session"
            )
            configure_active_kite_session(settings.kite_access_token)
            try:
                live_market_data.start()
            except Exception:
                logger.exception("Configured Kite session retained but WebSocket startup failed")
            return

    if settings.kite_auto_login_enabled and settings.app_env.lower() == "development":
        login_url = KiteProvider.login_url(settings.kite_api_key)
        opened = webbrowser.open(login_url)
        logger.info("Kite login required; browser launch requested (opened=%s)", opened)


@asynccontextmanager
async def lifespan(application: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        ensure_logs_schema()
        record_event('SYSTEM', 'INFO', 'Application startup logging initialized', operation='startup')
    except Exception:
        logger.exception('Unable to initialize persisted system logs')

    # Local API-only mode: do not initialize trading services or background workers.
    if settings.dev_safe_mode:
        logger.warning("DEV_SAFE_MODE enabled: trading services and background workers are disabled.")
        yield
        return

    ensure_notification_schema()
    swing_accumulation.ensure_schema()
    swing_trade_worker.ensure_schema()
    autotrender_kite_execution.ensure_schema()
    ensure_live_exit_schema()
    system_alerts.install_system_alert_handler()
    ensure_portfolio_snapshot_schema()
    ensure_pnl_calendar_schema()
    market_regime_worker.ensure_schema()
    # Restore a valid persisted APIPLATFORM JWT without starting another login.
    apiplatform_client = configure_apiplatform()
    application.state.apiplatform_auth = apiplatform_client.auth
    application.state.apiplatform_client = apiplatform_client
    if not hasattr(application.state, "autotrender_auth"):
        application.state.autotrender_auth = AutoTrenderAuth()
    # The API, market-data cache, snapshot scheduler, and signal worker must all
    # use this one auth/session owner. Never let a worker create its own instance.
    autotrender_paper_trade_worker.configure_auth(application.state.autotrender_auth)
    if not hasattr(application.state, "autotrender_cache"):
        application.state.autotrender_cache = AutoTrenderCache(application.state.autotrender_auth)
    trade_terminal.hydrate_cache()
    live_quotes.add_listener(trade_terminal.apply_quote_to_open_trades)
    try:
        await _restore_kite_session()
    except Exception:
        # Optional broker-session restoration must never prevent the API from starting.
        # This also covers invalid/missing proxy configuration and unexpected Kite SDK
        # initialization errors. Kite-dependent operations will surface their own errors.
        clear_active_kite_session()
        logger.exception(
            "Kite session restoration failed; continuing startup without an active Kite session"
        )
    # Default AutoTrender index feeds are registered on every backend start.
    # Desired tokens remain in memory and will be applied when Kite is authenticated.
    live_market_data.subscribe_autotrender_indices()
    trade_terminal.subscribe_open_trades()
    reset_task = asyncio.create_task(run_daily_reset_scheduler())
    trade_task = asyncio.create_task(trade_terminal.run_maintenance_scheduler())
    instrument_task = asyncio.create_task(run_daily_instrument_refresh_scheduler())
    auto_exit_task = asyncio.create_task(auto_exit_profitable_trades.run_auto_exit_scheduler())
    paper_market_close_task = asyncio.create_task(paper_option_market_close.run_market_close_scheduler())
    autotrender_worker_task = asyncio.create_task(autotrender_paper_trade_worker.run_scheduler())
    autotrender_kite_execution_task = asyncio.create_task(autotrender_kite_execution.run_scheduler())
    autotrender_exit_monitor_task = asyncio.create_task(autotrender_exit_monitor.run_scheduler())
    autotrender_snapshot_task = asyncio.create_task(
        autotrender_cache_snapshot.run_daily_snapshot_scheduler(application.state.autotrender_auth)
    )
    telegram_dispatch_task = asyncio.create_task(telegram_dispatcher.run_scheduler())
    notification_schedule_task = asyncio.create_task(notification_scheduler.run_scheduler())
    kite_trade_notification_task = asyncio.create_task(kite_trade_notifications.run_scheduler())
    portfolio_snapshot_task = asyncio.create_task(run_daily_portfolio_snapshot_scheduler())
    pnl_calendar_task = asyncio.create_task(run_pnl_calendar_scheduler())
    apiplatform_symbol_master_task = asyncio.create_task(
        run_startup_symbol_master_refresh(apiplatform_client)
    )
    idaddy_blast_refresh_task = asyncio.create_task(run_idaddy_blast_refresh_scheduler())
    swing_trade_worker_task = asyncio.create_task(swing_trade_worker.run_swing_trade_worker())
    swing_accumulation_task = asyncio.create_task(swing_accumulation.run_scheduler())
    swing_cash_oi_task = asyncio.create_task(swing_cash_oi_worker.run_scheduler())
    swing_futures_oi_task = asyncio.create_task(swing_futures_oi_worker.run_scheduler())
    market_regime_task = asyncio.create_task(market_regime_worker.run_scheduler())
    try:
        yield
    finally:
        live_quotes.remove_listener(trade_terminal.apply_quote_to_open_trades)
        tasks = (
            reset_task, trade_task, instrument_task, auto_exit_task, paper_market_close_task,
            autotrender_worker_task, autotrender_kite_execution_task, autotrender_exit_monitor_task,
            autotrender_snapshot_task, telegram_dispatch_task,
            notification_schedule_task, kite_trade_notification_task, portfolio_snapshot_task, pnl_calendar_task,
            apiplatform_symbol_master_task, idaddy_blast_refresh_task, swing_trade_worker_task,
            swing_accumulation_task,
            swing_cash_oi_task, swing_futures_oi_task, market_regime_task,
        )
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        shutdown_apiplatform()


def _allowed_cors_origins(settings) -> set[str]:
    origins = {
        origin.strip().rstrip("/")
        for origin in settings.cors_allowed_origins.split(",")
        if origin.strip()
    }
    if settings.app_public_url:
        origins.add(settings.app_public_url.rstrip("/"))
    if settings.app_env.strip().lower() not in {"production", "prod"}:
        origins.update({"http://localhost:5173", "http://127.0.0.1:5173"})
    return origins


settings = get_settings()
app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(_allowed_cors_origins(settings)),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    allow_headers=["Accept", "Content-Type", "Authorization", "X-CSRF-Token"],
)
app.include_router(auth_router, prefix="/api/v1")
app.include_router(router, prefix="/api/v1")
app.include_router(account_router, prefix="/api/v1")
app.include_router(accumulation_router, prefix="/api/v1")
app.include_router(autotrender_auth_router, prefix="/api/v1")
app.include_router(apiplatform_auth_router, prefix="/api/v1")
app.include_router(apiplatform_blast_router, prefix="/api/v1")
app.include_router(apiplatform_option_chain_router, prefix="/api/v1")
app.include_router(market_regime_router, prefix="/api/v1")
app.include_router(apiplatform_swing_router, prefix="/api/v1")
app.include_router(autotrender_market_data_router, prefix="/api/v1")
app.include_router(subscription_test_router, prefix="/api/v1")
app.include_router(trades_router, prefix="/api/v1")
app.include_router(telegram_router, prefix="/api/v1")
app.include_router(notifications_router, prefix="/api/v1")
app.include_router(kite_instruments_router, prefix="/api/v1")
app.include_router(system_logs_router, prefix="/api/v1")


PUBLIC_AUTH_PATHS = {
    "/api/v1/auth/csrf",
    "/api/v1/auth/bootstrap/status",
    "/api/v1/auth/bootstrap",
    "/api/v1/auth/verify-email",
    "/api/v1/auth/verification/resend",
    "/api/v1/auth/invitations/accept",
    "/api/v1/auth/password/forgot",
    "/api/v1/auth/password/reset",
    "/api/v1/auth/login",
}


@app.middleware("http")
async def application_authentication(request: Request, call_next):
    settings = get_settings()
    path = request.url.path
    if settings.app_env.lower() == "test" or request.method == "OPTIONS":
        return await call_next(request)
    if not path.startswith("/api/v1/"):
        return await call_next(request)

    allowed_origins = _allowed_cors_origins(settings)
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in allowed_origins:
        return JSONResponse(status_code=403, content={"detail": "Request origin is not allowed"})

    if request.method not in {"GET", "HEAD"}:
        csrf_cookie = request.cookies.get(settings.csrf_cookie_name)
        csrf_header = request.headers.get("x-csrf-token")
        if (
            not csrf_cookie
            or not csrf_header
            or csrf_cookie != csrf_header
            or not verify_csrf_token(csrf_header)
        ):
            return JSONResponse(status_code=403, content={"detail": "CSRF validation failed"})

    if path in PUBLIC_AUTH_PATHS:
        return await call_next(request)

    # In local safe mode, allow authentication APIs only.
    # All trading, provider and notification APIs are blocked.
    if settings.dev_safe_mode and not path.startswith("/api/v1/auth/"):
        return JSONResponse(
            status_code=503,
            content={"detail": "API disabled in local development safe mode"},
        )

    if path == "/api/v1/kite/callback":
        return await call_next(request)

    raw_session = request.cookies.get(settings.session_cookie_name)
    user = get_session_user(raw_session)
    if not user:
        return JSONResponse(status_code=401, content={"detail": "Authentication required"})
    if user["role"] == "VIEWER" and request.method not in {"GET", "HEAD"}:
        viewer_session_action = (
            path == "/api/v1/auth/logout"
            or (request.method == "DELETE" and path.startswith("/api/v1/auth/sessions/"))
        )
        if not viewer_session_action:
            return JSONResponse(status_code=403, content={"detail": "Viewer accounts have read-only access"})
    request.state.application_user = user
    try:
        return await call_next(request)
    except Exception:
        logger.exception('Unhandled API request exception path=%s method=%s', path, request.method)
        return JSONResponse(status_code=500, content={'detail': 'Internal server error'})


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok", "service": "trading-platform-next"}
