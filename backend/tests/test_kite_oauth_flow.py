from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes


def _client() -> TestClient:
    application = FastAPI()
    application.include_router(routes.router, prefix="/api/v1")
    return TestClient(application, base_url="https://testserver")


def _configure(monkeypatch) -> None:
    monkeypatch.setattr(
        routes,
        "get_settings",
        lambda: SimpleNamespace(
            kite_api_key="test-api-key",
            kite_redirect_url="https://trade.sunraytech.in/api/v1/kite/callback",
        ),
    )


def test_kite_login_url_sets_secure_short_lived_state_cookie(monkeypatch):
    _configure(monkeypatch)
    client = _client()

    response = client.get("/api/v1/kite/login-url")

    assert response.status_code == 200
    assert response.cookies.get(routes.KITE_LOGIN_STATE_COOKIE)
    cookie_header = response.headers["set-cookie"].lower()
    assert "httponly" in cookie_header
    assert "secure" in cookie_header
    assert "samesite=lax" in cookie_header
    assert "max-age=600" in cookie_header
    assert "path=/api/v1/kite/callback" in cookie_header

    query = parse_qs(urlparse(response.json()["login_url"]).query)
    redirect_params = parse_qs(query["redirect_params"][0])
    assert redirect_params["state"][0] == response.cookies[routes.KITE_LOGIN_STATE_COOKIE]


def test_kite_callback_exchanges_token_only_with_matching_state(monkeypatch):
    _configure(monkeypatch)
    exchanged = []
    monkeypatch.setattr(routes, "_exchange_and_save", lambda token: exchanged.append(token) or "SUNIL")
    client = _client()

    login = client.get("/api/v1/kite/login-url")
    state = parse_qs(urlparse(login.json()["login_url"]).query)["redirect_params"][0]
    state = parse_qs(state)["state"][0]

    callback = client.get(
        "/api/v1/kite/callback",
        params={"request_token": "one-time-request-token", "state": state},
    )

    assert callback.status_code == 200
    assert exchanged == ["one-time-request-token"]
    assert callback.headers["cache-control"] == "no-store"
    assert callback.headers["referrer-policy"] == "no-referrer"
    assert "max-age=0" in callback.headers["set-cookie"].lower()


def test_kite_callback_rejects_missing_or_mismatched_state(monkeypatch):
    _configure(monkeypatch)
    exchanged = []
    monkeypatch.setattr(routes, "_exchange_and_save", lambda token: exchanged.append(token))
    client = _client()

    login = client.get("/api/v1/kite/login-url")
    state = parse_qs(urlparse(login.json()["login_url"]).query)["redirect_params"][0]
    state = parse_qs(state)["state"][0]

    callback = client.get(
        "/api/v1/kite/callback",
        params={"request_token": "must-not-be-exchanged", "state": state + "-tampered"},
    )

    assert callback.status_code == 400
    assert exchanged == []


def test_kite_cancelled_callback_does_not_require_request_token(monkeypatch):
    _configure(monkeypatch)
    exchanged = []
    monkeypatch.setattr(routes, "_exchange_and_save", lambda token: exchanged.append(token))
    client = _client()

    callback = client.get("/api/v1/kite/callback", params={"status": "cancelled"})

    assert callback.status_code == 401
    assert exchanged == []



def test_kite_login_retries_open_trade_subscriptions(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        routes,
        "get_settings",
        lambda: SimpleNamespace(kite_api_key="test-api-key", kite_api_secret="test-api-secret"),
    )
    session = SimpleNamespace(user_id="SUNIL", access_token="access-token")
    monkeypatch.setattr(routes.KiteProvider, "exchange_request_token", lambda **kwargs: session)
    monkeypatch.setattr(routes, "save_session", lambda user_id, access_token: None)
    monkeypatch.setattr(routes.live_market_data, "invalidate_session", lambda: None)
    monkeypatch.setattr(routes, "configure_active_kite_session", lambda token: None)
    monkeypatch.setattr(routes.live_market_data, "start", lambda: None)

    from app.services import trade_terminal

    restored = []
    monkeypatch.setattr(
        trade_terminal,
        "subscribe_open_trades",
        lambda: restored.append(True) or {"subscribed": 3, "unresolved": 0},
    )

    assert routes._exchange_and_save("request-token") == "SUNIL"
    assert restored == [True]
