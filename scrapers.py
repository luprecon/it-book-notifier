"""알라딘 기반 IT 출판사 신간 수집기."""

import html
import logging
import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from config import (
    EXCLUDE_KEYWORDS,
    HTTP_BACKOFF_FACTOR,
    MAX_BOOKS_PER_PUBLISHER,
    MAX_HTTP_RETRIES,
    PUBLISHERS,
    PublisherFeed,
    REQUEST_TIMEOUT_SECONDS,
    USER_AGENT,
)

logger = logging.getLogger(__name__)

_KEYWORD_PATTERNS: Dict[str, re.Pattern[str]] = {
    kw: re.compile(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])")
    for kw in EXCLUDE_KEYWORDS
    if kw.isascii() and len(kw) <= 3
}
# '공지'가 '인공지능' 내부 부분 문자열에 오탐 매칭되는 현상 방지
_KEYWORD_PATTERNS["공지"] = re.compile(r"(?<!인)공지(?!능)")

_KR_YEAR_MONTH_RE = re.compile(r"\d{4}년\s*\d{1,2}월")
_ALADIN_COVER_SIZE_RE = re.compile(r"(image\.aladin\.co\.kr/.+?)/cover\d+/")
_ALADIN_ITEM_ID_RE = re.compile(r"ItemId=(\d+)", re.I)


def _upgrade_aladin_cover(url: str) -> str:
    """알라딘 2D 정면 표지 URL을 고해상도(cover500) 경로로 상향."""
    if not url:
        return ""
    return _ALADIN_COVER_SIZE_RE.sub(r"\1/cover500/", url)


def _normalize_cover_url(raw_url: str, base_url: str = "") -> str:
    """표지 이미지 URL을 직접 접근 가능한 정규화된 HTTPS/ASCII URL로 변환."""
    raw = html.unescape(raw_url or "").strip()
    if not raw or raw.startswith("data:"):
        return ""
    if raw.startswith("//"):
        raw = f"https:{raw}"
    if raw.startswith("/_next/image") or "/_next/image?" in raw:
        qs = parse_qs(urlsplit(raw).query)
        proxied = (qs.get("url") or [""])[0]
        if proxied:
            return _upgrade_aladin_cover(_normalize_url(proxied))
    if base_url:
        raw = urljoin(base_url, raw)
    return _upgrade_aladin_cover(_normalize_url(raw))


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _normalize_url(url: str) -> str:
    """한글/비ASCII URL을 이중 인코딩 없이 percent-encoding으로 정규화."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    path = quote(parts.path, safe="/:@!$&'()*+,;=-._~%")
    query = quote(parts.query, safe="=&?:@!$'()*+,;/-._~%")
    return urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))


def extract_aladin_item_id(url: str) -> str:
    """알라딘 상품 URL에서 숫자 ItemId를 추출."""
    m = _ALADIN_ITEM_ID_RE.search(url or "")
    return m.group(1) if m else ""


def canonical_aladin_url(item_id: str) -> str:
    """알라딘 ItemId를 표준 상품 URL로 정규화."""
    return f"https://www.aladin.co.kr/shop/wproduct.aspx?ItemId={item_id}"


def _matches_keyword(text_lower: str, keyword: str) -> bool:
    """짧은 영문 키워드 및 충돌 가능한 한글 키워드는 정규식 경계로 오탐을 방지."""
    pattern = _KEYWORD_PATTERNS.get(keyword)
    if pattern is not None:
        return pattern.search(text_lower) is not None
    return keyword in text_lower


def is_excluded(title: str, extra_text: str = "") -> bool:
    """제목 및 부가 메타데이터가 제외 키워드에 해당하는지 검사."""
    haystack = _clean_text(f"{title} {extra_text}").lower()
    if not haystack:
        return False
    return any(_matches_keyword(haystack, kw) for kw in EXCLUDE_KEYWORDS)


@dataclass(frozen=True)
class BookItem:
    publisher: str
    title: str
    url: str
    color: int
    published: str = ""
    tags: Tuple[str, ...] = ()
    cover_url: str = ""
    aladin_id: str = ""

    @property
    def key(self) -> str:
        """중복 제거용 정규화 키."""
        item_id = self.aladin_id or extract_aladin_item_id(self.url)
        if item_id:
            return canonical_aladin_url(item_id)
        if self.url:
            return self.url.strip().rstrip("/")
        norm_title = re.sub(r"\s+", " ", self.title).strip().lower()
        return f"{self.publisher}:{norm_title}"


@dataclass(frozen=True)
class PublisherResult:
    publisher: str
    books: List[BookItem]
    raw_count: int
    error: Optional[str] = None

    @property
    def warning(self) -> Optional[str]:
        """예외 발생 또는 필터 전 원본 수집 건수 0건일 때 헬스체크 경고 반환."""
        if self.error:
            return f"⚠️ [{self.publisher}] 수집 실패: {self.error}"
        if self.raw_count == 0:
            return f"⚠️ [{self.publisher}] 수집 0건 (페이지 구조 또는 선택자 점검 필요)"
        return None


def _make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    retry = Retry(
        total=MAX_HTTP_RETRIES,
        backoff_factor=HTTP_BACKOFF_FACTOR,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def parse_aladin_feed_html(
    html_text: str,
    publisher_name: str,
    color: int = 0x4338CA,
    max_books: Optional[int] = MAX_BOOKS_PER_PUBLISHER,
) -> List[BookItem]:
    """알라딘 검색 결과 HTML에서 도서 목록을 파싱."""
    soup = BeautifulSoup(html_text, "html.parser")

    items: List[BookItem] = []
    seen_urls = set()

    for box in soup.select("div.ss_book_box"):
        a = box.select_one('a.bo3[href*="wproduct.aspx?ItemId="]')
        if a is None:
            continue

        cat_el = box.select_one("span.tit_category")
        cat_text = _clean_text(cat_el.get_text(" ", strip=True)) if cat_el else ""
        if "ebook" in cat_text.lower() or "전자책" in cat_text:
            continue

        href = a.get("href", "")
        raw_url = _normalize_url(urljoin("https://www.aladin.co.kr/", href))
        aladin_id = extract_aladin_item_id(raw_url) or (box.get("itemid") or box.get("itemId") or "").strip()
        full_url = canonical_aladin_url(aladin_id) if aladin_id else raw_url

        title = _clean_text(a.get_text(" ", strip=True))
        list_el = box.select_one("div.ss_book_list")
        meta_text = list_el.get_text(" ", strip=True) if list_el else ""
        date_match = _KR_YEAR_MONTH_RE.search(meta_text)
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
                aladin_id=aladin_id,
            )
        )
        if max_books is not None and len(items) >= max_books:
            break
    return items


def fetch_aladin(pub: PublisherFeed, session: requests.Session) -> List[BookItem]:
    resp = session.get(pub.url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    html_text = resp.content.decode("utf-8", errors="replace")
    return parse_aladin_feed_html(
        html_text=html_text,
        publisher_name=pub.name,
        color=pub.color,
        max_books=MAX_BOOKS_PER_PUBLISHER,
    )


FETCHERS: Dict[str, Callable[[PublisherFeed, requests.Session], List[BookItem]]] = {
    "aladin": fetch_aladin,
}


def fetch_publisher(pub: PublisherFeed, session: requests.Session) -> PublisherResult:
    """단일 출판사를 수집하고 제외 필터를 적용해 PublisherResult 반환."""
    fetcher = FETCHERS.get(pub.kind)
    if not fetcher:
        return PublisherResult(
            publisher=pub.name,
            books=[],
            raw_count=0,
            error=f"지원하지 않는 수집 타입 ({pub.kind})",
        )

    try:
        raw_items = fetcher(pub, session)
    except Exception as exc:
        logger.warning("%s 수집 실패: %s", pub.name, exc)
        return PublisherResult(
            publisher=pub.name,
            books=[],
            raw_count=0,
            error=str(exc),
        )

    valid_items: List[BookItem] = []
    excluded_count = 0
    for item in raw_items:
        if is_excluded(item.title, " ".join(item.tags)):
            excluded_count += 1
            logger.debug("[%s] 제외됨: %s", pub.name, item.title)
            continue
        valid_items.append(item)

    logger.info(
        "%s: 원본 %d건 / 제외 %d건 / 유효 %d건",
        pub.name,
        len(raw_items),
        excluded_count,
        len(valid_items),
    )
    return PublisherResult(
        publisher=pub.name,
        books=valid_items,
        raw_count=len(raw_items),
    )


def fetch_all_books() -> tuple[List[BookItem], List[str]]:
    """모든 출판사를 순회하며 (중복 제거된 유효 도서 목록, 헬스체크 경고 목록) 반환."""
    books: List[BookItem] = []
    warnings: List[str] = []
    seen_keys = set()

    with _make_session() as session:
        for pub in PUBLISHERS:
            result = fetch_publisher(pub, session)
            if result.warning:
                warnings.append(result.warning)
            for item in result.books:
                if item.key in seen_keys:
                    continue
                seen_keys.add(item.key)
                books.append(item)

    return books, warnings
