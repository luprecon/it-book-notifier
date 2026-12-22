"""2022년~현재 IT 도서 아카이브(docs/data/books.json) 과거 목록 일괄 수집 스크립트."""

import argparse
import logging
import re
import time
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

from archive import (
    DEFAULT_ARCHIVE_PATH,
    KST,
    book_item_to_record,
    canonical_title,
    load_archive,
    merge_records,
    normalize_publisher,
    parse_published_date,
    save_archive,
)
from config import PUBLISHERS, PublisherFeed, REQUEST_TIMEOUT_SECONDS
from scrapers import (
    BookItem,
    _clean_text,
    _make_session,
    _normalize_cover_url,
    _normalize_url,
    _upgrade_aladin_cover,
    fetch_aladin,
    fetch_gilbut,
    fetch_hanbit,
    fetch_onlybook,
    fetch_rss,
    fetch_wikibook,
    is_excluded,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

_EASYSPUB_BRAND_COOKIE = quote("pub001A02이지스퍼블리싱")
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_KR_YM_RE = re.compile(r"\d{4}년\s*\d{1,2}월")
_PAGE_DELAY_SECONDS = 0.25


_ALADIN_PUBLISHER_IDS: Dict[str, str] = {
    "제이펍": "제이펍@33202",
    "인사이트": "인사이트@10799",
    "한빛미디어": "한빛미디어@6555",
    "한빛아카데미": "한빛아카데미(교재)@80548",
    "위키북스": "위키북스@20415",
    "프리렉": "프리렉@8202",
    "에이콘출판": "에이콘출판@7509",
    "이지스퍼블리싱": "이지스퍼블리싱@48022",
}


def _aladin_url(publisher_query: str, page: int, category_id: Optional[str] = "351") -> str:
    pub_id = _ALADIN_PUBLISHER_IDS.get(publisher_query)
    if pub_id:
        base = (
            "https://www.aladin.co.kr/search/wsearchresult.aspx"
            f"?PublisherSearch={quote(pub_id)}&BranchType=1"
        )
    else:
        base = (
            "https://www.aladin.co.kr/search/wsearchresult.aspx"
            f"?SearchTarget=Book&KeyPublisher={quote(publisher_query)}"
        )
    if category_id:
        base += f"&CategorySearch={quote(f'{category_id},0@0')}"
    return f"{base}&SortOrder=5&page={page}"


def _fetch_aladin_page(
    publisher_name: str,
    publisher_query: str,
    page: int,
    session,
    category_id: Optional[str] = "351",
    color: int = 0x4338CA,
) -> List[BookItem]:
    url = _aladin_url(publisher_query, page, category_id=category_id)
    resp = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    items: List[BookItem] = []
    seen_urls = set()
    for box in soup.select("div.ss_book_box"):
        a = box.select_one('a.bo3[href*="wproduct.aspx?ItemId="]')
        if a is None:
            continue
        href = a.get("href", "")
        full_url = _normalize_url(urljoin("https://www.aladin.co.kr/", href))
        title = _clean_text(a.get_text(" ", strip=True))
        list_el = box.select_one("div.ss_book_list")
        meta_text = list_el.get_text(" ", strip=True) if list_el else ""
        date_match = _KR_YM_RE.search(meta_text)
        published = _clean_text(date_match.group(0)) if date_match else ""
        img_el = box.select_one("img.front_cover[src]") or box.select_one(".cover_area img[src]")
        cover_url = _normalize_cover_url(
            img_el.get("src", "") if img_el else "",
            "https://www.aladin.co.kr/",
        )
        if not title or len(title) < 2 or not full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        items.append(
            BookItem(
                publisher=publisher_name,
                title=title,
                url=full_url,
                color=color,
                published=published,
                cover_url=cover_url,
            )
        )
    return items


def _paginate_aladin(
    publisher_name: str,
    publisher_query: str,
    session,
    min_year: int,
    max_pages: int = 25,
    category_id: Optional[str] = "351",
    color: int = 0x4338CA,
) -> List[BookItem]:
    collected: List[BookItem] = []
    seen_urls = set()
    for page in range(1, max_pages + 1):
        items = _fetch_aladin_page(
            publisher_name=publisher_name,
            publisher_query=publisher_query,
            page=page,
            session=session,
            category_id=category_id,
            color=color,
        )
        if not items:
            break
        new_on_page = 0
        years: List[int] = []
        for item in items:
            if item.url in seen_urls:
                continue
            seen_urls.add(item.url)
            new_on_page += 1
            _, _, y = parse_published_date(item.published)
            if y is not None:
                years.append(y)
            if y is None or y >= min_year:
                collected.append(item)
        if new_on_page == 0:
            break
        if years and max(years) < min_year:
            break
        time.sleep(_PAGE_DELAY_SECONDS)
    logger.info("Aladin %s (cat=%s): %d건 수집", publisher_name, category_id or "all", len(collected))
    return collected


def _fetch_easyspub_page(page: int, session, color: int = 0xFF6B6B) -> List[BookItem]:
    url = "https://www.easyspub.co.kr/20_Menu/BookList/PUB"
    resp = session.post(
        url,
        data={"page": str(page)},
        timeout=REQUEST_TIMEOUT_SECONDS,
        cookies={"BrandCode": _EASYSPUB_BRAND_COOKIE},
        headers={"Referer": url},
    )
    resp.raise_for_status()
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    items: List[BookItem] = []
    seen_urls = set()
    for card in soup.select(".book_list_area li"):
        a = card.select_one("a.BtnPageView[alt]")
        if a is None:
            continue
        book_id = re.sub(r"^V", "", (a.get("alt") or "").strip())
        if not book_id:
            continue
        full_url = _normalize_url(
            f"https://www.easyspub.co.kr/20_Menu/BookView/PUB/{book_id}/PUB"
        )
        title_el = card.select_one(".brief_info p.title")
        title = _clean_text(title_el.get_text(" ", strip=True) if title_el else "")
        info_el = card.select_one(".brief_info p.book_info")
        info_text = info_el.get_text(" ", strip=True) if info_el else ""
        date_match = _ISO_DATE_RE.search(info_text)
        published = date_match.group(0) if date_match else ""
        img_el = card.select_one(".img_area img[src]")
        cover_url = _normalize_cover_url(
            img_el.get("src", "") if img_el else "",
            "https://www.easyspub.co.kr/",
        )
        if not title or len(title) < 2 or not full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        items.append(
            BookItem(
                publisher="이지스퍼블리싱",
                title=title,
                url=full_url,
                color=color,
                published=published,
                cover_url=cover_url,
            )
        )
    return items


def _fetch_official_cards_no_limit(
    url: str,
    publisher_name: str,
    kind: str,
    session,
    color: int,
) -> List[BookItem]:
    """MAX_BOOKS_PER_PUBLISHER 제한 없이 공식 페이지 한 페이지 전체를 수집."""
    resp = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")
    items: List[BookItem] = []
    seen_urls = set()

    if kind == "hanbit":
        for a in soup.select('a[href^="/books/"][href*="?code="]'):
            full_url = _normalize_url(urljoin(url, a.get("href", "")))
            title_el = a.select_one("h4")
            title = _clean_text(title_el.get_text(" ", strip=True) if title_el else "")
            if not title:
                img = a.select_one("img[alt]")
                title = _clean_text(img.get("alt", "") if img else "")
            img_el = a.select_one("img[src]")
            cover_url = _normalize_cover_url(img_el.get("src", "") if img_el else "", url)
            if not title or len(title) < 2 or not full_url or full_url in seen_urls:
                continue
            seen_urls.add(full_url)
            items.append(
                BookItem(
                    publisher=publisher_name,
                    title=title,
                    url=full_url,
                    color=color,
                    cover_url=cover_url,
                )
            )
    elif kind == "wikibook":
        for card in soup.select("article.wb-book-card"):
            a = card.select_one("a.wb-book-card__link[href]")
            if a is None:
                continue
            full_url = _normalize_url(urljoin(url, a.get("href", "")))
            title_el = card.select_one(".wb-book-card__title")
            title = _clean_text(title_el.get_text(" ", strip=True) if title_el else "")
            img_el = card.select_one("img.wb-cover__img[src]")
            cover_url = _normalize_cover_url(img_el.get("src", "") if img_el else "", url)
            if not title or len(title) < 2 or not full_url or full_url in seen_urls:
                continue
            seen_urls.add(full_url)
            items.append(
                BookItem(
                    publisher=publisher_name,
                    title=title,
                    url=full_url,
                    color=color,
                    cover_url=cover_url,
                )
            )
    return items


def _strip_edition_suffix(title: str) -> str:
    return re.sub(
        r"[\s\-─━—:\(\[]*(?:전면\s*개정(?:\s*\d*\s*판)?|개정\s*\d*\s*판|제?\s*\d+\s*판|\d+\s*/\s*e)\s*[\)\]]*$"
        r"|\s*[\(\[](?:개정|전면|\d+판|\d+/e).*?[\)\]]",
        "",
        title,
        flags=re.I,
    ).strip()


def _edition_signature(title: str) -> str:
    """개정판/판수 표기를 정규화해 초판과 개정판이 서로 잘못 매칭되는 현상 방지."""
    m = re.search(r"개정\s*(\d*)\s*판|(\d+)\s*판|(\d+)\s*/\s*e", title or "", re.I)
    if not m:
        return ""
    if m.group(1) is not None:
        num = m.group(1) or "1"
        return f"rev{num}"
    if m.group(2) is not None:
        return f"ed{m.group(2)}"
    return f"ed{m.group(3)}"


def _lookup_aladin_meta(
    title: str,
    exact_map: Dict[str, BookItem],
    prefix_map: Dict[str, List[BookItem]],
) -> Optional[BookItem]:
    ck = canonical_title(title)
    sig = _edition_signature(title)

    exact = exact_map.get(ck)
    if exact and _edition_signature(exact.title) == sig:
        return exact

    stripped = canonical_title(_strip_edition_suffix(title))
    if stripped and stripped in prefix_map:
        for cand in prefix_map[stripped]:
            if _edition_signature(cand.title) == sig:
                return cand

    # 제목 앞부분(부제 분리) 보조 탐색 시에도 판수(edition)가 일치해야 매칭
    if len(ck) >= 6:
        for key, item in exact_map.items():
            if _edition_signature(item.title) != sig:
                continue
            if len(key) >= 6 and (ck.startswith(key) or key.startswith(ck)):
                return item
    return None


def _backfill_dated_official(
    publisher_name: str,
    page_url_fn,
    fetcher_fn,
    session,
    min_year: int,
    max_pages: int,
    color: int,
) -> List[BookItem]:
    collected: List[BookItem] = []
    seen_urls = set()
    for page in range(1, max_pages + 1):
        pub = PublisherFeed(
            name=publisher_name,
            url=page_url_fn(page),
            kind="gilbut" if "gilbut" in page_url_fn(1) else "onlybook",
            color=color,
        )
        items = fetcher_fn(pub, session)
        if not items:
            break
        new_on_page = 0
        years: List[int] = []
        for item in items:
            if item.url in seen_urls:
                continue
            seen_urls.add(item.url)
            new_on_page += 1
            _, _, y = parse_published_date(item.published)
            if y is not None:
                years.append(y)
            if y is None or y >= min_year:
                collected.append(item)
        if new_on_page == 0:
            break
        if years and max(years) < min_year:
            break
        time.sleep(_PAGE_DELAY_SECONDS)
    logger.info("공식 페이지네이션 %s: %d건 수집", publisher_name, len(collected))
    return collected


def _backfill_official_with_aladin_dates(
    publisher_name: str,
    page_url_fn,
    kind: str,
    session,
    min_year: int,
    max_official_pages: int,
    aladin_category_id: Optional[str],
    aladin_max_pages: int,
    color: int,
    aladin_min_year: Optional[int] = None,
) -> List[dict]:
    today = datetime.now(KST).strftime("%Y-%m-%d")
    aladin_items = _paginate_aladin(
        publisher_name=publisher_name,
        publisher_query=publisher_name,
        session=session,
        min_year=aladin_min_year if aladin_min_year is not None else min_year - 1,
        max_pages=aladin_max_pages,
        category_id=aladin_category_id,
        color=color,
    )
    exact_map: Dict[str, BookItem] = {}
    prefix_map: Dict[str, List[BookItem]] = {}
    for item in aladin_items:
        ck = canonical_title(item.title)
        if ck and ck not in exact_map:
            exact_map[ck] = item
        pk = canonical_title(_strip_edition_suffix(item.title))
        if pk:
            prefix_map.setdefault(pk, []).append(item)

    records: List[dict] = []
    seen_urls = set()
    last_known_year = datetime.now(KST).year

    for page in range(1, max_official_pages + 1):
        items = _fetch_official_cards_no_limit(
            url=page_url_fn(page),
            publisher_name=publisher_name,
            kind=kind,
            session=session,
            color=color,
        )
        if not items:
            break
        new_items = [it for it in items if it.url not in seen_urls]
        if not new_items:
            break
        for it in new_items:
            seen_urls.add(it.url)

        matched_years: List[int] = []
        enriched_pairs: List[Tuple[BookItem, Optional[str], Optional[int]]] = []
        for it in new_items:
            hit = _lookup_aladin_meta(it.title, exact_map, prefix_map)
            if hit:
                _, _, y = parse_published_date(hit.published)
                if y is not None:
                    matched_years.append(y)
                enriched_pairs.append(
                    (
                        BookItem(
                            publisher=it.publisher,
                            title=it.title,
                            url=it.url,
                            color=it.color,
                            published=hit.published,
                            cover_url=it.cover_url or hit.cover_url,
                        ),
                        hit.published,
                        y,
                    )
                )
            else:
                enriched_pairs.append((it, None, None))

        if matched_years:
            page_year = Counter(matched_years).most_common(1)[0][0]
            last_known_year = page_year
        else:
            page_year = last_known_year

        # 페이지 내 날짜가 확인된 도서가 3권 이상이고 모두 min_year 미만이면 중단
        if len(matched_years) >= 3 and max(matched_years) < min_year:
            logger.info("%s 공식 페이지 %d에서 %d년 이전 도달 → 중단", publisher_name, page, min_year)
            break

        for book_item, _, y in enriched_pairs:
            if is_excluded(book_item.title):
                continue
            if y is not None and y < min_year:
                continue
            rec = book_item_to_record(
                book_item,
                discovered_at=today,
                fallback_year=page_year if not book_item.published else None,
            )
            records.append(rec)

        time.sleep(_PAGE_DELAY_SECONDS)

    logger.info("공식+날짜보강 %s: %d건 완료", publisher_name, len(records))
    return records


def run_backfill(min_year: int = 2022) -> None:
    today = datetime.now(KST).strftime("%Y-%m-%d")
    pub_by_name = {p.name: p for p in PUBLISHERS}
    collected_records: List[dict] = []

    with _make_session() as session:
        # 1. 길벗 (IT전문서/입문서 + IT대학교재)
        for feed_name, code, max_p in [
            ("길벗", "003000000", 25),
            ("길벗(IT대학교재)", "041000000", 15),
        ]:
            items = _backfill_dated_official(
                publisher_name=feed_name,
                page_url_fn=lambda p, c=code: (
                    "https://www.gilbut.co.kr/search/search_book_list_result"
                    f"?code={c}&list_size=20&order=date&descending=true&page={p}"
                ),
                fetcher_fn=fetch_gilbut,
                session=session,
                min_year=min_year,
                max_pages=max_p,
                color=pub_by_name[feed_name].color,
            )
            for it in items:
                if not is_excluded(it.title):
                    collected_records.append(book_item_to_record(it, discovered_at=today))

        # 2. 이지스퍼블리싱 (POST 페이지네이션 + 알라딘 2D 정면 표지 보강)
        easys_aladin = _paginate_aladin(
            publisher_name="이지스퍼블리싱",
            publisher_query="이지스퍼블리싱",
            session=session,
            min_year=min_year - 1,
            max_pages=20,
            category_id=None,
            color=pub_by_name["이지스퍼블리싱"].color,
        )
        ep_exact: Dict[str, BookItem] = {}
        ep_prefix: Dict[str, List[BookItem]] = {}
        for item in easys_aladin:
            if is_excluded(item.title):
                continue
            ck = canonical_title(item.title)
            if ck and ck not in ep_exact:
                ep_exact[ck] = item
            pk = canonical_title(_strip_edition_suffix(item.title))
            if pk:
                ep_prefix.setdefault(pk, []).append(item)

        easys_seen = set()
        for page in range(1, 30):
            items = _fetch_easyspub_page(page, session, color=pub_by_name["이지스퍼블리싱"].color)
            if not items:
                break
            new_on_page = 0
            years: List[int] = []
            for it in items:
                if it.url in easys_seen:
                    continue
                easys_seen.add(it.url)
                new_on_page += 1
                _, _, y = parse_published_date(it.published)
                if y is not None:
                    years.append(y)
                if (y is None or y >= min_year) and not is_excluded(it.title):
                    hit = _lookup_aladin_meta(it.title, ep_exact, ep_prefix)
                    if hit and hit.cover_url:
                        it = BookItem(
                            publisher=it.publisher,
                            title=it.title,
                            url=it.url,
                            color=it.color,
                            published=it.published,
                            cover_url=_upgrade_aladin_cover(hit.cover_url),
                        )
                    collected_records.append(book_item_to_record(it, discovered_at=today))
            if new_on_page == 0 or (years and max(years) < min_year):
                break
            time.sleep(_PAGE_DELAY_SECONDS)
        logger.info("공식 페이지네이션 이지스퍼블리싱: %d건 수집", len(easys_seen))

        # 3. 책만 (+ 펴낸 책 페이지네이션 + 알라딘 영구 표지 URL 보강)
        onlybook_items = _backfill_dated_official(
            publisher_name="책만",
            page_url_fn=lambda p: (
                "https://www.onlybook.co.kr/category/%2B%20%ED%8E%B4%EB%82%B8%20%EC%B1%85"
                f"?page={p}"
            ),
            fetcher_fn=fetch_onlybook,
            session=session,
            min_year=min_year,
            max_pages=12,
            color=pub_by_name["책만"].color,
        )
        onlybook_aladin = _paginate_aladin(
            publisher_name="책만",
            publisher_query="책만",
            session=session,
            min_year=min_year,
            max_pages=10,
            category_id=None,
            color=pub_by_name["책만"].color,
        )
        ob_exact: Dict[str, BookItem] = {}
        ob_prefix: Dict[str, List[BookItem]] = {}
        for item in onlybook_aladin:
            ck = canonical_title(item.title)
            if ck and ck not in ob_exact:
                ob_exact[ck] = item
            pk = canonical_title(_strip_edition_suffix(item.title))
            if pk:
                ob_prefix.setdefault(pk, []).append(item)
        for it in onlybook_items:
            if is_excluded(it.title):
                continue
            hit = _lookup_aladin_meta(it.title, ob_exact, ob_prefix)
            if hit and hit.cover_url:
                it = BookItem(
                    publisher=it.publisher,
                    title=it.title,
                    url=it.url,
                    color=it.color,
                    published=it.published,
                    cover_url=hit.cover_url,
                )
            collected_records.append(book_item_to_record(it, discovered_at=today))

        # 4. 에이콘출판 (알라딘 IT 카테고리)
        acorn_items = _paginate_aladin(
            publisher_name="에이콘출판",
            publisher_query="에이콘출판",
            session=session,
            min_year=min_year,
            max_pages=25,
            category_id="351",
            color=pub_by_name["에이콘출판"].color,
        )
        for it in acorn_items:
            if not is_excluded(it.title):
                collected_records.append(book_item_to_record(it, discovered_at=today))

        # 5. 한빛미디어, 한빛아카데미, 위키북스 (공식 URL/표지 + 알라딘 날짜 보강)
        collected_records.extend(
            _backfill_official_with_aladin_dates(
                publisher_name="한빛미디어",
                page_url_fn=lambda p: f"https://www.hanbit.co.kr/books/it-programming?page={p}",
                kind="hanbit",
                session=session,
                min_year=min_year,
                max_official_pages=20,
                aladin_category_id="351",
                aladin_max_pages=25,
                color=pub_by_name["한빛미디어"].color,
            )
        )
        collected_records.extend(
            _backfill_official_with_aladin_dates(
                publisher_name="한빛아카데미",
                page_url_fn=lambda p: f"https://www.hanbit.co.kr/books/textbooks?page={p}",
                kind="hanbit",
                session=session,
                min_year=min_year,
                max_official_pages=18,
                aladin_category_id=None,
                aladin_max_pages=25,
                color=pub_by_name["한빛아카데미"].color,
            )
        )
        collected_records.extend(
            _backfill_official_with_aladin_dates(
                publisher_name="위키북스",
                page_url_fn=lambda p: f"https://wikibook.co.kr/list/?wb_page={p}",
                kind="wikibook",
                session=session,
                min_year=min_year,
                max_official_pages=15,
                aladin_category_id="351",
                aladin_max_pages=30,
                aladin_min_year=2018,
                color=pub_by_name["위키북스"].color,
            )
        )

        # 6. 제이펍·인사이트 (알라딘 IT 전용) / 프리렉 (공식 RSS + 알라딘 IT 보충)
        for pub_name in ("제이펍", "인사이트"):
            pub = pub_by_name[pub_name]
            aladin_items = _paginate_aladin(
                publisher_name=pub_name,
                publisher_query=pub_name,
                session=session,
                min_year=min_year,
                max_pages=25,
                category_id="351",
                color=pub.color,
            )
            for it in aladin_items:
                if not is_excluded(it.title):
                    collected_records.append(book_item_to_record(it, discovered_at=today))

        freelec_pub = pub_by_name["프리렉"]
        try:
            rss_items = fetch_rss(freelec_pub, session)
            for it in rss_items:
                if not is_excluded(it.title, " ".join(it.tags)):
                    collected_records.append(book_item_to_record(it, discovered_at=today))
            logger.info("공식 RSS 프리렉: %d건 수집", len(rss_items))
        except Exception as exc:
            logger.warning("공식 RSS 프리렉 실패 (알라딘으로 계속): %s", exc)

        freelec_aladin = _paginate_aladin(
            publisher_name="프리렉",
            publisher_query="프리렉",
            session=session,
            min_year=min_year,
            max_pages=25,
            category_id="351",
            color=freelec_pub.color,
        )
        for it in freelec_aladin:
            if not is_excluded(it.title):
                collected_records.append(book_item_to_record(it, discovered_at=today))

    existing = load_archive(DEFAULT_ARCHIVE_PATH)
    merged = merge_records(existing, collected_records, min_year=min_year)
    save_archive(merged, DEFAULT_ARCHIVE_PATH)

    by_pub = Counter(r["publisher"] for r in merged)
    by_year = Counter(r.get("year") for r in merged)
    with_cover = sum(1 for r in merged if r.get("cover_url"))
    non_ascii_url = sum(1 for r in merged if not r.get("url", "").isascii())

    print("\n=== BACKFILL SUMMARY ===")
    print(f"Total books: {len(merged)} | With cover: {with_cover} ({with_cover / max(len(merged), 1) * 100:.1f}%) | Non-ASCII URLs: {non_ascii_url}")
    print("\nBy publisher:")
    for name, cnt in by_pub.most_common():
        print(f"  - {name}: {cnt}권")
    print("\nBy year:")
    for yr in sorted((y for y in by_year if y is not None), reverse=True):
        print(f"  - {yr}: {by_year[yr]}권")
    print(f"\nSaved to: {DEFAULT_ARCHIVE_PATH}")


def main() -> None:
    parser = argparse.ArgumentParser(description="2022년~현재 IT 도서 아카이브 과거 목록 일괄 수집")
    parser.add_argument("--min-year", type=int, default=2022, help="수집 시작 연도 (기본 2022)")
    args = parser.parse_args()
    run_backfill(min_year=args.min_year)


if __name__ == "__main__":
    main()
