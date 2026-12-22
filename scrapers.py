"""출판사별 RSS 및 웹 페이지 신간 수집기."""

import html
import logging
import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urljoin, urlsplit, urlunsplit

import feedparser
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

_DATE_RE = re.compile(r"\d{4}\.\d{2}\.\d{2}")
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_KR_YEAR_MONTH_RE = re.compile(r"\d{4}년\s*\d{1,2}월")
_EASYSPUB_BRAND_COOKIE = quote("pub001A02이지스퍼블리싱")
_EASYSPUB_ALADIN_URL = (
    "https://www.aladin.co.kr/search/wsearchresult.aspx"
    "?PublisherSearch=%EC%9D%B4%EC%A7%80%EC%8A%A4%ED%8D%BC%EB%B8%94%EB%A6%AC%EC%8B%B1@48022"
    "&BranchType=1&SortOrder=5"
)
_ALADIN_COVER_SIZE_RE = re.compile(r"(image\.aladin\.co\.kr/.+?)/cover\d+/")
_EDITION_TAIL_RE = re.compile(
    r"[\s\-─━—:\(\[]*(?:전면\s*개정(?:\s*\d*\s*판)?|개정\s*\d*\s*판|제?\s*\d+\s*판|\d+\s*/\s*e)\s*[\)\]]*$",
    re.I,
)
_NON_KEY_CHAR_RE = re.compile(r"[^0-9a-z가-힣]+")
_HTML_IMG_SRC_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.I)


def _upgrade_aladin_cover(url: str) -> str:
    """알라딘 2D 정면 표지 URL을 고해상도(cover500) 경로로 상향."""
    if not url:
        return ""
    return _ALADIN_COVER_SIZE_RE.sub(r"\1/cover500/", url)


def _easyspub_title_keys(title: str) -> Tuple[str, str]:
    """이지스퍼블리싱-알라딘 표지 매칭용 (전체 키, 판수 제거 기본 키) 반환."""
    cleaned = _clean_text(title)
    full_key = _NON_KEY_CHAR_RE.sub("", cleaned.lower())
    base_title = _EDITION_TAIL_RE.sub("", cleaned).strip()
    base_key = _NON_KEY_CHAR_RE.sub("", base_title.lower())
    return full_key, base_key or full_key


def _fetch_aladin_easyspub_covers(
    session: requests.Session,
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """알라딘에서 이지스퍼블리싱 2D 정면 표지 매핑을 수집 (실패 시 빈 매핑 반환)."""
    exact_map: Dict[str, str] = {}
    base_map: Dict[str, str] = {}
    try:
        resp = session.get(_EASYSPUB_ALADIN_URL, timeout=REQUEST_TIMEOUT_SECONDS)
        resp.raise_for_status()
        html = resp.content.decode("utf-8", errors="replace")
        soup = BeautifulSoup(html, "html.parser")
        for box in soup.select("div.ss_book_box"):
            a = box.select_one('a.bo3[href*="wproduct.aspx?ItemId="]')
            if a is None:
                continue
            title = _clean_text(a.get_text(" ", strip=True))
            if not title or is_excluded(title):
                continue
            img_el = box.select_one("img.front_cover[src]") or box.select_one(".cover_area img[src]")
            cover_url = _upgrade_aladin_cover(
                _normalize_cover_url(
                    img_el.get("src", "") if img_el else "",
                    "https://www.aladin.co.kr/",
                )
            )
            if not cover_url:
                continue
            full_key, base_key = _easyspub_title_keys(title)
            if full_key and full_key not in exact_map:
                exact_map[full_key] = cover_url
            if base_key and base_key not in base_map:
                base_map[base_key] = cover_url
    except Exception as exc:
        logger.warning("알라딘 이지스퍼블리싱 2D 표지 조회 실패(공식 표지로 대체): %s", exc)
        return {}, {}
    return exact_map, base_map


def _normalize_cover_url(raw_url: str, base_url: str = "") -> str:
    """표지 이미지 URL을 직접 접근 가능한 정규화된 HTTPS/ASCII URL로 변환."""
    raw = html.unescape(raw_url or "").strip()
    if not raw or raw.startswith("data:"):
        return ""
    if raw.startswith("//"):
        raw = f"https:{raw}"
    # 한빛 Next.js 이미지 프록시(/_next/image?url=...)는 원본 CDN URL로 언래핑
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


def _matches_keyword(text_lower: str, keyword: str) -> bool:
    """짧은 영문 키워드 및 충돌 가능한 한글 키워드는 정규식 경계로 오탐을 방지."""
    pattern = _KEYWORD_PATTERNS.get(keyword)
    if pattern is not None:
        return pattern.search(text_lower) is not None
    return keyword in text_lower


def is_excluded(title: str, extra_text: str = "") -> bool:
    """제목 및 부가 메타데이터(RSS 카테고리/태그 등)가 제외 키워드에 해당하는지 검사."""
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

    @property
    def key(self) -> str:
        """중복 제거용 정규화 키."""
        if self.url:
            return self.url.strip().rstrip("/")
        norm_title = re.sub(r"\s+", " ", self.title).strip().lower()
        return f"{self.publisher}:{norm_title}"


@dataclass(frozen=True)
class PublisherResult:
    publisher: str
    books: List[BookItem]
    raw_count: int
    excluded_count: int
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


def fetch_rss(pub: PublisherFeed, session: requests.Session) -> List[BookItem]:
    resp = session.get(pub.url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)

    if feed.bozo and not feed.entries:
        raise ValueError(f"RSS 파싱 오류: {feed.bozo_exception}")

    items: List[BookItem] = []
    for entry in feed.entries[:MAX_BOOKS_PER_PUBLISHER]:
        title = _clean_text(entry.get("title", ""))
        link = _normalize_url(entry.get("link", ""))
        published = _clean_text(entry.get("published", ""))
        tags = tuple(
            _clean_text(tag.get("term", ""))
            for tag in entry.get("tags", [])
            if tag.get("term")
        )
        raw_html = entry.get("summary", "") or ""
        if not raw_html:
            contents = entry.get("content") or []
            if contents and isinstance(contents[0], dict):
                raw_html = contents[0].get("value", "") or ""
        img_match = _HTML_IMG_SRC_RE.search(raw_html)
        cover_url = _normalize_cover_url(img_match.group(1), link) if img_match else ""
        if not title or not link:
            continue
        items.append(
            BookItem(
                publisher=pub.name,
                title=title,
                url=link,
                color=pub.color,
                published=published,
                tags=tags,
                cover_url=cover_url,
            )
        )
    return items


def fetch_hanbit(pub: PublisherFeed, session: requests.Session) -> List[BookItem]:
    resp = session.get(pub.url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    # nginx가 charset 헤더를 생략해 requests가 ISO-8859-1로 오인하는 문제 방지
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    items: List[BookItem] = []
    seen_urls = set()

    for a in soup.select('a[href^="/books/"][href*="?code="]'):
        href = a.get("href", "")
        full_url = _normalize_url(urljoin(pub.url, href))
        title_el = a.select_one("h4")
        if title_el is not None:
            title = _clean_text(title_el.get_text(" ", strip=True))
        else:
            img = a.select_one("img[alt]")
            title = _clean_text(img.get("alt", "") if img else "")
        img_el = a.select_one("img[src]")
        cover_url = _normalize_cover_url(img_el.get("src", "") if img_el else "", pub.url)
        if not title or len(title) < 2 or not full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        items.append(
            BookItem(
                publisher=pub.name,
                title=title,
                url=full_url,
                color=pub.color,
                cover_url=cover_url,
            )
        )
        if len(items) >= MAX_BOOKS_PER_PUBLISHER:
            break
    return items


def fetch_gilbut(pub: PublisherFeed, session: requests.Session) -> List[BookItem]:
    resp = session.get(pub.url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    # nginx가 charset 헤더를 생략해 requests가 ISO-8859-1로 오인하는 문제 방지
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    items: List[BookItem] = []
    seen_urls = set()

    cards = soup.select("li.list_el")
    if cards:
        pairs = []
        for card in cards:
            a = card.select_one('.info a[href*="/book/view?bookcode="]')
            if a is not None:
                img_el = card.select_one(".book img[src]")
                pairs.append((a, img_el.get("src", "") if img_el else ""))
    else:
        pairs = [
            (a, "")
            for a in soup.select('.info a[href*="/book/view?bookcode="]')
        ]

    for a, raw_cover in pairs:
        href = a.get("href", "")
        full_url = _normalize_url(urljoin("https://www.gilbut.co.kr/", href))
        title_el = a.select_one("span.title")
        title = _clean_text(title_el.get_text(" ", strip=True) if title_el else "")
        detail_el = a.select_one("span.detail")
        detail_text = detail_el.get_text(" ", strip=True) if detail_el else ""
        date_match = _DATE_RE.search(detail_text)
        published = date_match.group(0) if date_match else ""
        cover_url = _normalize_cover_url(raw_cover, "https://www.gilbut.co.kr/")

        if not title or len(title) < 2 or not full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        items.append(
            BookItem(
                publisher=pub.name,
                title=title,
                url=full_url,
                color=pub.color,
                published=published,
                cover_url=cover_url,
            )
        )
        if len(items) >= MAX_BOOKS_PER_PUBLISHER:
            break
    return items


def fetch_wikibook(pub: PublisherFeed, session: requests.Session) -> List[BookItem]:
    resp = session.get(pub.url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    # nginx가 charset 헤더를 생략해 requests가 ISO-8859-1로 오인하는 문제 방지
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    items: List[BookItem] = []
    seen_urls = set()

    for card in soup.select("article.wb-book-card"):
        a = card.select_one("a.wb-book-card__link[href]")
        if a is None:
            continue
        href = a.get("href", "")
        full_url = _normalize_url(urljoin(pub.url, href))
        title_el = card.select_one(".wb-book-card__title")
        title = _clean_text(title_el.get_text(" ", strip=True) if title_el else "")
        img_el = card.select_one("img.wb-cover__img[src]")
        cover_url = _normalize_cover_url(img_el.get("src", "") if img_el else "", pub.url)
        if not title or len(title) < 2 or not full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        items.append(
            BookItem(
                publisher=pub.name,
                title=title,
                url=full_url,
                color=pub.color,
                cover_url=cover_url,
            )
        )
        if len(items) >= MAX_BOOKS_PER_PUBLISHER:
            break
    return items


def fetch_aladin(pub: PublisherFeed, session: requests.Session) -> List[BookItem]:
    resp = session.get(pub.url, timeout=REQUEST_TIMEOUT_SECONDS)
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
                publisher=pub.name,
                title=title,
                url=full_url,
                color=pub.color,
                published=published,
                cover_url=cover_url,
            )
        )
        if len(items) >= MAX_BOOKS_PER_PUBLISHER:
            break
    return items


def fetch_easyspub(pub: PublisherFeed, session: requests.Session) -> List[BookItem]:
    # 공식 페이지 요청 전에 알라딘 2D 정면 표지 매핑을 조회 (실패 시 공식 표지 유지)
    exact_covers, base_covers = _fetch_aladin_easyspub_covers(session)

    resp = session.get(
        pub.url,
        timeout=REQUEST_TIMEOUT_SECONDS,
        cookies={"BrandCode": _EASYSPUB_BRAND_COOKIE},
        headers={"Referer": "https://www.easyspub.co.kr/Main/pub"},
    )
    resp.raise_for_status()
    # nginx가 charset 헤더를 생략해 requests가 ISO-8859-1로 오인하는 문제 방지
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    items: List[BookItem] = []
    seen_urls = set()

    for card in soup.select(".book_list_area li"):
        a = card.select_one("a.BtnPageView[alt]")
        if a is None:
            continue
        raw_alt = (a.get("alt") or "").strip()
        book_id = re.sub(r"^V", "", raw_alt)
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
        full_key, base_key = _easyspub_title_keys(title)
        cover_url = exact_covers.get(full_key) or base_covers.get(base_key) or cover_url

        if not title or len(title) < 2 or not full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        items.append(
            BookItem(
                publisher=pub.name,
                title=title,
                url=full_url,
                color=pub.color,
                published=published,
                cover_url=cover_url,
            )
        )
        if len(items) >= MAX_BOOKS_PER_PUBLISHER:
            break
    return items


def fetch_onlybook(pub: PublisherFeed, session: requests.Session) -> List[BookItem]:
    resp = session.get(pub.url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    # nginx가 charset 헤더를 생략해 requests가 ISO-8859-1로 오인하는 문제 방지
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    items: List[BookItem] = []
    seen_urls = set()

    for card in soup.select("div.post-item"):
        a = card.select_one("a[href]")
        if a is None:
            continue
        href = a.get("href", "")
        full_url = _normalize_url(urljoin("https://www.onlybook.co.kr/", href))
        title_el = card.select_one("span.title")
        title = _clean_text(title_el.get_text(" ", strip=True) if title_el else "")
        date_el = card.select_one("span.date")
        published = (
            re.sub(r"\s+", "", date_el.get_text(strip=True)).rstrip(".")
            if date_el
            else ""
        )
        img_el = card.select_one(".thum img[src]")
        cover_url = _normalize_cover_url(
            img_el.get("src", "") if img_el else "",
            "https://www.onlybook.co.kr/",
        )

        if not title or len(title) < 2 or not full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        items.append(
            BookItem(
                publisher=pub.name,
                title=title,
                url=full_url,
                color=pub.color,
                published=published,
                cover_url=cover_url,
            )
        )
        if len(items) >= MAX_BOOKS_PER_PUBLISHER:
            break
    return items


FETCHERS: Dict[str, Callable[[PublisherFeed, requests.Session], List[BookItem]]] = {
    "rss": fetch_rss,
    "hanbit": fetch_hanbit,
    "gilbut": fetch_gilbut,
    "wikibook": fetch_wikibook,
    "aladin": fetch_aladin,
    "easyspub": fetch_easyspub,
    "onlybook": fetch_onlybook,
}


def fetch_publisher(pub: PublisherFeed, session: requests.Session) -> PublisherResult:
    """단일 출판사를 수집하고 제외 필터를 적용해 PublisherResult 반환."""
    fetcher = FETCHERS.get(pub.kind)
    if not fetcher:
        return PublisherResult(
            publisher=pub.name,
            books=[],
            raw_count=0,
            excluded_count=0,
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
            excluded_count=0,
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
        excluded_count=excluded_count,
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
