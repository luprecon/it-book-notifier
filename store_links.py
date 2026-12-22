"""교보문고·예스24·알라딘 도서 상품 ID 수집 및 매칭기.

유지보수 메모:
  - `books.json`에는 전체 URL 대신 컴팩트 상품 ID(`kyobo_id`, `yes24_id`, `aladin_id`)만 저장한다.
  - 일일 보강(`enrich_missing_store_links`)은 일자 기준 순환 슬라이스로 미매칭 도서를 훑고,
    서점별 연속 네트워크 오류(`_MAX_CONSECUTIVE_ERRORS`) 발생 시 해당 서점 조회를 즉시 중단한다.
  - 일요일 `--health-check`는 깨진 표지 복구 + 주간 순환 메타데이터 보완을 함께 수행한다.
"""

import argparse
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from archive import DEFAULT_ARCHIVE_PATH, load_archive, parse_published_date, save_archive
from config import USER_AGENT
from scrapers import _clean_text, _normalize_cover_url, is_excluded

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT = (6, 12)
_PAGE_DELAY_SECONDS = 0.12
_KYOBO_PAGE_DELAY_SECONDS = 0.30
_FALLBACK_DELAY_SECONDS = 0.20
_MAX_CONSECUTIVE_ERRORS = 2

STORE_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("kyobo", "kyobo_id"),
    ("yes24", "yes24_id"),
    ("aladin", "aladin_id"),
)

KYOBO_PBCM_CODES: Dict[str, str] = {
    "길벗": "PB00947",
    "에이콘출판": "PB12603",
    "위키북스": "PB22134",
    "이지스퍼블리싱": "PB26874",
    "인사이트": "PB16000",
    "제이펍": "PB25111",
    "책만": "PB39179",
    "프리렉": "PB14984",
    "한빛아카데미": "PB07976",
}

ALADIN_PUBLISHER_IDS: Dict[str, str] = {
    "길벗": "길벗@663",
    "에이콘출판": "에이콘출판@7509",
    "위키북스": "위키북스@20415",
    "이지스퍼블리싱": "이지스퍼블리싱@48022",
    "인사이트": "인사이트@10799",
    "제이펍": "제이펍@33202",
    "책만": "책만@286290",
    "프리렉": "프리렉@8202",
    "한빛미디어": "한빛미디어@6555",
    "한빛아카데미": "한빛아카데미(교재)@80548",
}

KYOBO_CATALOG_SPECS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "길벗": (("길벗", "PB00947"), ("길벗캠퍼스", "PB33062")),
}

ALADIN_CATALOG_SPECS: Dict[str, Tuple[str, ...]] = {
    "길벗": ("길벗@663", "길벗캠퍼스@459706"),
}

YES24_PUBLISHER_QUERIES: Dict[str, Tuple[str, ...]] = {
    "길벗": ("길벗", "길벗캠퍼스"),
    "인사이트": ("인사이트(insight)",),
}

PUBLISHER_ALIASES: Dict[str, Set[str]] = {
    "길벗": {"길벗", "길벗캠퍼스"},
    "에이콘출판": {"에이콘출판", "에이콘출판사", "에이콘"},
    "위키북스": {"위키북스"},
    "이지스퍼블리싱": {"이지스퍼블리싱"},
    "인사이트": {"인사이트", "인사이트(insight)"},
    "제이펍": {"제이펍"},
    "책만": {"책만"},
    "프리렉": {"프리렉"},
    "한빛미디어": {"한빛미디어"},
    "한빛아카데미": {"한빛아카데미", "한빛아카데미(교재)"},
}

_LEADING_TAG_RE = re.compile(r"^\s*\[[^\]]+\]\s*")
_LEADING_SERIES_RE = re.compile(r"^(?:[A-Za-z]+\s*Cook\s*Book|데이터\s*사이언스\s*스쿨|혼자\s*공부하는\s*시리즈)\s*[,:\-─━]?\s*", re.I)
_EDITION_TAIL_RE = re.compile(
    r"[\s\-─━—:\(\[]*(?:전면\s*개정(?:\s*\d*\s*판)?|개정\s*\d*\s*판|제?\s*\d+\s*판|\d+\s*/\s*e)\s*[\)\]]*$",
    re.I,
)
_EDITION_SIG_RE = re.compile(r"개정\s*(\d*)\s*판|(\d+)\s*판|(\d+)\s*/\s*e", re.I)
_NON_KEY_RE = re.compile(r"[^0-9a-z가-힣]+")
_TOKEN_RE = re.compile(r"[0-9a-z가-힣]{2,}")
_KYOBO_ID_RE = re.compile(r"product\.kyobobook\.co\.kr/detail/(S\d+)")
_YES24_ID_RE = re.compile(r"/product/goods/(\d+)", re.I)
_ALADIN_ID_RE = re.compile(r"ItemId=(\d+)", re.I)
_KR_YM_RE = re.compile(r"\d{4}년\s*\d{1,2}월")
_STOP_TOKENS = frozenset({
    "입문", "기초", "실전", "완벽", "가이드", "프로그래밍", "개발", "활용",
    "위한", "배우는", "만드는", "개정", "개정판", "전면", "with",
})


def _make_fast_session() -> requests.Session:
    """타임아웃/재시도 지연을 최소화한 서점 조회용 HTTP 세션."""
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    retry = Retry(total=1, connect=0, read=0, backoff_factor=0.3, status_forcelist=(502, 503, 504))
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def extract_aladin_id(url: str) -> str:
    """알라딘 URL에서 숫자 상품 ID(ItemId)를 추출."""
    m = _ALADIN_ID_RE.search(url or "")
    return m.group(1) if m else ""


def _strip_leading_tag(title: str) -> str:
    cleaned = _LEADING_TAG_RE.sub("", _clean_text(title)).strip()
    return _LEADING_SERIES_RE.sub("", cleaned).strip() or cleaned


def _edition_signature(title: str) -> str:
    m = _EDITION_SIG_RE.search(title or "")
    if not m:
        return ""
    if m.group(1) is not None:
        return f"ed{m.group(1) or 'rev'}"
    if m.group(2) is not None:
        return f"ed{m.group(2)}"
    return f"ed{m.group(3)}"


def normalize_title_parts(title: str) -> Tuple[str, str, str]:
    """(전체 정규화 키, 판수 제거 기본 키, 판수 시그니처) 반환."""
    cleaned = _strip_leading_tag(title)
    full_key = _NON_KEY_RE.sub("", cleaned.lower())
    base_title = _EDITION_TAIL_RE.sub("", cleaned).strip()
    base_key = _NON_KEY_RE.sub("", base_title.lower()) or full_key
    ed_sig = _edition_signature(cleaned)
    return full_key, base_key, ed_sig


def _base_search_title(title: str) -> str:
    cleaned = _strip_leading_tag(title)
    cleaned = re.split(r"\s*[─━—]\s*|\s+-\s+", cleaned)[0]
    cleaned = _EDITION_TAIL_RE.sub("", cleaned).strip()
    return cleaned or _strip_leading_tag(title)


def _publisher_matches(found_pub: str, target_publisher: str) -> bool:
    norm_found = _clean_text(found_pub).replace(" ", "")
    if not norm_found:
        return False
    aliases = PUBLISHER_ALIASES.get(target_publisher, {target_publisher})
    return any(norm_found == a.replace(" ", "") for a in aliases)


def _is_ebook_title(raw_title: str, badge_text: str = "") -> bool:
    head = (raw_title or "").strip().lower()
    if head.startswith("[ebook") or head.startswith("[sam") or head.startswith("[전자책"):
        return True
    badge_lower = (badge_text or "").lower()
    return "ebook" in badge_lower or "전자책" in badge_lower


@dataclass
class StoreEntry:
    title: str
    item_id: str
    published: str = ""


@dataclass
class StoreCatalog:
    exact: Dict[str, str] = field(default_factory=dict)
    base_ed: Dict[Tuple[str, str], str] = field(default_factory=dict)
    base: Dict[str, str] = field(default_factory=dict)
    editions_by_base: Dict[str, Set[str]] = field(default_factory=dict)
    items: List[Tuple[str, str, str]] = field(default_factory=list)  # (full_key, ed_sig, item_id)

    def add(self, title: str, item_id: str) -> None:
        if not title or not item_id:
            return
        full_key, base_key, ed_sig = normalize_title_parts(title)
        if not full_key:
            return
        if full_key not in self.exact:
            self.exact[full_key] = item_id
        if (base_key, ed_sig) not in self.base_ed:
            self.base_ed[(base_key, ed_sig)] = item_id
        if base_key not in self.base:
            self.base[base_key] = item_id
        self.editions_by_base.setdefault(base_key, set()).add(ed_sig)
        self.items.append((full_key, ed_sig, item_id))

    def lookup(self, title: str) -> str:
        full_key, base_key, ed_sig = normalize_title_parts(title)
        if not full_key:
            return ""
        hit = self.exact.get(full_key)
        if hit:
            return hit
        hit = self.base_ed.get((base_key, ed_sig))
        if hit:
            return hit
        if not ed_sig:
            hit = self.base.get(base_key)
            if hit:
                return hit
        # 서점 제목에 판수(2/e, 개정판 등) 표기가 생략된 단일 판본 보조 매칭
        if ed_sig and len(self.editions_by_base.get(base_key, ())) == 1:
            hit = self.base_ed.get((base_key, ""))
            if hit:
                return hit
        if len(full_key) >= 8:
            for item_key, item_ed, item_id in self.items:
                if item_ed != ed_sig:
                    continue
                if len(item_key) >= 8 and (full_key.startswith(item_key) or item_key.startswith(full_key)):
                    return item_id
        return ""


def parse_kyobo_search_html(html: str, publisher: Optional[str] = None) -> List[StoreEntry]:
    soup = BeautifulSoup(html, "html.parser")
    entries: List[StoreEntry] = []
    seen_ids: Set[str] = set()
    for item in soup.select("li.prod_item"):
        a = item.select_one("a.prod_info[href]")
        if a is None:
            continue
        m = _KYOBO_ID_RE.search(a.get("href", ""))
        if not m:
            continue
        item_id = m.group(1)
        if item_id in seen_ids:
            continue
        raw_title = _clean_text(a.get_text(" ", strip=True))
        if _is_ebook_title(raw_title):
            continue
        title = _strip_leading_tag(raw_title)
        if not title or len(title) < 2 or is_excluded(title):
            continue
        pub_el = item.select_one(".prod_publish a")
        found_pub = _clean_text(pub_el.get_text(" ", strip=True) if pub_el else "")
        if publisher and not _publisher_matches(found_pub, publisher):
            continue
        date_el = item.select_one(".prod_publish .date")
        published = _clean_text(date_el.get_text(" ", strip=True) if date_el else "")
        seen_ids.add(item_id)
        entries.append(StoreEntry(title=title, item_id=item_id, published=published))
    return entries


def parse_yes24_search_html(html: str, publisher: Optional[str] = None) -> List[StoreEntry]:
    soup = BeautifulSoup(html, "html.parser")
    entries: List[StoreEntry] = []
    seen_ids: Set[str] = set()
    for unit in soup.select("div.itemUnit"):
        a = unit.select_one("a.gd_name[href]")
        if a is None:
            continue
        m = _YES24_ID_RE.search(a.get("href", ""))
        if not m:
            continue
        item_id = m.group(1)
        if item_id in seen_ids:
            continue
        res_el = unit.select_one(".gd_res")
        badge = _clean_text(res_el.get_text(" ", strip=True) if res_el else "")
        raw_title = _clean_text(a.get_text(" ", strip=True))
        if _is_ebook_title(raw_title, badge):
            continue
        title = _strip_leading_tag(raw_title)
        if not title or len(title) < 2 or is_excluded(title):
            continue
        pub_el = unit.select_one(".info_pub a")
        found_pub = _clean_text(pub_el.get_text(" ", strip=True) if pub_el else "")
        if publisher and not _publisher_matches(found_pub, publisher):
            continue
        date_el = unit.select_one(".info_date")
        published = _clean_text(date_el.get_text(" ", strip=True) if date_el else "")
        seen_ids.add(item_id)
        entries.append(StoreEntry(title=title, item_id=item_id, published=published))
    return entries


def parse_aladin_search_html(html: str, publisher: Optional[str] = None) -> List[StoreEntry]:
    soup = BeautifulSoup(html, "html.parser")
    entries: List[StoreEntry] = []
    seen_ids: Set[str] = set()
    for box in soup.select("div.ss_book_box"):
        a = box.select_one('a.bo3[href*="wproduct.aspx?ItemId="]')
        if a is None:
            continue
        item_id = extract_aladin_id(a.get("href", ""))
        if not item_id or item_id in seen_ids:
            continue
        raw_title = _clean_text(a.get_text(" ", strip=True))
        if _is_ebook_title(raw_title):
            continue
        title = _strip_leading_tag(raw_title)
        if not title or len(title) < 2 or is_excluded(title):
            continue
        list_el = box.select_one("div.ss_book_list")
        meta = _clean_text(list_el.get_text(" ", strip=True) if list_el else "")
        if publisher:
            aliases = PUBLISHER_ALIASES.get(publisher, {publisher})
            if not any(alias in meta for alias in aliases):
                continue
        dm = _KR_YM_RE.search(meta)
        published = _clean_text(dm.group(0)) if dm else ""
        seen_ids.add(item_id)
        entries.append(StoreEntry(title=title, item_id=item_id, published=published))
    return entries


def _warmup_yes24(session: requests.Session, warmed: Set[int]) -> None:
    sid = id(session)
    if sid in warmed:
        return
    try:
        session.get("https://www.yes24.com/Main/default.aspx", timeout=_REQUEST_TIMEOUT)
    except Exception as exc:
        logger.warning("예스24 세션 워밍업 실패: %s", exc)
    warmed.add(sid)


def fetch_kyobo_catalog(
    publisher: str,
    session: requests.Session,
    min_year: int = 2022,
    max_pages: int = 12,
) -> StoreCatalog:
    catalog = StoreCatalog()
    seen_ids: Set[str] = set()
    specs = KYOBO_CATALOG_SPECS.get(
        publisher,
        ((publisher, KYOBO_PBCM_CODES.get(publisher, "")),),
    )

    for keyword, pbcm_code in specs:
        pbcm_param = f"&pbcmCode={pbcm_code}" if pbcm_code else ""
        consecutive_errors = 0
        for page in range(1, max_pages + 1):
            url = (
                "https://search.kyobobook.co.kr/search"
                f"?keyword={quote(keyword)}&gbCode=TOT&target=kyobo{pbcm_param}&ra=date&len=100&page={page}"
            )
            try:
                resp = session.get(url, timeout=_REQUEST_TIMEOUT)
                resp.raise_for_status()
                entries = parse_kyobo_search_html(resp.content.decode("utf-8", errors="replace"), publisher=publisher)
                consecutive_errors = 0
            except Exception as exc:
                consecutive_errors += 1
                logger.warning("교보문고 카탈로그 조회 실패 (%s p%d, 연속 %d회): %s", keyword, page, consecutive_errors, exc)
                if consecutive_errors >= _MAX_CONSECUTIVE_ERRORS:
                    break
                continue
            if not entries:
                break
            new_cnt = 0
            years: List[int] = []
            for entry in entries:
                if entry.item_id in seen_ids:
                    continue
                seen_ids.add(entry.item_id)
                new_cnt += 1
                catalog.add(entry.title, entry.item_id)
                _, _, y = parse_published_date(entry.published)
                if y is not None:
                    years.append(y)
            if new_cnt == 0 or (years and max(years) < min_year - 1):
                break
            time.sleep(_KYOBO_PAGE_DELAY_SECONDS)
    return catalog


def fetch_yes24_catalog(
    publisher: str,
    session: requests.Session,
    min_year: int = 2022,
    max_pages: int = 10,
    warmed: Optional[Set[int]] = None,
) -> StoreCatalog:
    if warmed is not None:
        _warmup_yes24(session, warmed)
    catalog = StoreCatalog()
    seen_ids: Set[str] = set()
    queries = YES24_PUBLISHER_QUERIES.get(publisher, (publisher,))

    for query in queries:
        consecutive_errors = 0
        for page in range(1, max_pages + 1):
            url = (
                "https://www.yes24.com/Product/Search"
                f"?domain=BOOK&query={quote(query)}&order=RECENT&size=120&page={page}"
            )
            try:
                resp = session.get(url, timeout=_REQUEST_TIMEOUT)
                resp.raise_for_status()
                entries = parse_yes24_search_html(resp.content.decode("utf-8", errors="replace"), publisher=publisher)
                consecutive_errors = 0
            except Exception as exc:
                consecutive_errors += 1
                logger.warning("예스24 카탈로그 조회 실패 (%s p%d, 연속 %d회): %s", query, page, consecutive_errors, exc)
                if consecutive_errors >= _MAX_CONSECUTIVE_ERRORS:
                    break
                continue
            if not entries:
                break
            new_cnt = 0
            years: List[int] = []
            for entry in entries:
                if entry.item_id in seen_ids:
                    continue
                seen_ids.add(entry.item_id)
                new_cnt += 1
                catalog.add(entry.title, entry.item_id)
                _, _, y = parse_published_date(entry.published)
                if y is not None:
                    years.append(y)
            if new_cnt == 0 or (years and max(years) < min_year - 1):
                break
            time.sleep(_PAGE_DELAY_SECONDS)
    return catalog


def fetch_aladin_catalog(
    publisher: str,
    session: requests.Session,
    min_year: int = 2022,
    max_pages: int = 25,
) -> StoreCatalog:
    catalog = StoreCatalog()
    pub_ids = ALADIN_CATALOG_SPECS.get(
        publisher,
        (ALADIN_PUBLISHER_IDS[publisher],) if publisher in ALADIN_PUBLISHER_IDS else (),
    )
    if not pub_ids:
        return catalog
    seen_ids: Set[str] = set()

    for pub_id in pub_ids:
        consecutive_errors = 0
        for page in range(1, max_pages + 1):
            url = (
                "https://www.aladin.co.kr/search/wsearchresult.aspx"
                f"?PublisherSearch={quote(pub_id)}&BranchType=1&SortOrder=5&page={page}"
            )
            try:
                resp = session.get(url, timeout=_REQUEST_TIMEOUT)
                resp.raise_for_status()
                entries = parse_aladin_search_html(resp.content.decode("utf-8", errors="replace"), publisher=publisher)
                consecutive_errors = 0
            except Exception as exc:
                consecutive_errors += 1
                logger.warning("알라딘 카탈로그 조회 실패 (%s p%d, 연속 %d회): %s", pub_id, page, consecutive_errors, exc)
                if consecutive_errors >= _MAX_CONSECUTIVE_ERRORS:
                    break
                continue
            if not entries:
                break
            new_cnt = 0
            years: List[int] = []
            for entry in entries:
                if entry.item_id in seen_ids:
                    continue
                seen_ids.add(entry.item_id)
                new_cnt += 1
                catalog.add(entry.title, entry.item_id)
                _, _, y = parse_published_date(entry.published)
                if y is not None:
                    years.append(y)
            if new_cnt == 0 or (years and max(years) < min_year - 1):
                break
            time.sleep(_PAGE_DELAY_SECONDS)
    return catalog


def _best_entry_match_obj(target_title: str, entries: List[StoreEntry]) -> Optional[StoreEntry]:
    if not entries:
        return None
    catalog = StoreCatalog()
    by_id: Dict[str, StoreEntry] = {}
    for entry in entries:
        catalog.add(entry.title, entry.item_id)
        by_id.setdefault(entry.item_id, entry)
    hit = catalog.lookup(target_title)
    if hit:
        return by_id.get(hit)

    target_tokens = {t for t in _TOKEN_RE.findall(_base_search_title(target_title).lower()) if t not in _STOP_TOKENS}
    if not target_tokens:
        return None
    best_entry: Optional[StoreEntry] = None
    best_score = 0.0
    for entry in entries:
        cand_tokens = {t for t in _TOKEN_RE.findall(_base_search_title(entry.title).lower()) if t not in _STOP_TOKENS}
        if not cand_tokens:
            continue
        overlap = len(target_tokens & cand_tokens)
        score = overlap / len(target_tokens)
        if overlap >= 1 and score >= 0.5 and score > best_score:
            best_score = score
            best_entry = entry
    return best_entry


def lookup_single_book_entry(
    store: str,
    publisher: str,
    title: str,
    session: requests.Session,
    warmed: Optional[Set[int]] = None,
) -> Optional[StoreEntry]:
    """단건 조회. 네트워크 오류 시 None, 미발견 시 빈 StoreEntry, 매칭 시 StoreEntry 반환."""
    query_title = _base_search_title(title)
    q = quote(f"{query_title} {publisher}".strip())
    if store == "kyobo":
        # 길벗은 길벗캠퍼스 임프린트까지 단건 조회되도록 pbcmCode 제외
        pbcm_code = "" if publisher in KYOBO_CATALOG_SPECS else KYOBO_PBCM_CODES.get(publisher, "")
        pbcm_param = f"&pbcmCode={pbcm_code}" if pbcm_code else ""
        url = f"https://search.kyobobook.co.kr/search?keyword={q}&gbCode=TOT&target=kyobo{pbcm_param}"
        parser = parse_kyobo_search_html
    elif store == "yes24":
        if warmed is not None:
            _warmup_yes24(session, warmed)
        url = f"https://www.yes24.com/Product/Search?domain=BOOK&query={q}"
        parser = parse_yes24_search_html
    elif store == "aladin":
        url = f"https://www.aladin.co.kr/search/wsearchresult.aspx?SearchTarget=Book&SearchWord={q}"
        parser = parse_aladin_search_html
    else:
        return StoreEntry(title="", item_id="")

    try:
        resp = session.get(url, timeout=_REQUEST_TIMEOUT)
        resp.raise_for_status()
        entries = parser(resp.content.decode("utf-8", errors="replace"), publisher=publisher)
    except Exception as exc:
        logger.debug("단건 조회 실패 (%s / %s / %s): %s", store, publisher, title, exc)
        return None
    matched = _best_entry_match_obj(title, entries)
    return matched if matched is not None else StoreEntry(title="", item_id="")


def lookup_single_book(
    store: str,
    publisher: str,
    title: str,
    session: requests.Session,
    warmed: Optional[Set[int]] = None,
) -> Optional[str]:
    """단건 조회. 네트워크 오류 시 None, 정상 응답이지만 미발견 시 '' 반환."""
    entry = lookup_single_book_entry(store, publisher, title, session, warmed=warmed)
    if entry is None:
        return None
    return entry.item_id


def enrich_records_bulk(
    records: List[dict],
    session: Optional[requests.Session] = None,
    min_year: int = 2022,
    fallback_limit_per_store: int = 40,
) -> Dict[str, int]:
    own_session = session is None
    sess = session or _make_fast_session()
    warmed: Set[int] = set()
    updated = 0

    try:
        # 1) 알라딘 원본 URL에서 aladin_id 즉시 추출
        for rec in records:
            if not rec.get("aladin_id") and "aladin.co.kr" in (rec.get("url") or ""):
                aid = extract_aladin_id(rec.get("url", ""))
                if aid:
                    rec["aladin_id"] = aid
                    updated += 1

        publishers = sorted({r.get("publisher", "") for r in records if r.get("publisher")})

        # 2) 출판사별 카탈로그 벌크 수집 후 ID 매칭
        for store, field_name in STORE_FIELDS:
            for pub in publishers:
                needs = [r for r in records if r.get("publisher") == pub and not r.get(field_name)]
                if not needs:
                    continue
                if store == "kyobo":
                    catalog = fetch_kyobo_catalog(pub, sess, min_year=min_year)
                elif store == "yes24":
                    catalog = fetch_yes24_catalog(pub, sess, min_year=min_year, warmed=warmed)
                else:
                    catalog = fetch_aladin_catalog(pub, sess, min_year=min_year)

                matched_pub = 0
                for rec in needs:
                    hit = catalog.lookup(rec.get("title", ""))
                    if hit:
                        rec[field_name] = hit
                        matched_pub += 1
                        updated += 1
                logger.info("[%s] %s 카탈로그 매칭: %d/%d", store, pub, matched_pub, len(needs))

            # 3) 소수 미매칭 도서 단건 보충 검색 (연속 오류 2회 시 즉시 중단)
            still_missing = [r for r in records if not r.get(field_name)]
            if still_missing and fallback_limit_per_store > 0:
                fb_used = 0
                fb_matched = 0
                consecutive_errors = 0
                for rec in still_missing:
                    if fb_used >= fallback_limit_per_store:
                        break
                    fb_used += 1
                    hit = lookup_single_book(
                        store=store,
                        publisher=rec.get("publisher", ""),
                        title=rec.get("title", ""),
                        session=sess,
                        warmed=warmed,
                    )
                    if hit is None:
                        consecutive_errors += 1
                        if consecutive_errors >= _MAX_CONSECUTIVE_ERRORS:
                            logger.warning("[%s] 연속 네트워크 오류 %d회로 단건 보충 중단.", store, consecutive_errors)
                            break
                        continue
                    consecutive_errors = 0
                    if hit:
                        rec[field_name] = hit
                        fb_matched += 1
                        updated += 1
                    time.sleep(_FALLBACK_DELAY_SECONDS)
                logger.info(
                    "[%s] 단건 보충 매칭: %d/%d (남은 미매칭 %d건)",
                    store,
                    fb_matched,
                    fb_used,
                    max(0, len(still_missing) - fb_matched),
                )

        return {
            "total": len(records),
            "kyobo": sum(1 for r in records if r.get("kyobo_id")),
            "yes24": sum(1 for r in records if r.get("yes24_id")),
            "aladin": sum(1 for r in records if r.get("aladin_id")),
            "updated": updated,
        }
    finally:
        if own_session:
            sess.close()


def _fetch_aladin_cover_by_id(aladin_id: str, session: requests.Session) -> str:
    if not aladin_id:
        return ""
    try:
        resp = session.get(
            f"https://www.aladin.co.kr/shop/wproduct.aspx?ItemId={aladin_id}",
            timeout=_REQUEST_TIMEOUT,
        )
        if resp.status_code != 200:
            return ""
        soup = BeautifulSoup(resp.content.decode("utf-8", errors="replace"), "html.parser")
        img = soup.select_one("img#CoverMainImage[src]") or soup.select_one("meta[property='og:image']")
        raw_src = img.get("src", "") if (img and img.name == "img") else (img.get("content", "") if img else "")
        return _normalize_cover_url(raw_src, "https://www.aladin.co.kr/")
    except Exception:
        return ""


def repair_broken_covers(
    records: List[dict],
    session: requests.Session,
    sample_size: int = 50,
    week_index: Optional[int] = None,
) -> int:
    """주차별 순환 샘플의 깨진 표지 URL을 HEAD 점검하고, 알라딘 ID로 자동 복구."""
    if not records or sample_size <= 0:
        return 0
    week = week_index if week_index is not None else datetime.now().isocalendar()[1]
    start = (week * sample_size) % len(records)
    sample = [records[(start + i) % len(records)] for i in range(min(sample_size, len(records)))]

    repaired = 0
    for rec in sample:
        cover_url = (rec.get("cover_url") or "").strip()
        broken = not cover_url
        if not broken:
            try:
                head = session.head(cover_url, timeout=(5, 8), allow_redirects=True)
                broken = head.status_code >= 400
            except Exception:
                broken = True
        if not broken:
            continue
        new_cover = _fetch_aladin_cover_by_id(rec.get("aladin_id", ""), session)
        if new_cover and new_cover != cover_url:
            rec["cover_url"] = new_cover
            repaired += 1
            logger.info("깨진 표지 복구: %s -> %s", rec.get("title", ""), new_cover)
    return repaired


def enrich_missing_store_links(
    path: Path = DEFAULT_ARCHIVE_PATH,
    max_books: int = 20,
) -> bool:
    """일일 실행용 경량 보강: 빈 서점 상품 ID 및 누락된 출간월을 점진 보완."""
    records = load_archive(path)
    if not records:
        return False

    candidates = [
        r
        for r in records
        if not r.get("published") or any(not r.get(field_name) for _, field_name in STORE_FIELDS)
    ]
    if not candidates:
        return False

    # 매일 같은 미매칭 상위 20권만 반복 조회하지 않도록 일자 기준 순환 슬라이스
    offset = (datetime.now().timetuple().tm_yday * max_books) % len(candidates)
    rotated = candidates[offset:] + candidates[:offset]
    targets = rotated[:max_books]

    changed = False
    warmed: Set[int] = set()
    consecutive_errors: Dict[str, int] = {}
    disabled_stores: Set[str] = set()
    with _make_fast_session() as sess:
        for rec in targets:
            pub = rec.get("publisher", "")
            title = rec.get("title", "")
            if not rec.get("aladin_id") and "aladin.co.kr" in (rec.get("url") or ""):
                aid = extract_aladin_id(rec.get("url", ""))
                if aid:
                    rec["aladin_id"] = aid
                    changed = True
            for store, field_name in STORE_FIELDS:
                if store in disabled_stores:
                    continue
                needs_id = not rec.get(field_name)
                needs_date = not rec.get("published")
                if not needs_id and not needs_date:
                    continue
                entry = lookup_single_book_entry(store, pub, title, sess, warmed=warmed)
                if entry is None:
                    err_count = consecutive_errors.get(store, 0) + 1
                    consecutive_errors[store] = err_count
                    if err_count >= _MAX_CONSECUTIVE_ERRORS:
                        logger.warning("[%s] 연속 네트워크 오류 %d회로 일일 보강 중단.", store, err_count)
                        disabled_stores.add(store)
                    continue
                consecutive_errors[store] = 0
                if entry.item_id:
                    if needs_id:
                        rec[field_name] = entry.item_id
                        changed = True
                    if needs_date and entry.published:
                        disp, sort_date, year = parse_published_date(entry.published)
                        if disp:
                            rec["published"] = disp
                            rec["sort_date"] = sort_date
                            rec["year"] = year
                            changed = True
                time.sleep(_FALLBACK_DELAY_SECONDS)

    if changed:
        save_archive(records, path=path)
        logger.info("서점 상품 ID/출간월 보강 저장 완료 (대상 %d건).", len(targets))
    return changed


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="교보문고·예스24·알라딘 상품 ID 및 자가 치유 점검")
    parser.add_argument(
        "--health-check",
        action="store_true",
        help="주간 순환 깨진 표지 복구 + 빈 상품 ID/출간월 점진 보완을 수행합니다.",
    )
    parser.add_argument(
        "--max-books",
        type=int,
        default=30,
        help="--health-check 시 메타데이터를 보완할 최대 도서 수 (기본 30).",
    )
    args = parser.parse_args()

    if args.health_check:
        records = load_archive(DEFAULT_ARCHIVE_PATH)
        if not records:
            logger.warning("아카이브가 비어 있습니다: %s", DEFAULT_ARCHIVE_PATH)
            return
        with _make_fast_session() as sess:
            repaired = repair_broken_covers(records, sess, sample_size=50)
        if repaired:
            save_archive(records, path=DEFAULT_ARCHIVE_PATH)
        enriched = enrich_missing_store_links(DEFAULT_ARCHIVE_PATH, max_books=args.max_books)
        print(f"HEALTH_CHECK repaired_covers={repaired} metadata_updated={enriched}")
        return

    records = load_archive(DEFAULT_ARCHIVE_PATH)
    if not records:
        logger.warning("아카이브가 비어 있습니다: %s", DEFAULT_ARCHIVE_PATH)
        return
    stats = enrich_records_bulk(records)
    save_archive(records, path=DEFAULT_ARCHIVE_PATH)
    total = stats["total"]
    print(
        f"DONE total={total} "
        f"kyobo={stats['kyobo']} ({stats['kyobo']/total*100:.1f}%) "
        f"yes24={stats['yes24']} ({stats['yes24']/total*100:.1f}%) "
        f"aladin={stats['aladin']} ({stats['aladin']/total*100:.1f}%) "
        f"updated={stats['updated']}"
    )


if __name__ == "__main__":
    main()
