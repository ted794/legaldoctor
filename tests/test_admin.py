import json
import time

from fastapi.testclient import TestClient

import legaldoctor.web.app as web
from legaldoctor import alert, metrics, usage

TOKEN = "t" * 32


def _get(c, headers=None, **params):
    return c.get("/api/admin/stats", params=params, headers=headers or {})


def test_hidden_without_token(monkeypatch):
    c = TestClient(web.app)
    monkeypatch.delenv("LD_ADMIN_TOKEN", raising=False)
    assert _get(c, {"x-ld-admin-token": ""}).status_code == 404  # 꺼져 있으면 없는 것처럼
    monkeypatch.setenv("LD_ADMIN_TOKEN", "short")
    assert _get(c, {"x-ld-admin-token": "short"}).status_code == 404  # 너무 짧은 토큰은 켜지지 않음
    monkeypatch.setenv("LD_ADMIN_TOKEN", TOKEN)
    assert _get(c).status_code == 404
    assert _get(c, {"x-ld-admin-token": "x" * 32}).status_code == 404
    # nginx를 거친 요청은 토큰이 맞아도 막는다
    assert _get(c, {"x-ld-admin-token": TOKEN, "x-real-ip": "203.0.113.9"}).status_code == 404
    r = _get(c, {"x-ld-admin-token": TOKEN})
    assert r.status_code == 200 and "no-store" in r.headers["cache-control"]


def test_usage_recorded_and_aggregated(monkeypatch, tmp_path):
    monkeypatch.setenv("LD_ADMIN_TOKEN", TOKEN)
    monkeypatch.setitem(web.LIMITS, "heavy", 1)
    monkeypatch.setattr(metrics, "PATH", tmp_path / "timings.jsonl")
    for d in (web._hits, web._daily, web._daily_ips, web._recent_heavy, web._rejects):
        d.clear()
    c = TestClient(web.app)
    a = {"x-real-ip": "198.51.100.10"}
    b = {"x-real-ip": "198.51.100.11"}
    c.post("/api/sessions", headers=a)
    c.post("/api/sessions", headers=b)
    c.post("/api/checkup/없음/run", json={"ids": []}, headers=a)  # 통과(없는 검진이라 404)
    c.post("/api/checkup/없음/run", json={"ids": []}, headers=a)  # 한도 초과 429
    metrics.record("analyze", {"plan": 10.0, "map": 20.0}, {"model_calls": 0}, halted=None)

    rows = [json.loads(l) for l in usage.PATH.read_text().splitlines()]
    assert all(set(r) == {"t", "f", "u", "ok"} for r in rows)  # IP는 남기지 않음
    assert "198.51.100" not in usage.PATH.read_text()

    body = _get(c, {"x-ld-admin-token": TOKEN}, days=3).json()
    today = body["usage"]["daily"][-1]
    assert len(body["usage"]["daily"]) == 3
    assert today["visitors"] == 2 and today["users"] == 1
    assert today["by_feature"]["checkup_run"] == {"ok": 1, "rejected": 1}
    assert today["top_user_calls"] == [2]
    run = [r for r in body["runs"]["daily"] if r["kind"] == "analyze"][0]
    assert run["n"] == 1 and run["avg_sec"] == 30.0
    assert body["live"]["rejects_10min"] == 1 and body["live"]["limits"]["heavy_per_hour"] == 1
    assert "198.51.100" not in json.dumps(body, ensure_ascii=False)


def test_alert_keys_hide_full_ip(monkeypatch):
    monkeypatch.setenv("LD_ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(alert, "SENT", alert.SENT.__class__(maxlen=50))
    alert.SENT.append((time.time(), "ip:203.0.113.77", "[리걸닥터 알림] 한 IP(203.0.x.x)가 …"))
    body = _get(TestClient(web.app), {"x-ld-admin-token": TOKEN}).json()
    assert body["alerts"][0]["key"] == "ip"
    assert "203.0.113.77" not in json.dumps(body, ensure_ascii=False)


def test_pseudonym_rotates_daily():
    t = time.time()
    assert usage.pseudonym("1.2.3.4", t) == usage.pseudonym("1.2.3.4", t + 1)
    assert usage.pseudonym("1.2.3.4", t) != usage.pseudonym("1.2.3.4", t + 86400)
    assert usage.pseudonym("1.2.3.4", t) != usage.pseudonym("1.2.3.5", t)
