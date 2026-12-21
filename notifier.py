"""디스코드 웹훅 알림 전송기."""

import logging
import time
from typing import List, Optional

import requests

from config import REQUEST_TIMEOUT_SECONDS
from scrapers import BookItem

logger = logging.getLogger(__name__)

MAX_EMBEDS_PER_REQUEST = 10
CHUNK_DELAY_SECONDS = 0.5
DEFAULT_RETRY_AFTER_SECONDS = 1.5
MAX_RETRY_AFTER_SECONDS = 10.0
WARNING_EMBED_COLOR = 0xE74C3C


def _book_to_embed(book: BookItem) -> dict:
    keywords = book.matched_keywords
    prefix = "⭐ " if keywords else ""
    description_lines: List[str] = []
    if keywords:
        tags = ", ".join(f"`{kw}`" for kw in keywords[:5])
        description_lines.append(f"관심 키워드: {tags}")
    if book.published:
        description_lines.append(f"게시/출간일: {book.published}")

    embed = {
        "title": f"{prefix}{book.title}"[:250],
        "url": book.url,
        "color": book.color,
        "author": {"name": book.publisher},
    }
    if description_lines:
        embed["description"] = "\n".join(description_lines)
    return embed


def _warnings_to_embed(warnings: List[str]) -> dict:
    return {
        "title": f"⚠️ 수집 헬스체크 경고 ({len(warnings)}건)",
        "color": WARNING_EMBED_COLOR,
        "description": "\n".join(warnings)[:4000],
    }


def _post_webhook(webhook_url: str, payload: dict) -> None:
    resp = requests.post(
        webhook_url,
        json=payload,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if resp.status_code == 429:
        try:
            retry_after = float(resp.json().get("retry_after", DEFAULT_RETRY_AFTER_SECONDS))
        except (ValueError, TypeError, AttributeError):
            retry_after = DEFAULT_RETRY_AFTER_SECONDS
        wait_seconds = min(max(retry_after, 0.5), MAX_RETRY_AFTER_SECONDS)
        logger.warning("디스코드 rate limit(429) 감지: %.1f초 후 재시도합니다.", wait_seconds)
        time.sleep(wait_seconds)
        resp = requests.post(
            webhook_url,
            json=payload,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    resp.raise_for_status()


def format_console_preview(
    books: List[BookItem],
    warnings: Optional[List[str]] = None,
) -> str:
    lines: List[str] = []
    if books:
        lines.append(f"📚 신규 IT 도서 {len(books)}건 발견")
        for book in books:
            star = "⭐ " if book.matched_keywords else ""
            date_suffix = f" [{book.published}]" if book.published else ""
            lines.append(
                f"- [{book.publisher}] {star}{book.title}{date_suffix} ({book.url})"
            )
    if warnings:
        if lines:
            lines.append("")
        lines.append(f"⚠️ 수집 헬스체크 경고 ({len(warnings)}건)")
        for warning in warnings:
            lines.append(f"- {warning}")
    return "\n".join(lines)


def send_discord_notifications(
    webhook_url: str,
    books: List[BookItem],
    warnings: Optional[List[str]] = None,
    dry_run: bool = False,
) -> bool:
    """신간 알림과 헬스체크 경고를 전송. 실제 전송/출력 시 True, 보낼 내용 없으면 False 반환."""
    warning_list = warnings or []
    if not books and not warning_list:
        logger.info("보낼 신간 알림 및 경고가 없습니다.")
        return False

    # 관심 키워드 매칭 도서를 먼저 보여주기
    ordered = sorted(books, key=lambda b: (0 if b.matched_keywords else 1, b.publisher))

    if dry_run:
        print(format_console_preview(ordered, warning_list))
        return True

    if not webhook_url:
        raise RuntimeError("DISCORD_WEBHOOK_URL 환경 변수가 설정되지 않았습니다.")

    embeds = [_book_to_embed(b) for b in ordered]
    for i in range(0, len(embeds), MAX_EMBEDS_PER_REQUEST):
        if i > 0:
            time.sleep(CHUNK_DELAY_SECONDS)
        chunk = embeds[i : i + MAX_EMBEDS_PER_REQUEST]
        header = (
            f"📚 **IT 출판사 신간 알림** (총 {len(ordered)}건)"
            if i == 0
            else f"📚 신간 알림 (계속 {i + 1}~{i + len(chunk)})"
        )
        payload = {"content": header, "embeds": chunk}
        _post_webhook(webhook_url, payload)
        logger.info("디스코드 신간 전송 완료: %d건", len(chunk))

    if warning_list:
        if embeds:
            time.sleep(CHUNK_DELAY_SECONDS)
        warning_payload = {
            "content": "⚠️ **출판사 신간 수집 헬스체크 경고**",
            "embeds": [_warnings_to_embed(warning_list)],
        }
        _post_webhook(webhook_url, warning_payload)
        logger.info("디스코드 헬스체크 경고 전송 완료: %d건", len(warning_list))

    return True
