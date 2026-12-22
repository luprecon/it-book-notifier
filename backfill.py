"""2022년~현재 IT 도서 아카이브(docs/data/books.json) 및 상세 정보 일괄 수집 스크립트."""

import argparse
import logging
import time
from datetime import datetime
from typing import List, Optional

from archive import (
    DEFAULT_ARCHIVE_PATH,
    KST,
    book_item_to_record,
    load_archive,
    merge_records,
    parse_published_date,
    save_archive,
)
from book_details import enrich_missing_details
from config import PUBLISHERS, PublisherFeed, REQUEST_TIMEOUT_SECONDS, build_aladin_feed_url
from scrapers import BookItem, _make_session, is_excluded, parse_aladin_feed_html

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

_PAGE_DELAY_SECONDS = 0.25


def _paginate_aladin_feed(
    pub: PublisherFeed,
    session,
    min_year: int = 2022,
    max_pages: int = 25,
) -> List[BookItem]:
    """단일 출판사의 알라딘 신간순 페이지를 min_year 도달까지 순회 수집."""
    collected: List[BookItem] = []
    seen_keys = set()

    for page in range(1, max_pages + 1):
        url = build_aladin_feed_url(
            pub.aladin_publisher_id,
            category_id=pub.category_id,
            page=page,
        )
        try:
            resp = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
            resp.raise_for_status()
            html_text = resp.content.decode("utf-8", errors="replace")
            page_items = parse_aladin_feed_html(
                html_text=html_text,
                publisher_name=pub.name,
                color=pub.color,
                max_books=None,
            )
        except Exception as exc:
            logger.warning("알라딘 백필 실패 (%s p%d): %s", pub.name, page, exc)
            break

        if not page_items:
            break

        new_on_page = 0
        years: List[int] = []
        for item in page_items:
            if item.key in seen_keys:
                continue
            seen_keys.add(item.key)
            new_on_page += 1
            _, _, y = parse_published_date(item.published)
            if y is not None:
                years.append(y)
            if not is_excluded(item.title):
                collected.append(item)

        if new_on_page == 0 or (years and max(years) < min_year):
            break
        time.sleep(_PAGE_DELAY_SECONDS)

    logger.info("알라딘 백필 %s: %d건 수집", pub.name, len(collected))
    return collected


def run_backfill(
    min_year: int = 2022,
    max_pages: int = 25,
    include_details: bool = False,
    details_only: bool = False,
    target_year: Optional[int] = None,
    force_details: bool = False,
) -> None:
    if not details_only:
        today = datetime.now(KST).strftime("%Y-%m-%d")
        collected_records: List[dict] = []

        with _make_session() as session:
            for pub in PUBLISHERS:
                items = _paginate_aladin_feed(
                    pub=pub,
                    session=session,
                    min_year=min_year,
                    max_pages=max_pages,
                )
                for item in items:
                    collected_records.append(book_item_to_record(item, discovered_at=today))

        existing = load_archive(DEFAULT_ARCHIVE_PATH)
        merged = merge_records(existing, collected_records, min_year=min_year)
        save_archive(merged, path=DEFAULT_ARCHIVE_PATH)
        logger.info("아카이브 백필 완료: %d건 -> %d건", len(existing), len(merged))

    if include_details or details_only:
        enrich_missing_details(
            archive_path=DEFAULT_ARCHIVE_PATH,
            max_books=0,
            target_year=target_year,
            force=force_details,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="IT 도서 아카이브 및 상세 정보를 일괄 수집합니다.")
    parser.add_argument("--min-year", type=int, default=2022, help="수집할 최소 출간 연도.")
    parser.add_argument("--max-pages", type=int, default=25, help="출판사별 최대 알라딘 검색 페이지 수.")
    parser.add_argument(
        "--details",
        action="store_true",
        help="목록 백필 후 누락된 도서 상세 정보(소개·목차)도 함께 수집합니다.",
    )
    parser.add_argument(
        "--details-only",
        action="store_true",
        help="목록 수집은 건너뛰고 기존 아카이브의 도서 상세 정보만 일괄 수집합니다.",
    )
    parser.add_argument(
        "--year",
        type=int,
        default=None,
        help="상세 정보 수집 시 특정 출간 연도만 필터링.",
    )
    parser.add_argument(
        "--force-details",
        action="store_true",
        help="이미 수집된 상세 정보도 다시 수집해 덮어씁니다.",
    )
    args = parser.parse_args()
    run_backfill(
        min_year=args.min_year,
        max_pages=args.max_pages,
        include_details=args.details,
        details_only=args.details_only,
        target_year=args.year,
        force_details=args.force_details,
    )


if __name__ == "__main__":
    main()
