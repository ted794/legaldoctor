"""이용자 피드백 접수. 홈 화면의 피드백 버튼에서 유형과 내용을 받아 운영자 전자우편으로 보낸다.

- 켜기: .env에 LD_FEEDBACK_TO(받는 주소)와 LD_SMTP_HOST·LD_SMTP_USER·LD_SMTP_PASS를 넣는다. 하나라도 없으면 버튼을 숨기고 API는 503
- 보내는 주소는 LD_SMTP_FROM(없으면 LD_SMTP_USER). 포트는 LD_SMTP_PORT(기본 587, STARTTLS. 465면 SSL)
- 내용은 서버에 저장하지 않는다. 메일에는 유형, 내용, 보던 화면, 접수 시각, IP 앞부분만 넣는다
- 남용 방지: IP별 시간당 LD_FEEDBACK_PER_HOUR건(기본 5), 서버 전체 하루 LD_FEEDBACK_PER_DAY건(기본 100). 숨은 입력칸(website)이 채워진 요청은 보낸 것처럼 답하고 버림
"""

from __future__ import annotations

import os
import re
import smtplib
import ssl
import threading
import time
from collections import deque
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

router = APIRouter()

KINDS = {
    "bug": "오류 신고",
    "content": "검진·분석 내용 오류",
    "idea": "기능 제안",
    "ux": "이용 불편",
    "etc": "기타",
}
MIN_CHARS = 10
MAX_CHARS = 2000
_hits: dict[str, deque] = {}
_daily: deque = deque()
_lock = threading.Lock()


class FeedbackIn(BaseModel):
    kind: str
    message: str
    view: str = ""  # 누를 때 보던 화면(사인 번호·이름 등, 화면이 자동으로 채움)
    suggested: str = ""  # 화면이 자동으로 추천한 유형(이용자가 바꿨는지 보려고)
    website: str = ""  # 사람에게는 보이지 않는 칸. 자동 입력 프로그램만 채움


def configured() -> bool:
    return all(os.getenv(k, "").strip() for k in ("LD_FEEDBACK_TO", "LD_SMTP_HOST", "LD_SMTP_USER", "LD_SMTP_PASS"))


def _limits() -> tuple[int, int]:
    def num(name: str, default: int) -> int:
        try:
            return int(os.getenv(name, str(default)))
        except ValueError:
            return default

    return num("LD_FEEDBACK_PER_HOUR", 5), num("LD_FEEDBACK_PER_DAY", 100)


def _take(ip: str) -> None:
    """한도 안이면 한 건 세고, 넘으면 429"""
    per_hour, per_day = _limits()
    now = time.time()
    with _lock:
        q = _hits.setdefault(ip, deque())
        while q and now - q[0] > 3600:
            q.popleft()
        while _daily and now - _daily[0] > 86400:
            _daily.popleft()
        if per_hour and len(q) >= per_hour:
            raise HTTPException(429, f"피드백은 한 시간에 {per_hour}번까지 보낼 수 있어요. 잠시 뒤 다시 보내 주세요")
        if per_day and len(_daily) >= per_day:
            raise HTTPException(429, "오늘 받을 수 있는 피드백 수를 넘었어요. 내일 다시 보내 주세요")
        q.append(now)
        _daily.append(now)
        if len(_hits) > 5000:  # 오래된 IP 기록이 끝없이 쌓이지 않게
            for k in [k for k, v in _hits.items() if not v or now - v[-1] > 3600]:
                _hits.pop(k, None)


def _refund(ip: str) -> None:
    with _lock:
        q = _hits.get(ip)
        if q:
            q.pop()
        if _daily:
            _daily.pop()


def _clean(text: str) -> str:
    """제어 문자를 빼고 줄바꿈은 남긴다"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text).strip()


def build_message(kind: str, message: str, view: str, ip_masked: str, when: datetime, suggested: str = "") -> EmailMessage:
    m = EmailMessage()
    sender = os.getenv("LD_SMTP_FROM", "").strip() or os.environ["LD_SMTP_USER"]
    m["From"] = sender
    m["To"] = os.environ["LD_FEEDBACK_TO"]
    first = message.split("\n", 1)[0][:40]
    m["Subject"] = f"[리걸닥터 피드백] {KINDS[kind]} · {first}"
    m["Date"] = formatdate(localtime=False)
    m["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1] if "@" in sender else None)
    auto = f"자동 추천 유형: {KINDS[suggested]}{' (이용자가 바꿈)' if suggested != kind else ''}\n" if suggested in KINDS else ""
    m.set_content(
        f"유형: {KINDS[kind]}\n"
        f"접수: {when.strftime('%Y-%m-%d %H:%M')} (KST)\n"
        f"보던 화면: {view or '-'}\n"
        f"{auto}"
        f"보낸 곳: {ip_masked}\n"
        "\n---- 내용 ----\n"
        f"{message}\n"
        "\n----\n스타트업 리걸닥터 피드백 버튼에서 보낸 메일입니다. 보낸 사람의 연락처는 받지 않습니다.\n"
    )
    return m


def send(m: EmailMessage) -> None:
    host = os.environ["LD_SMTP_HOST"]
    port = int(os.getenv("LD_SMTP_PORT", "587") or 587)
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as s:
            s.login(os.environ["LD_SMTP_USER"], os.environ["LD_SMTP_PASS"])
            s.send_message(m)
    else:
        with smtplib.SMTP(host, port, timeout=20) as s:
            s.starttls(context=ctx)
            s.login(os.environ["LD_SMTP_USER"], os.environ["LD_SMTP_PASS"])
            s.send_message(m)


@router.post("/api/feedback")
async def feedback(body: FeedbackIn, request: Request) -> dict[str, bool]:
    from legaldoctor import alert, usage
    from legaldoctor.web.app import _client_ip

    if not configured():
        raise HTTPException(503, "지금은 피드백을 받을 수 없어요. 잠시 뒤 다시 시도해 주세요")
    if body.kind not in KINDS:
        raise HTTPException(400, "피드백 유형을 골라 주세요")
    message = _clean(body.message)
    if len(message) < MIN_CHARS:
        raise HTTPException(400, f"내용을 {MIN_CHARS}자 이상 적어 주세요")
    if len(message) > MAX_CHARS:
        raise HTTPException(400, f"내용은 {MAX_CHARS}자까지 적을 수 있어요")
    ip = _client_ip(request)
    try:
        _take(ip)
    except HTTPException:
        usage.record("feedback", ip, ok=False)
        raise
    usage.record("feedback", ip, ok=True)
    if body.website.strip():
        return {"ok": True}  # 자동 입력으로 보고 조용히 버림
    view = re.sub(r"\s+", " ", _clean(body.view))[:160]
    m = build_message(body.kind, message, view, alert.mask_ip(ip), datetime.now(usage.KST), body.suggested)
    try:
        await run_in_threadpool(send, m)
    except Exception as e:  # noqa: BLE001  비밀번호가 든 설정값을 기록에 남기지 않도록 오류 종류만 적음
        import logging

        logging.getLogger("legaldoctor.web").warning("피드백 메일 발송 실패: %s", type(e).__name__)
        _refund(ip)
        raise HTTPException(502, "피드백을 보내지 못했어요. 잠시 뒤 다시 시도해 주세요") from None
    return {"ok": True}
