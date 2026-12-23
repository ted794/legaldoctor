"""기능별 이용 기록(서비스 개선용 익명 집계).

요청 한 건마다 한 줄(JSON)을 남긴다. 이용자 입력 내용과 IP는 넣지 않는다.
IP 대신 그날만 쓰는 가명(날짜와 IP를 비밀 소금으로 해시한 앞 12자)을 적어서 하루 이용자 수와
한 사람이 몇 번 불렀는지만 셀 수 있게 한다. 날짜가 바뀌면 가명도 바뀌어 날을 넘겨 같은 사람을 이어 볼 수 없다.
위치: data/law_cache/_metrics/usage.jsonl (git에는 올리지 않음). 소금은 같은 폴더의 .usage_salt(처음 쓸 때 만듦)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from legaldoctor.config import LAW_CACHE_DIR

PATH = Path(os.getenv("LD_USAGE_PATH", str(LAW_CACHE_DIR / "_metrics" / "usage.jsonl")))
KST = timezone(timedelta(hours=9))
FEATURES = {
    "visit": "화면 열기",
    "materials": "자료 읽기",
    "interview": "스무고개",
    "analyze": "규제 분석",
    "checkup_new": "검진 준비",
    "checkup_run": "계약 검진",
    "care": "케어 계획",
    "care_recheck": "재검진",
    "care_ask": "케어 상담",
    "news": "뉴스",
    "care_import": "케어 가져오기",
    "feedback": "피드백",
}
_lock = threading.Lock()
_salt: bytes | None = None


def _get_salt() -> bytes:
    global _salt
    if _salt is None:
        p = PATH.parent / ".usage_salt"
        try:
            _salt = bytes.fromhex(p.read_text().strip())
        except (OSError, ValueError):
            _salt = secrets.token_bytes(32)
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(_salt.hex())
                p.chmod(0o600)
            except OSError:
                pass  # 못 쓰면 이 프로세스 동안만 같은 소금을 씀
    return _salt


def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d")


def pseudonym(ip: str, ts: float) -> str:
    return hmac.new(_get_salt(), f"{day_of(ts)}|{ip}".encode(), hashlib.sha256).hexdigest()[:12]


def record(feature: str, ip: str, ok: bool = True, ts: float | None = None) -> None:
    """기능 한 번 이용(ok=False면 한도에 걸려 거절됨). 기록 실패는 서비스에 영향을 주지 않는다"""
    ts = time.time() if ts is None else ts
    try:
        row = {"t": int(ts), "f": feature, "u": pseudonym(ip, ts), "ok": ok}
        with _lock:
            PATH.parent.mkdir(parents=True, exist_ok=True)
            with PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _rows(path: Path, since: float) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("t", 0) >= since:
                out.append(r)
    return out


def daily(days: int, now: float | None = None, path: Path | None = None) -> list[dict[str, Any]]:
    """최근 days일(오늘 포함, 한국 시간)의 날짜별 이용 요약. 숫자만 돌려준다(가명은 내보내지 않음)"""
    now = time.time() if now is None else now
    start = datetime.fromtimestamp(now, KST).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    rows = _rows(path or PATH, start.timestamp())
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_day[day_of(r["t"])].append(r)
    out = []
    for i in range(days):
        d = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        rs = by_day.get(d, [])
        feats: dict[str, dict[str, int]] = defaultdict(lambda: {"ok": 0, "rejected": 0})
        for r in rs:
            feats[r["f"]]["ok" if r.get("ok", True) else "rejected"] += 1
        paid = Counter(r["u"] for r in rs if r["f"] != "visit")
        out.append({
            "date": d,
            "visitors": len({r["u"] for r in rs if r["f"] == "visit"}),
            "users": len(paid),
            "by_feature": dict(feats),
            "top_user_calls": [n for _, n in paid.most_common(5)],
        })
    return out
