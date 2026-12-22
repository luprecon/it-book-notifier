"""IT 출판사 신간 알림 실행 엔트리포인트.

실행 순서 불변식:
  1. 알라딘 신간 피드 수집 (`fetch_all_books`)
  2. 로컬 아카이브 병합 (`update_archive`)
  3. 디스코드 알림 발송 및 `seen_books.json` 저장 (타임아웃으로 인한 알림 유실 방지)
  4. 후순위 점진 보강 (`enrich_missing_store_links`, `enrich_missing_details`)
"""

import argparse
import logging
import os
from typing import List

from dotenv import load_dotenv

from archive import load_archive, update_archive
from book_details import enrich_missing_details
from notifier import send_discord_notifications
from scrapers import BookItem, fetch_all_books
from state import load_seen_keys, save_seen_keys
from store_links import enrich_missing_store_links

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="IT 출판사 신간을 확인해 디스코드로 알립니다.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="디스코드 전송과 seen_books.json 갱신 없이 콘솔에만 출력합니다.",
    )
    parser.add_argument(
        "--init-state",
        action="store_true",
        help="현재 수집된 도서를 모두 확인 처리만 하고 디스코드 알림은 보내지 않습니다.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="테스트용으로 전송할 최대 신간 수 (0이면 전체).",
    )
    return parser.parse_args()


def main() -> None:
    load_dotenv()
    args = parse_args()
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

    seen_keys = load_seen_keys()
    seen_set = set(seen_keys)
    all_books, warnings = fetch_all_books()

    for warning in warnings:
        logger.warning(warning)

    new_books: List[BookItem] = [b for b in all_books if b.key not in seen_set]
    logger.info(
        "전체 유효 수집 %d건 / 신규 %d건 / 경고 %d건",
        len(all_books),
        len(new_books),
        len(warnings),
    )

    if args.init_state:
        save_seen_keys(seen_keys, [b.key for b in all_books])
        logger.info("초기 상태 저장 완료 (%d건 기준).", len(all_books))
        return

    if not args.dry_run and all_books:
        update_archive(all_books)

    if args.limit > 0:
        new_books = new_books[: args.limit]

    if new_books or warnings:
        store_ids_by_url = None
        if not args.dry_run and new_books:
            store_ids_by_url = {}
            for r in load_archive():
                if r.get("url"):
                    store_ids_by_url[r["url"].strip().rstrip("/")] = r
                if r.get("aladin_id"):
                    store_ids_by_url[f"https://www.aladin.co.kr/shop/wproduct.aspx?ItemId={r['aladin_id']}"] = r

        send_discord_notifications(
            webhook_url=webhook_url,
            books=new_books,
            warnings=warnings,
            dry_run=args.dry_run,
            store_ids_by_url=store_ids_by_url,
        )

        if not args.dry_run and new_books:
            save_seen_keys(seen_keys, [b.key for b in new_books])
            logger.info("seen_books.json 업데이트 완료.")
    else:
        logger.info("오늘은 새로 올라온 책이 없습니다.")

    # 알림 발송·상태 저장 후 점진 보강 실행 (타임아웃 시에도 알림 유실 방지)
    if not args.dry_run and all_books:
        try:
            enrich_missing_store_links(max_books=20)
        except Exception as exc:
            logger.warning("서점 직접 링크 보강 실패: %s", exc)
        try:
            enrich_missing_details(max_books=20)
        except Exception as exc:
            logger.warning("도서 상세 정보 보강 실패: %s", exc)


if __name__ == "__main__":
    main()
