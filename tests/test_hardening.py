"""남용 방지·입력 상한 보강: 입력 조각·세션·검진 기록 상한, 케어 불러오기 검사, 유료 호출 집계, 비밀 링크 노출 줄이기"""

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import legaldoctor.care as care
import legaldoctor.web.app as A
import legaldoctor.web.care_api as C
from legaldoctor.checkup import MODULES
from legaldoctor.intake.materials import MAX_CHUNKS_PER_FILE, MAX_TEXT_PER_MATERIAL, Material, from_file
from legaldoctor.intake.profile import MAX_TEXT_PARTS, TEXT_BUDGET, material_parts

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "legaldoctor/web/static/index.html").read_text(encoding="utf-8")


@pytest.fixture
def clean():
    for q in (A._hits, A._daily, A._daily_ips, A._recent_heavy, A._rejects):
        q.clear()
    return TestClient(A.app)


# 입력 상한 ---------------------------------------------------------------
def _texts(n, size=MAX_TEXT_PER_MATERIAL):
    return [Material(kind="document", name=f"f {k}부분", text="가" * size) for k in range(1, n + 1)]


def test_model_text_is_unchanged_for_normal_input():
    """보통 크기 자료(조각 60개 이하)는 모델에 보내는 글이 예전 계산과 한 글자도 같음"""
    for n in (1, 7, 30, 31, 60):
        mats = _texts(n)
        per = max(800, TEXT_BUDGET // n)
        assert material_parts(mats) == [{"type": "text", "text": f"[출처: {m.name}]\n{m.text[:per]}"} for m in mats]


def test_model_text_is_capped_for_many_chunks():
    """조각이 수천 개여도 모델 한 번에 보내는 글은 조각 60개(약 4.8만 자)까지"""
    parts = material_parts(_texts(1307))
    assert len(parts) == MAX_TEXT_PARTS
    assert sum(len(p["text"]) for p in parts) < 60_000


def test_one_text_file_makes_limited_chunks():
    out = from_file(("가" * 2_000_000).encode(), "big.txt")  # 6MB, 예전에는 조각 334개
    assert len(out) == MAX_CHUNKS_PER_FILE
    small = from_file(("나" * 13_000).encode(), "small.txt")
    assert [len(m.text) for m in small] == [6000, 6000, 1000]  # 보통 파일은 예전과 같음


def test_session_count_is_capped(monkeypatch, clean):
    monkeypatch.setattr(A, "MAX_SESSIONS", 3)
    monkeypatch.setattr(A, "model", lambda: None)
    A.SESSIONS.clear()
    ids = [clean.post("/api/sessions").json()["id"] for _ in range(5)]
    assert list(A.SESSIONS) == ids[-3:]  # 오래된 것부터 지움
    A.SESSIONS.clear()


def test_stored_material_total_is_capped(monkeypatch):
    monkeypatch.setattr(A, "MAX_STORED_CHARS", 15_000)
    saved = dict(A.SESSIONS)
    A.SESSIONS.clear()
    for k in "abc":
        A.SESSIONS[k] = A.Session(interview=None, materials=_texts(1))  # 6,000자씩
    A.SESSIONS["empty"] = A.Session(interview=None)
    A._trim_store(keep=A.SESSIONS["a"])
    assert list(A.SESSIONS) == ["a", "c", "empty"]  # 지금 쓰는 세션과 빈 세션은 남기고 오래된 것부터
    A.SESSIONS.clear()
    A.SESSIONS.update(saved)


def test_session_materials_are_capped(monkeypatch):
    monkeypatch.setattr(A, "MAX_SESSION_MATERIALS", 5)
    monkeypatch.setattr(A, "MAX_SESSION_IMAGES", 1)
    s = A.Session(interview=None)
    s.materials = _texts(3)
    img = [Material(kind="image", name=f"그림 {k}", image_b64="x", mime="image/jpeg") for k in range(2)]
    kept, note = A._fit_session(s, img + _texts(3))
    assert [m.name for m in kept] == ["그림 0", "f 1부분"] and "읽지 않았어요" in note
    assert A._fit_session(A.Session(interview=None), _texts(2)) == (_texts(2), "")


def test_checkup_jobs_are_capped(monkeypatch):
    monkeypatch.setattr(A, "MAX_CHECKUP_JOBS", 2)
    saved = dict(A.CHECKUP_JOBS)
    A.CHECKUP_JOBS.clear()
    now = time.time()
    for k in "abc":
        A._sweep()
        A.CHECKUP_JOBS[k] = {"started": now}
    assert list(A.CHECKUP_JOBS) == ["b", "c"]
    A.CHECKUP_JOBS.clear()
    A.CHECKUP_JOBS.update(saved)


def test_checkup_body_is_capped(monkeypatch, clean):
    started = []
    monkeypatch.setattr(A.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: started.append(args)})())
    r = clean.post("/api/checkup", data={"module": "invest", "text": "가" * (A.MAX_TEXT_CHARS + 500)})
    assert r.status_code == 200
    cid, _, body = started[0]
    assert len(body) == A.MAX_TEXT_CHARS
    A.CHECKUP_JOBS.pop(cid, None)


# 케어 불러오기 검사 ---------------------------------------------------------
def _plan(**over):
    item = {"id": "C1", "category": "personal_liability", "label": "창업자 개인 책임", "quote": "연대하여", "summary": "", "risk0": "높음", "risk": "높음",
            "verdict0": "보호 규정 못 찾음", "verdict": "보호 규정 못 찾음", "action": "삭제 협의",
            "laws": [{"law": "상법", "locator": "제1조", "point": "", "quote": "", "url": "javascript:void(localStorage.pwn=1)"},
                     {"law": "상법", "locator": "제2조", "point": "", "quote": "", "url": "https://www.law.go.kr/법령/상법"}]}
    d = {"module": "invest", "title": "<img src=x onerror=alert(1)>", "created": 1700000000, "items": [item],
         "tasks": [{"id": "C1-T1", "item": "C1", "title": "요청함", "done": "", "materials": [], "owner": "창업자", "due": "2026-12-01", "status": "todo", "note": ""}],
         "chat": [{"task": "C1-T1", "q": "질문", "answer": "답", "refs": [{"title": "나쁜 링크", "url": "javascript:alert(1)"}, {"title": "좋은 링크", "url": "https://example.com/a"}]}]}
    d.update(over)
    return json.dumps(d).encode()


def _import(c, raw):
    return c.post("/api/care/import", files={"file": ("x.json", raw, "application/json")})


def test_import_keeps_only_safe_links(monkeypatch, tmp_path, clean):
    monkeypatch.setattr(care, "CARE_DIR", tmp_path)
    p = _import(clean, _plan()).json()
    assert [l["url"] for l in p["items"][0]["laws"]] == ["", "https://www.law.go.kr/법령/상법"]
    assert [r["url"] for r in p["chat"][0]["refs"]] == ["https://example.com/a"]
    assert p["created"] == 1700000000 and len(list(tmp_path.glob("*.json"))) == 1


@pytest.mark.parametrize("over", [
    {"items": [{"x": 1}]},  # 예전에는 500이 나면서 파일만 남았음
    {"items": [{"id": "C1", "risk": "아주 높음"}]},
    {"items": "nope"},
    {"items": []},
    {"module": "nope"},
    {"tasks": [1, 2]},
])
def test_bad_import_is_rejected_without_saving(monkeypatch, tmp_path, clean, over):
    monkeypatch.setattr(care, "CARE_DIR", tmp_path)
    r = _import(clean, _plan(**over))
    assert r.status_code == 400 and not list(tmp_path.glob("*"))


def test_import_created_and_size(monkeypatch, tmp_path, clean):
    monkeypatch.setattr(care, "CARE_DIR", tmp_path)
    p = _import(clean, _plan(created="abc")).json()
    assert isinstance(p["created"], float)  # 숫자가 아니면 지금 시각
    assert clean.get(f"/api/care/{p['token']}/report").status_code == 200
    r = _import(clean, _plan(pad="x" * C.IMPORT_MAX_BYTES))
    assert r.status_code == 400 and "1MB" in r.json()["detail"]


def test_screen_links_are_http_only():
    assert "function safeUrl(u)" in INDEX
    assert 'href="${esc(l.url)}"' not in INDEX and 'href="${esc(r.url)}"' not in INDEX and 'href="${esc(x.url)}"' not in INDEX
    assert "'\"':'&quot;',\"'\":'&#39;'" in INDEX  # 작은따옴표도 escape


# 유료 호출 집계 --------------------------------------------------------------
def test_paid_light_routes_count_toward_daily_cap(monkeypatch, clean):
    """Liner를 부르는 'light' 경로도 서버 전체 하루 상한에 셈. 상한이 꺼져 있으면(기본) 막지 않음"""
    h = {"x-real-ip": "198.51.100.9"}
    assert [clean.post("/api/checkup", data={"module": "없음"}, headers=h).status_code for _ in range(3)] == [400, 400, 400]
    assert len(A._daily) == 3
    monkeypatch.setattr(A, "DAILY_HEAVY", 4)
    assert clean.post("/api/checkup", data={"module": "없음"}, headers=h).status_code == 400
    assert clean.post("/api/care/abcdefghijklmnopqrstuvwx/ask", json={"task_id": "x", "question": "q"}, headers=h).status_code == 429


def test_unpaid_light_route_is_not_counted(clean):
    sid = clean.post("/api/sessions").json()["id"]
    assert clean.post(f"/api/sessions/{sid}/materials", data={"text": " "}).status_code == 200  # 읽을 것이 없어 모델을 부르지 않음
    assert not A._daily
    A.SESSIONS.pop(sid, None)


# 비밀 링크 노출 줄이기 ---------------------------------------------------------
def test_service_has_no_access_log():
    unit = (ROOT / "deploy/legaldoctor.service").read_text(encoding="utf-8")
    assert "--no-access-log" in unit


def test_checkup_page_carefrom_in_hash_and_print_note(monkeypatch):
    from tests.test_care import _job

    A.CHECKUP_JOBS["cj2"] = _job()
    html = TestClient(A.app).get("/api/checkup/cj2").text
    assert "../../#carefrom=cj2" in html and "?carefrom" not in html and "머리글과 바닥글" in html
    A.CHECKUP_JOBS.pop("cj2", None)
    assert "location.hash.slice(1)).get('carefrom')" in INDEX


def test_care_report_has_print_note(monkeypatch, tmp_path, clean):
    monkeypatch.setattr(care, "CARE_DIR", tmp_path)
    tok = _import(clean, _plan()).json()["token"]
    assert "머리글과 바닥글" in clean.get(f"/api/care/{tok}/report").text


def test_expired_care_files_are_swept_daily(monkeypatch, tmp_path):
    monkeypatch.setattr(care, "CARE_DIR", tmp_path)
    monkeypatch.setattr(care, "_last_sweep", 0.0)
    (tmp_path / ("a" * 24 + ".json")).write_text(json.dumps({"expires": time.time() - 1}))
    (tmp_path / ("b" * 24 + ".json")).write_text(json.dumps({"expires": time.time() + 999}))
    assert care.maybe_sweep() == 1 and care.maybe_sweep() == 0  # 하루에 한 번만
    assert [p.name[0] for p in tmp_path.glob("*.json")] == ["b"]


# 운영 정보 노출 ---------------------------------------------------------------
def test_api_docs_are_off(clean):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert clean.get(path).status_code == 404


def test_errors_do_not_leak_internal_text(monkeypatch):
    class Boom:
        def chat_json(self, *a, **k):
            raise RuntimeError("HTTP 500: upstream secret body")

    monkeypatch.setattr(A, "model", lambda: Boom())
    A.CHECKUP_JOBS["e1"] = {"status": "running", "phase": "extract", "started": time.time(), "module": MODULES["invest"], "body": "x", "items": []}
    A._extract_job("e1", "invest", "투자계약서 본문")
    err = A.CHECKUP_JOBS.pop("e1")["error"]
    assert "secret" not in err and "HTTP" not in err and "다시 시도" in err


def test_lockfile_is_tracked_and_secret_patterns_ignored():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    assert "uv.lock" not in gi and (ROOT / "uv.lock").exists()
    assert {"*.pem", "*.key", "*.p8", "*.db", "*.sqlite"} <= set(gi)


def test_hidden_text_notice_on_checkup():
    assert "눈에 보이지 않는 글자" in INDEX
