"""운영자 집계 API. 같은 서버의 운영 화면이 서버 안(127.0.0.1)에서 부른다.

- 켜기: .env에 LD_ADMIN_TOKEN을 넣는다. 비어 있으면 이 API는 없는 것처럼 404를 돌려준다
- 요청 헤더 X-LD-Admin-Token이 토큰과 같아야 한다. 틀려도 404(있는지조차 알리지 않음)
- 앞단 nginx를 거친 요청(X-Real-IP가 붙음)은 토큰이 맞아도 404. 공개 주소로는 열지 않는다
- 돌려주는 것은 숫자뿐이다. 이용자 입력, IP, 가명은 내보내지 않는다
"""

from __future__ import annotations

import hmac
import os
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from legaldoctor import metrics, usage

router = APIRouter()
STARTED = time.time()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, usage.KST).isoformat(timespec="seconds")


def _authorized(request: Request) -> bool:
    token = os.getenv("LD_ADMIN_TOKEN", "")
    if len(token) < 16 or request.headers.get("x-real-ip"):
        return False
    return hmac.compare_digest(request.headers.get("x-ld-admin-token", "").encode(), token.encode())


def _live() -> dict[str, Any]:
    from legaldoctor import alert
    from legaldoctor.web import app as web

    now = time.time()
    with web._rl_lock:
        paid_24h = sum(1 for t in web._daily if now - t <= 86400)
        ips_24h = len({ip for t, ip in web._daily_ips if now - t <= 86400})
        paid_10min = sum(1 for t in web._recent_heavy if now - t <= web.WATCH_WINDOW)
        rejects_10min = sum(1 for t in web._rejects if now - t <= web.WATCH_WINDOW)
    return {
        "limits": {
            "heavy_per_hour": web.LIMITS["heavy"],
            "light_per_hour": web.LIMITS["light"],
            "care_per_hour": web.LIMITS["care"],
            "paid_per_day": web.DAILY_HEAVY,
        },
        "paid_24h": paid_24h,
        "ips_24h": ips_24h,
        "paid_10min": paid_10min,
        "rejects_10min": rejects_10min,
        "telegram": alert.configured(),
    }


def _alerts() -> list[dict[str, Any]]:
    from legaldoctor import alert

    # 알림 key에는 IP가 통째로 들어가는 것(ip:…)이 있어 앞부분 종류만 내보낸다. 본문의 IP는 이미 앞부분만 남아 있음
    return [{"at": _iso(t), "key": k.split(":")[0], "text": m} for t, k, m in reversed(list(alert.SENT))]


@router.get("/api/admin/stats", include_in_schema=False)
def admin_stats(request: Request, days: int = 14) -> JSONResponse:
    if not _authorized(request):
        raise HTTPException(404, "Not Found")
    from legaldoctor import wisdom
    from legaldoctor.web import app as web

    days = max(1, min(days, 90))
    try:
        wis = wisdom.stats()
    except Exception:  # noqa: BLE001
        wis = {"enabled": False}
    body = {
        "generated_at": _iso(time.time()),
        "days": days,
        "tz": "Asia/Seoul",
        "process": {"started_at": _iso(STARTED), "sessions_live": len(web.SESSIONS)},
        "usage": {"features": usage.FEATURES, "daily": usage.daily(days)},
        "runs": {"daily": metrics.daily(days)},
        "live": _live(),
        "alerts": _alerts(),
        "wisdom": wis,
    }
    return JSONResponse(body, headers={"Cache-Control": "private, no-store"})
