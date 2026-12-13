from fastapi.testclient import TestClient

import legaldoctor.web.app as web
from legaldoctor.web import feedback

ENV = {"LD_FEEDBACK_TO": "ops@example.com", "LD_SMTP_HOST": "smtp.example.com", "LD_SMTP_USER": "bot@example.com", "LD_SMTP_PASS": "pw"}


def _setup(monkeypatch, sent):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(feedback, "send", lambda m: sent.append(m))
    feedback._hits.clear()
    feedback._daily.clear()
    return TestClient(web.app)


def test_hidden_when_not_configured(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    c = TestClient(web.app)
    assert c.get("/api/info").json()["feedback"] is False
    r = c.post("/api/feedback", json={"kind": "bug", "message": "화면이 멈춰요 계속 멈춰요"})
    assert r.status_code == 503


def test_send_and_validate(monkeypatch):
    sent = []
    c = _setup(monkeypatch, sent)
    assert c.get("/api/info").json()["feedback"] is True
    h = {"x-real-ip": "203.0.113.7"}
    assert c.post("/api/feedback", json={"kind": "nope", "message": "x" * 20}, headers=h).status_code == 400
    assert c.post("/api/feedback", json={"kind": "bug", "message": "짧음"}, headers=h).status_code == 400
    assert c.post("/api/feedback", json={"kind": "bug", "message": "x" * 2001}, headers=h).status_code == 400
    r = c.post("/api/feedback", json={"kind": "content", "message": "사인 3 결과의 조문 번호가\r\n틀렸어요", "view": "규제팡 · 3. 사인\n이름", "suggested": "bug"}, headers=h)
    assert r.status_code == 200 and r.json() == {"ok": True}
    m = sent[-1]
    assert m["To"] == "ops@example.com" and m["Subject"].startswith("[리걸닥터 피드백] 검진·분석 내용 오류")
    body = m.get_content()
    assert "틀렸어요" in body and "203.0.x.x" in body and "203.0.113.7" not in body and "규제팡 · 3. 사인 이름" in body and "자동 추천 유형: 오류 신고 (이용자가 바꿈)" in body


def test_rate_limit_and_honeypot(monkeypatch):
    sent = []
    c = _setup(monkeypatch, sent)
    monkeypatch.setenv("LD_FEEDBACK_PER_HOUR", "2")
    h = {"x-real-ip": "198.51.100.5"}
    ok = {"kind": "idea", "message": "이런 기능이 있으면 좋겠어요"}
    assert c.post("/api/feedback", json={**ok, "website": "spam"}, headers=h).status_code == 200
    assert sent == []  # 숨은 칸이 채워지면 보내지 않음
    assert c.post("/api/feedback", json=ok, headers=h).status_code == 200
    assert c.post("/api/feedback", json=ok, headers=h).status_code == 429
    assert c.post("/api/feedback", json=ok, headers={"x-real-ip": "198.51.100.6"}).status_code == 200


def test_send_failure_refunds(monkeypatch):
    sent = []
    c = _setup(monkeypatch, sent)
    monkeypatch.setenv("LD_FEEDBACK_PER_HOUR", "1")

    def boom(m):
        raise OSError("down")

    monkeypatch.setattr(feedback, "send", boom)
    h = {"x-real-ip": "192.0.2.1"}
    ok = {"kind": "bug", "message": "결과가 나오지 않아요 계속"}
    assert c.post("/api/feedback", json=ok, headers=h).status_code == 502
    monkeypatch.setattr(feedback, "send", lambda m: sent.append(m))
    assert c.post("/api/feedback", json=ok, headers=h).status_code == 200  # 실패한 건은 한도에서 빠짐
