"""디스코드 웹훅 알림 전송기."""

import logging
import time
from typing import Dict, List, Optional
from urllib.parse import quote

import requests

from config import REQUEST_TIMEOUT_SECONDS
from scrapers import BookItem

logger = logging.getLogger(__name__)

MAX_EMBEDS_PER_REQUEST = 10
CHUNK_DELAY_SECONDS = 0.5
DEFAULT_RETRY_AFTER_SECONDS = 1.5
MAX_RETRY_AFTER_SECONDS = 10.0
WARNING_EMBED_COLOR = 0xE74C3C


def _build_bookstore_links_md(
    book: BookItem,
    store_ids: Optional[Dict[str, str]] = None,
) -> str:
    ids = store_ids or {}
    encoded = quote(f"{book.title} {book.publisher}".strip())

    kyobo_id = ids.get("kyobo_id", "")
    kyobo_url = (
        f"https://product.kyobobook.co.kr/detail/{kyobo_id}"
        if kyobo_id
        else f"https://search.kyobobook.co.kr/search?keyword={encoded}"
    )

    yes24_id = ids.get("yes24_id", "")
    yes24_url = (
        f"https://www.yes24.com/Product/Goods/{yes24_id}"
        if yes24_id
        else f"https://www.yes24.com/Product/Search?domain=BOOK&query={encoded}"
    )

    aladin_id = ids.get("aladin_id", "")
    if aladin_id:
        aladin_url = f"https://www.aladin.co.kr/shop/wproduct.aspx?ItemId={aladin_id}"
    elif "aladin.co.kr/" in (book.url or ""):
        aladin_url = book.url
    else:
        aladin_url = f"https://www.aladin.co.kr/search/wsearchresult.aspx?SearchTarget=Book&SearchWord={encoded}"

    return f"[교보문고]({kyobo_url}) · [예스24]({yes24_url}) · [알라딘]({aladin_url})"


def _book_to_embed(
    book: BookItem,
    store_ids: Optional[Dict[str, str]] = None,
) -> dict:
    embed = {
        "title": book.title[:250],
        "url": book.url,
        "color": book.color,
        "author": {"name": book.publisher},
    }
    desc_lines: List[str] = []
    if book.published:
        desc_lines.append(f"게시/출간일: {book.published}")
    desc_lines.append(_build_bookstore_links_md(book, store_ids))
    embed["description"] = "\n".join(desc_lines)
    if book.cover_url:
        embed["thumbnail"] = {"url": book.cover_url}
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
            date_suffix = f" [{book.published}]" if book.published else ""
            lines.append(
                f"- [{book.publisher}] {book.title}{date_suffix} ({book.url})"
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
    store_ids_by_url: Optional[Dict[str, Dict[str, str]]] = None,
) -> bool:
    """신간 알림과 헬스체크 경고를 전송. 실제 전송/출력 시 True, 보낼 내용 없으면 False 반환."""
    warning_list = warnings or []
    if not books and not warning_list:
        logger.info("보낼 신간 알림 및 경고가 없습니다.")
        return False

    ordered = sorted(books, key=lambda b: b.publisher)

    if dry_run:
        print(format_console_preview(ordered, warning_list))
        return True

    if not webhook_url:
        raise RuntimeError("DISCORD_WEBHOOK_URL 환경 변수가 설정되지 않았습니다.")

    lookup = store_ids_by_url or {}
    embeds = [_book_to_embed(b, lookup.get(b.url.strip().rstrip("/"))) for b in ordered]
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
