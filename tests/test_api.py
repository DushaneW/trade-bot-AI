"""The HTTP API through FastAPI's test client, with a throwaway data folder."""
import pytest
from fastapi.testclient import TestClient

from quorum.api import create_app

FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def client(tmp_path, monkeypatch, password=""):
    monkeypatch.setenv("QUORUM_PASSWORD", password)
    return TestClient(create_app(tmp_path, tmp_path / "strategies"))


@pytest.fixture
def open_api(tmp_path, monkeypatch):
    with client(tmp_path, monkeypatch) as c:
        yield c


def test_state_and_catalog_describe_a_fresh_install(open_api):
    state = open_api.get("/api/state").json()
    assert state["running"] is False and state["bots"] == [] and state["auth"] is False
    assert state["setup"]["step"] == "market"
    assert state["version"].count(".") == 2
    catalog = open_api.get("/api/catalog").json()
    assert set(catalog["profiles"]) == {"careful", "balanced", "bold"}
    assert {s["key"] for s in catalog["strategies"]} >= {"trend_rider", "funding"}


def test_export_is_an_empty_csv_with_headers(open_api):
    r = open_api.get("/api/export/trades.csv")
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    assert r.text.strip() == "time_utc,trader,account,market,side,quantity,price,value,fee,result,reason"


def test_settings_include_the_backup_stop_switch(open_api):
    assert open_api.get("/api/settings").json()["exchange_stops"] is True
    assert open_api.post("/api/settings", json={"exchange_stops": False}).json()["exchange_stops"] is False


def test_unknown_bots_are_404(open_api):
    assert open_api.get("/api/bots/nope").status_code == 404


def test_password_protects_pages_api_and_websocket(tmp_path, monkeypatch):
    with client(tmp_path, monkeypatch, password="s3cret") as c:
        assert c.get("/api/state").status_code == 401
        assert c.get("/", follow_redirects=False).headers["location"] == "/login"
        assert c.post("/login", content="password=nope", headers=FORM).status_code == 401
        r = c.post("/login", content="password=s3cret", headers=FORM, follow_redirects=False)
        assert r.status_code == 303 and "quorum_session" in r.cookies
        assert c.get("/api/state").json()["auth"] is True
        c.get("/logout")
        c.cookies.clear()
        assert c.get("/api/state").status_code == 401


def test_data_folder_can_be_chosen(tmp_path, monkeypatch):
    with client(tmp_path / "elsewhere", monkeypatch) as c:
        assert c.get("/api/state").status_code == 200
    assert (tmp_path / "elsewhere" / "quorum.db").exists()
    assert (tmp_path / "elsewhere" / "secret.key").exists()


def test_health_answers_without_a_password_and_tells_nothing_else(tmp_path, monkeypatch):
    from quorum import __version__

    with client(tmp_path, monkeypatch, password="s3cret") as c:
        assert c.get("/api/health").json() == {"ok": True, "version": __version__}


def test_sending_the_summary_needs_a_channel_first(open_api):
    r = open_api.post("/api/notify/summary")
    assert r.status_code == 400 and "Telegram" in r.json()["detail"]


@pytest.fixture
def with_account(open_api):
    acc = open_api.post("/api/accounts", json={"name": "Fake", "market": "crypto", "venue": "fake",
                                               "symbols": ["BTC/USDT", "ETH/USDT"]}).json()
    return open_api, acc


def test_bots_can_be_created_edited_and_deleted(with_account):
    c, acc = with_account
    bot = c.post("/api/bots", json={"strategy": "momentum", "account_id": acc["id"], "symbols": ["BTC/USDT"]}).json()
    assert bot["name"] == "Tempo" and bot["role"] == "analyst"
    renamed = c.patch(f"/api/bots/{bot['id']}", json={"name": "Pace"}).json()
    assert renamed["name"] == "Pace"
    assert c.get(f"/api/bots/{bot['id']}").json()["name"] == "Pace"
    assert c.delete(f"/api/bots/{bot['id']}").json() == {"ok": True}
    assert c.get(f"/api/bots/{bot['id']}").status_code == 404


def test_bad_bot_requests_explain_themselves(with_account):
    c, acc = with_account
    assert "Unknown strategy" in c.post("/api/bots", json={"strategy": "x"}).json()["detail"]
    r = c.post("/api/bots", json={"strategy": "momentum", "account_id": acc["id"], "symbols": ["DOGE/USDT"]})
    assert r.status_code == 400 and "symbol" in r.json()["detail"]


def test_accounts_in_use_cannot_be_removed(with_account):
    c, acc = with_account
    c.post("/api/bots", json={"strategy": "momentum", "account_id": acc["id"], "symbols": ["BTC/USDT"]})
    r = c.delete(f"/api/accounts/{acc['id']}")
    assert r.status_code == 400 and "bots using this account" in r.json()["detail"]


def test_backtest_requests_are_validated_before_running(with_account):
    c, acc = with_account
    base = {"strategy": "breakout", "account_id": acc["id"], "symbols": ["BTC/USDT"], "bars": 1000}
    cases = [({**base, "strategy": "momentum"}, "trader strategy"),
             ({**base, "account_id": "nope"}, "Pick an account"),
             ({**base, "symbols": []}, "at least one market"),
             ({**base, "bars": 10}, "between"),
             ({**base, "budget": -5}, "above zero"),
             ({**base, "bars": 500, "walk_forward": True}, "Walk-forward needs")]
    for body, message in cases:
        r = c.post("/api/backtests", json=body)
        assert r.status_code == 400 and message in r.json()["detail"], body


def test_a_backtest_runs_in_the_background_and_reports_back(with_account):
    import time

    c, acc = with_account
    run = c.post("/api/backtests", json={"strategy": "breakout", "account_id": acc["id"],
                                         "symbols": ["BTC/USDT"], "bars": 300}).json()
    assert run["status"] == "queued"
    for _ in range(60):
        done = c.get(f"/api/backtests/{run['id']}").json()
        if done["status"] in ("done", "failed"):
            break
        time.sleep(0.25)
    assert done["status"] == "done", done.get("error")
    assert set(done["summary"]) == {"return", "buy_hold_return", "max_drawdown", "trades", "win_rate", "sharpe"}
    assert c.get("/api/backtests").json()[0]["id"] == run["id"]


def test_malformed_sign_ins_are_refused_not_crashes(tmp_path, monkeypatch):
    with client(tmp_path, monkeypatch, password="s3cret") as c:
        assert c.get("/api/state", headers={"cookie": b"quorum_session=\xe9"}).status_code == 401
        assert c.post("/login", content=b"password=\xff", headers=FORM).status_code == 401


def test_terminal_tells_an_unknown_market_from_a_silent_exchange(with_account, monkeypatch):
    from fake_exchange import FakeExchange

    async def garbled(*_):
        raise ValueError("Expecting value: line 1 column 1")

    c, acc = with_account
    assert c.get("/api/terminal", params={"key": "nope:BTC/USDT"}).status_code == 404
    assert c.get("/api/terminal", params={"key": "nonsense"}).status_code == 404
    monkeypatch.setattr(FakeExchange, "chart", garbled)
    r = c.get("/api/terminal", params={"key": f"{acc['id']}:BTC/USDT"})
    assert r.status_code == 502 and "did not answer" in r.json()["detail"]
