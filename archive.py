"""아카이브 JSON 저장소 (`docs/data/books.json`) 관리 및 날짜 정규화.

유지보수 메모:
  - 동일 도서 병합 시 `aladin_id`를 우선 키로 사용하고, 서점 ID와 더 이른 `discovered_at`을 보존한다.
  - `year` 값은 상세 정보 지연 로드 경로(`docs/data/details/{year}.json`)와 직접 결합되어 있으므로,
    출간 연도를 바꿀 때는 해당 상세 항목도 같은 연도 파일로 함께 이동해야 한다.
  - 일부 기존 레코드는 구버전 공홈 `url`을 그대로 유지하지만 모든 레코드가 `aladin_id`를 보유한다.
"""

import hashlib
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from scrapers import BookItem, canonical_aladin_url, extract_aladin_item_id

logger = logging.getLogger(__name__)

DEFAULT_ARCHIVE_PATH = Path(__file__).resolve().parent / "docs" / "data" / "books.json"
KST = timezone(timedelta(hours=9))

PUBLISHER_ORDER: Tuple[str, ...] = (
    "제이펍",
    "인사이트",
    "한빛미디어",
    "한빛아카데미",
    "길벗",
    "위키북스",
    "프리렉",
    "에이콘출판",
    "이지스퍼블리싱",
    "책만",
)

_FULL_DATE_RE = re.compile(r"(\d{4})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})")
_KR_YM_RE = re.compile(r"(\d{4})년\s*(\d{1,2})월")
_YM_RE = re.compile(r"(\d{4})[.\-/]\s*(\d{1,2})(?!\d)")
_CANON_RE = re.compile(r"[^0-9a-z가-힣]+")


def normalize_publisher(name: str) -> str:
    """길벗(캠퍼스)·길벗(IT대학교재) 등 세부 피드명을 대표 출판사명으로 통합."""
    if name.startswith("길벗"):
        return "길벗"
    return name


def canonical_title(title: str) -> str:
    """공식 페이지와 알라딘 간 제목 매칭·중복 제거용 정규화 문자열."""
    return _CANON_RE.sub("", (title or "").lower())


def detail_key_for_record(record: dict) -> str:
    """상세 JSON(docs/data/details/{year}.json) 조회·저장용 안정 키 반환."""
    aladin_id = (record.get("aladin_id") or "").strip()
    if aladin_id:
        return aladin_id
    extracted = extract_aladin_item_id(record.get("url") or "")
    if extracted:
        return extracted
    return (record.get("id") or "").strip()


def parse_published_date(raw: str) -> Tuple[str, str, Optional[int]]:
    """다양한 출간/게시일 문자열을 (표시용 YYYY.MM, 정렬용 YYYY-MM-DD, 연도)로 변환."""
    text = (raw or "").strip()
    if not text:
        return "", "", None

    m = _FULL_DATE_RE.search(text)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1990 <= year <= 2035 and 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year}.{month:02d}", f"{year}-{month:02d}-{day:02d}", year

    m = _KR_YM_RE.search(text)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1990 <= year <= 2035 and 1 <= month <= 12:
            return f"{year}.{month:02d}", f"{year}-{month:02d}-01", year

    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_kst = dt.astimezone(KST)
        return (
            f"{dt_kst.year}.{dt_kst.month:02d}",
            dt_kst.strftime("%Y-%m-%d"),
            dt_kst.year,
        )
    except (TypeError, ValueError, IndexError):
        pass

    m = _YM_RE.search(text)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1990 <= year <= 2035 and 1 <= month <= 12:
            return f"{year}.{month:02d}", f"{year}-{month:02d}-01", year

    return "", "", None


def _make_record_id(publisher: str, url: str) -> str:
    digest = hashlib.sha1(f"{publisher}|{url}".encode("utf-8")).hexdigest()[:12]
    return digest


def _is_aladin_url(url: str) -> bool:
    return "aladin.co.kr" in (url or "").lower()


def _prefer_record(current: dict, candidate: dict) -> dict:
    """동일 도서 충돌 시 알라딘 표준 URL 우선, 누락된 메타데이터와 서점 ID는 상호 보완."""
    cur_is_aladin = _is_aladin_url(current.get("url", ""))
    cand_is_aladin = _is_aladin_url(candidate.get("url", ""))

    if not cur_is_aladin and cand_is_aladin:
        primary, secondary = dict(candidate), current
    elif cur_is_aladin and not cand_is_aladin:
        primary, secondary = dict(current), candidate
    else:
        primary, secondary = dict(current), candidate

    if not primary.get("cover_url") and secondary.get("cover_url"):
        primary["cover_url"] = secondary["cover_url"]

    for field in ("kyobo_id", "yes24_id", "aladin_id"):
        if not primary.get(field) and secondary.get(field):
            primary[field] = secondary[field]

    if not primary.get("tags") and secondary.get("tags"):
        primary["tags"] = secondary["tags"]

    # 알라딘 URL이면서 aladin_id가 있으면 표준 URL 형태로 정리
    aladin_id = primary.get("aladin_id") or extract_aladin_item_id(primary.get("url", ""))
    if aladin_id:
        primary["aladin_id"] = aladin_id
        if _is_aladin_url(primary.get("url", "")):
            primary["url"] = canonical_aladin_url(aladin_id)

    # 실제 출간일이 있는 쪽이 없을 경우보다 우선
    prim_has_pub = bool(primary.get("published"))
    sec_has_pub = bool(secondary.get("published"))
    if not prim_has_pub and sec_has_pub:
        primary["published"] = secondary["published"]
        primary["sort_date"] = secondary.get("sort_date", "")
        primary["year"] = secondary.get("year")
    elif not primary.get("sort_date") and secondary.get("sort_date"):
        primary["sort_date"] = secondary["sort_date"]
        primary["year"] = secondary.get("year")

    # 더 이른 최초 발견일 보존
    d1 = primary.get("discovered_at", "")
    d2 = secondary.get("discovered_at", "")
    if d1 and d2:
        primary["discovered_at"] = min(d1, d2)
    else:
        primary["discovered_at"] = d1 or d2

    primary["publisher"] = normalize_publisher(primary.get("publisher", ""))
    primary["id"] = _make_record_id(primary["publisher"], primary.get("url", ""))
    return primary


def book_item_to_record(
    book: BookItem,
    discovered_at: str,
    fallback_year: Optional[int] = None,
) -> dict:
    """BookItem을 아카이브 JSON 레코드 딕셔너리로 변환."""
    publisher = normalize_publisher(book.publisher)
    aladin_id = (book.aladin_id or extract_aladin_item_id(book.url)).strip()
    url = canonical_aladin_url(aladin_id) if (aladin_id and _is_aladin_url(book.url)) else book.url.strip().rstrip("/")
    display_date, sort_date, year = parse_published_date(book.published)

    if not sort_date:
        if fallback_year is not None:
            sort_date = f"{fallback_year}-01-01"
            year = fallback_year
        else:
            sort_date = discovered_at
            year = int(discovered_at[:4]) if discovered_at[:4].isdigit() else None

    record = {
        "id": _make_record_id(publisher, url),
        "title": book.title.strip(),
        "publisher": publisher,
        "url": url,
        "cover_url": book.cover_url.strip(),
        "published": display_date,
        "sort_date": sort_date,
        "year": year,
        "discovered_at": discovered_at,
    }
    if aladin_id:
        record["aladin_id"] = aladin_id
    return record


def load_archive(path: Path = DEFAULT_ARCHIVE_PATH) -> List[dict]:
    """docs/data/books.json의 books 배열을 로드."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        books = data.get("books", [])
        if not isinstance(books, list):
            logger.warning("아카이브 books 형식이 올바르지 않아 빈 목록으로 시작합니다.")
            return []
        return [b for b in books if isinstance(b, dict) and b.get("url")]
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("아카이브 읽기 실패 (%s): 빈 목록으로 시작합니다.", exc)
        return []


def merge_records(
    existing: Iterable[dict],
    incoming: Iterable[dict],
    min_year: int = 2022,
) -> List[dict]:
    """URL, aladin_id, (출판사, 정규화 제목) 기준으로 중복 제거·병합 후 최신순 정렬."""
    by_url: Dict[str, dict] = {}
    url_by_aladin_id: Dict[str, str] = {}
    url_by_key: Dict[Tuple[str, str], str] = {}

    for raw in (*existing, *incoming):
        url = (raw.get("url") or "").strip().rstrip("/")
        title = (raw.get("title") or "").strip()
        publisher = normalize_publisher(raw.get("publisher") or "")
        if not url or not title or not publisher:
            continue

        aladin_id = (raw.get("aladin_id") or extract_aladin_item_id(url)).strip()
        if aladin_id and _is_aladin_url(url):
            url = canonical_aladin_url(aladin_id)

        rec = {
            "id": _make_record_id(publisher, url),
            "title": title,
            "publisher": publisher,
            "url": url,
            "cover_url": (raw.get("cover_url") or "").strip(),
            "published": (raw.get("published") or "").strip(),
            "sort_date": (raw.get("sort_date") or "").strip(),
            "year": raw.get("year"),
            "discovered_at": (raw.get("discovered_at") or "").strip(),
        }
        for field in ("kyobo_id", "yes24_id", "aladin_id"):
            val = (raw.get(field) or "").strip()
            if val:
                rec[field] = val
        if aladin_id and not rec.get("aladin_id"):
            rec["aladin_id"] = aladin_id
        raw_tags = raw.get("tags")
        if isinstance(raw_tags, list):
            clean_tags = [str(t).strip() for t in raw_tags if str(t).strip()]
            if clean_tags:
                rec["tags"] = clean_tags

        ctitle = canonical_title(title)
        dedup_key = (publisher, ctitle)

        matched_url: Optional[str] = None
        if url in by_url:
            matched_url = url
        elif aladin_id and aladin_id in url_by_aladin_id:
            matched_url = url_by_aladin_id[aladin_id]
        elif ctitle and dedup_key in url_by_key:
            matched_url = url_by_key[dedup_key]

        if matched_url is not None and matched_url in by_url:
            merged = _prefer_record(by_url[matched_url], rec)
            if merged["url"] != matched_url:
                del by_url[matched_url]
            by_url[merged["url"]] = merged
            if merged.get("aladin_id"):
                url_by_aladin_id[merged["aladin_id"]] = merged["url"]
            if ctitle:
                url_by_key[dedup_key] = merged["url"]
            merged_ctitle = canonical_title(merged.get("title", ""))
            if merged_ctitle:
                url_by_key[(merged["publisher"], merged_ctitle)] = merged["url"]
        else:
            by_url[url] = rec
            if aladin_id:
                url_by_aladin_id[aladin_id] = url
            if ctitle:
                url_by_key[dedup_key] = url

    filtered: List[dict] = []
    for rec in by_url.values():
        year = rec.get("year")
        if isinstance(year, int) and year < min_year:
            continue
        filtered.append(rec)

    filtered.sort(
        key=lambda r: (
            r.get("sort_date", ""),
            r.get("discovered_at", ""),
            r.get("title", ""),
        ),
        reverse=True,
    )
    return filtered


def _publisher_order(records: Iterable[dict]) -> List[str]:
    present = {r.get("publisher", "") for r in records if r.get("publisher")}
    ordered = [p for p in PUBLISHER_ORDER if p in present]
    extras = sorted(present - set(ordered))
    return ordered + extras


TAG_ORDER: Tuple[str, ...] = (
    "AI/머신러닝",
    "프로그래밍",
    "CS/컴퓨터공학",
    "웹/모바일",
    "데이터/DB",
    "클라우드/보안",
    "오피스/활용",
    "디자인/영상",
    "기타/교양",
)

# 알라딘 공식 주제 분류(#ulCategory) 경로 → 9개 대분류 그룹 매핑 규칙 (우선순위 순)
_CATEGORY_TAG_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("AI/머신러닝", ("인공지능", "딥러닝", "머신러닝", "신경망")),
    ("데이터/DB", ("데이터베이스", "빅데이터", "데이터 분석", "데이터분석", "데이터 과학", "데이터자격", "통계")),
    (
        "클라우드/보안",
        (
            "네트워크 보안",
            "해킹",
            "보안",
            "네트워크",
            "리눅스",
            "유닉스",
            "클라우드",
            "AWS",
            "도커",
            "쿠버네티스",
        ),
    ),
    (
        "웹/모바일",
        (
            "웹 서비스/웹 프로그래밍",
            "HTML/JavaScript",
            "웹디자인",
            "웹기획",
            "모바일 프로그래밍",
            "모바일/무선",
            "안드로이드",
            "아이폰",
            "게임 프로그래밍",
            "게임",
        ),
    ),
    (
        "디자인/영상",
        ("그래픽/멀티미디어", "그래픽 일반", "디자인/공예", "포토샵", "일러스트", "영상", "CAD", "3D", "디지털 카메라"),
    ),
    (
        "오피스/활용",
        (
            "오피스(엑셀/파워포인트)",
            "엑셀",
            "파워포인트",
            "활용능력",
            "스마트폰/태블릿",
            "초보자를 위한 컴퓨터 책",
            "매킨토시",
            "인터넷/윈도우즈",
        ),
    ),
    (
        "CS/컴퓨터공학",
        (
            "컴퓨터공학/전산학",
            "자료구조",
            "알고리즘",
            "운영체제",
            "소프트웨어 공학",
        ),
    ),
    (
        "프로그래밍",
        (
            "프로그래밍 언어",
            "프로그래밍 기초/개발 방법론",
            "프로그래밍 개발/방법론",
            "컴퓨터공학",
            "전산학",
            "초중고 소프트웨어 교육/코딩",
            "임베디드",
            "객체지향",
        ),
    ),
)


def map_categories_to_tags(categories: Iterable[str], max_tags: int = 1) -> List[str]:
    """알라딘 공식 분류 경로 목록을 대표 대분류 태그(기본 1개, 최대 max_tags개)로 그룹화."""
    tags: List[str] = []
    for raw in categories or ():
        cat = str(raw or "").strip()
        if not cat:
            continue
        # 최상위("국내도서 > 컴퓨터/모바일")를 제외한 세부 분류 구간 우선 매칭
        parts = [p.strip() for p in cat.split(">")]
        target = " > ".join(parts[2:]) if len(parts) >= 3 else cat
        for tag, keywords in _CATEGORY_TAG_RULES:
            if any(kw in target for kw in keywords):
                if tag not in tags:
                    tags.append(tag)
                break
        if len(tags) >= max_tags:
            break
    if not tags:
        return ["기타/교양"]
    return tags


def save_archive(records: List[dict], path: Path = DEFAULT_ARCHIVE_PATH) -> None:
    """아카이브 데이터를 원자적으로 JSON 저장."""
    payload = {
        "updated_at": datetime.now(KST).isoformat(timespec="seconds"),
        "total": len(records),
        "publishers": _publisher_order(records),
        "tags": list(TAG_ORDER),
        "books": records,
    }
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(serialized)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def update_archive(
    books: Iterable[BookItem],
    path: Path = DEFAULT_ARCHIVE_PATH,
    min_year: int = 2022,
    discovered_at: Optional[str] = None,
) -> bool:
    """수집된 도서를 아카이브에 병합하고, 실제 변경이 있을 때만 저장해 True 반환."""
    today = discovered_at or datetime.now(KST).strftime("%Y-%m-%d")
    existing = load_archive(path)
    incoming = [book_item_to_record(b, today) for b in books]
    merged = merge_records(existing, incoming, min_year=min_year)

    if merged == existing:
        logger.info("아카이브 변경 없음 (%d건 유지).", len(existing))
        return False

    save_archive(merged, path=path)
    logger.info("아카이브 업데이트 완료: %d건 -> %d건 (%s)", len(existing), len(merged), path)
    return True
