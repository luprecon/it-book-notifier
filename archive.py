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
    if not primary.get("sub_tag") and secondary.get("sub_tag"):
        primary["sub_tag"] = secondary["sub_tag"]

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
        raw_sub = (raw.get("sub_tag") or "").strip()
        if raw_sub:
            rec["sub_tag"] = raw_sub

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
    "인공지능",
    "프로그래밍",
    "컴퓨터공학",
    "웹 · 모바일",
    "데이터 · DB",
    "인프라 · 보안",
    "오피스 · 활용",
    "디자인 · 영상",
    "기타 · 교양",
)

SUBTAG_ORDER: Dict[str, Tuple[str, ...]] = {
    "인공지능": (
        "LLM · 생성형 AI",
        "AI 에이전트 · RAG",
        "AI 코딩",
        "딥러닝",
        "머신러닝 · MLOps",
        "AI 활용 · 교양",
    ),
    "프로그래밍": (
        "Python",
        "Java",
        "C# · .NET",
        "C · C++",
        "Rust",
        "기타 언어",
        "개발 입문 · 방법론",
    ),
    "컴퓨터공학": (
        "컴퓨터공학 개론",
        "컴퓨터 구조",
        "운영체제",
        "자료구조 · 알고리즘",
        "소프트웨어 아키텍처",
        "소프트웨어 공학",
        "개발 문화 · 커리어",
    ),
    "웹 · 모바일": (
        "프론트엔드 · 웹",
        "백엔드",
        "안드로이드",
        "iOS · 크로스플랫폼",
        "게임 개발",
    ),
    "데이터 · DB": (
        "데이터베이스 · SQL",
        "데이터 분석 · 통계",
        "데이터 자격증",
    ),
    "인프라 · 보안": (
        "리눅스 · 서버",
        "네트워크",
        "클라우드 · DevOps",
        "보안 · 해킹",
    ),
    "오피스 · 활용": (
        "엑셀 · 오피스",
        "PC · 맥 · 모바일 활용",
        "자격증 · 사무자동화",
    ),
    "디자인 · 영상": (
        "UI/UX · 피그마",
        "그래픽 · 포토샵",
        "영상 · 3D · CAD",
    ),
    "기타 · 교양": (
        "수학 · 과학",
        "전자 · 하드웨어",
        "IT 비즈니스 · 교양",
    ),
}

# 알라딘 공식 주제 분류(#ulCategory) 경로 → 9개 대분류 그룹 매핑 규칙 (우선순위 순)
_CATEGORY_TAG_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("인공지능", ("인공지능", "바이브코딩", "딥러닝", "머신러닝", "신경망")),
    ("데이터 · DB", ("데이터베이스", "빅데이터", "데이터 분석", "데이터분석", "데이터 과학", "데이터자격", "통계")),
    (
        "인프라 · 보안",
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
        "웹 · 모바일",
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
        "디자인 · 영상",
        ("그래픽/멀티미디어", "그래픽 일반", "디자인/공예", "포토샵", "일러스트", "영상", "CAD", "3D", "디지털 카메라"),
    ),
    (
        "오피스 · 활용",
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
        "컴퓨터공학",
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

# 상위 경로("PC/게임/디지털 카메라" 등) 오탐 방지를 위해 마지막 리프 세그먼트가 정확히 일치할 때만 매칭할 키워드
_EXACT_LEAF_KEYWORDS: Tuple[str, ...] = ("게임", "디지털 카메라")

# 알라딘의 포괄(catch-all) 분류 경로 — 구체 분류가 함께 존재하면 Pass 1에서 건너뛰고 Pass 2 폴백으로만 사용
_GENERIC_CATCHALL_PATHS: Tuple[str, ...] = (
    "프로그래밍 기초/개발 방법론",
    "프로그래밍 언어 기타",
    "초보자를 위한 컴퓨터 책",
    "신규 자격증/자격증 기타",
)

_CLOUD_INFRA_TITLE_KEYWORDS: Tuple[str, ...] = (
    "aws",
    "도커",
    "docker",
    "쿠버네티스",
    "kubernetes",
    "테라폼",
    "devops",
    "클라우드",
)

_AI_CODING_AGENT_TITLE_KEYWORDS: Tuple[str, ...] = (
    "바이브 코딩",
    "바이브코딩",
    "클로드 코드",
    "claude code",
    "ai 에이전트",
)

_AI_STRONG_TITLE_KEYWORDS: Tuple[str, ...] = (
    "ai",
    "인공지능",
    "llm",
    "gpt",
    "클로드",
    "claude",
    "바이브",
    "에이전트",
    "생성형",
    "딥러닝",
    "머신러닝",
)


def _strip_category_prefix(raw: str) -> str:
    cat = str(raw or "").strip()
    if not cat:
        return ""
    parts = [p.strip() for p in cat.split(">")]
    return " > ".join(parts[2:]) if len(parts) >= 3 else cat


def _is_generic_catchall_path(target: str) -> bool:
    return any(generic in target for generic in _GENERIC_CATCHALL_PATHS)


def _match_category_tag(target: str) -> Optional[str]:
    leaf = target.split(">")[-1].strip()
    for tag, keywords in _CATEGORY_TAG_RULES:
        for kw in keywords:
            if kw in _EXACT_LEAF_KEYWORDS:
                if leaf == kw:
                    return tag
            elif kw == "네트워크":
                if kw in target and "네트워크 마케팅" not in target:
                    return tag
            elif kw in target:
                return tag
    return None


def map_categories_to_tags(categories: Iterable[str], max_tags: int = 1) -> List[str]:
    """알라딘 공식 분류 경로 목록을 대표 대분류 태그(기본 1개, 최대 max_tags개)로 그룹화.

    Pass 1에서는 포괄(catch-all) 경로를 건너뛰어 구체 분류를 우선 선택하고,
    Pass 1에서 아무것도 매칭되지 않은 경우에만 Pass 2에서 포괄 경로를 폴백으로 사용한다.
    """
    targets = [t for t in (_strip_category_prefix(raw) for raw in (categories or ())) if t]
    tags: List[str] = []

    for target in targets:
        if _is_generic_catchall_path(target):
            continue
        tag = _match_category_tag(target)
        if tag and tag not in tags:
            tags.append(tag)
        if len(tags) >= max_tags:
            return tags

    if not tags:
        for target in targets:
            if not _is_generic_catchall_path(target):
                continue
            tag = _match_category_tag(target)
            if tag and tag not in tags:
                tags.append(tag)
            if len(tags) >= max_tags:
                return tags

    if not tags:
        return ["기타 · 교양"]
    return tags


def _classify_programming_subtag(title_lower: str, all_c: str) -> str:
    if "파이썬" in title_lower or "python" in title_lower or "파이썬" in all_c:
        return "Python"
    if (
        ("자바" in title_lower and "자바스크립트" not in title_lower)
        or "java" in title_lower.replace("javascript", "")
        or "스프링" in title_lower
        or ("자바" in all_c and "자바스크립트" not in all_c)
    ):
        return "Java"
    if any(k in title_lower for k in ("c#", "닷넷", ".net")) or "> C#" in all_c:
        return "C# · .NET"
    if any(k in title_lower for k in ("러스트", "rust")):
        return "Rust"
    if (
        any(k in title_lower for k in ("c++", "c언어", "c 언어", "c로 ", "c 프로"))
        or "> C++" in all_c
        or all_c.endswith("> C")
        or "> C |" in all_c
    ):
        return "C · C++"
    if any(
        k in title_lower
        for k in ("go ", "go언어", "고랭", "golang", "코틀린", "kotlin", "스위프트", "타입스크립트", "자바스크립트", "스크래치", "엔트리")
    ):
        return "기타 언어"
    return "개발 입문 · 방법론"


def classify_book_topic(title: str, categories: Iterable[str]) -> Tuple[str, str]:
    """도서 제목과 알라딘 공식 분류 경로를 바탕으로 (대분류, 소분류) 단일 쌍을 반환."""
    cats = list(categories or ())
    top = map_categories_to_tags(cats, max_tags=1)[0]
    t = (title or "").lower()
    sub_paths = [p for p in (_strip_category_prefix(c) for c in cats) if p]
    all_c = " | ".join(sub_paths)
    first_is_generic = bool(sub_paths) and _is_generic_catchall_path(sub_paths[0])

    # 경계 보정: 보안·클라우드 자격증이 오피스 · 활용에 섞이는 경우 인프라 · 보안으로 재분류
    if top == "오피스 · 활용" and any(
        k in t for k in ("isms-p", "aws", "클라우드", "정보보안기사", "리눅스마스터", "네트워크관리사")
    ):
        top = "인프라 · 보안"

    # 경계 보정: 바이브 코딩·AI 코딩·AI 에이전트 제목이면서 알라딘 분류에 인공지능/바이브코딩이 함께 있으면 인공지능 우선
    if any(k in t for k in _AI_CODING_AGENT_TITLE_KEYWORDS) and (
        "인공지능" in all_c or "바이브코딩" in all_c
    ):
        top = "인공지능"

    # 경계 보정: 클라우드/인프라 핵심 키워드가 제목에 강하게 드러나고,
    # 프로그래밍 개발 입문 · 방법론으로 떨어지거나 첫 분류가 포괄 경로인 경우 인프라 · 보안으로 재분류
    if any(k in t for k in _CLOUD_INFRA_TITLE_KEYWORDS) and not any(
        k in t for k in _AI_STRONG_TITLE_KEYWORDS
    ):
        if top == "프로그래밍":
            if first_is_generic or _classify_programming_subtag(t, all_c) == "개발 입문 · 방법론":
                top = "인프라 · 보안"
        elif first_is_generic:
            top = "인프라 · 보안"

    if top == "인공지능":
        if any(k in t for k in ("바이브", "클로드 코드", "claude code", "커서", "cursor", "코파일럿", "copilot", "에이젠틱 코딩", "ai 코딩")):
            return top, "AI 코딩"
        if any(k in t for k in ("에이전트", "agent", "rag", "mcp", "랭체인", "langchain", "랭그래프", "langgraph", "llmops", "agentops")):
            return top, "AI 에이전트 · RAG"
        if any(k in t for k in ("llm", "gpt", "챗gpt", "클로드", "claude", "제미나이", "gemini", "프롬프트", "생성형", "생성 ai", "생성ai", "노트북lm", "퍼플렉시티", "미드저니", "나노바나나")):
            return top, "LLM · 생성형 AI"
        if any(k in t for k in ("딥러닝", "파이토치", "pytorch", "텐서플로", "tensorflow", "트랜스포머", "신경망", "케라스", "강화학습", "컴퓨터 비전", "비전", "자연어")):
            return top, "딥러닝"
        if any(k in t for k in ("머신러닝", "mlops", "사이킷런", "허깅페이스", "지도학습", "기계학습", "데이터 과학", "인공지능 수학")):
            return top, "머신러닝 · MLOps"
        return top, "AI 활용 · 교양"

    if top == "프로그래밍":
        return top, _classify_programming_subtag(t, all_c)

    if top == "컴퓨터공학":
        if any(k in t for k in ("운영체제", "리눅스 커널", "커널", " os")):
            return top, "운영체제"
        if any(k in t for k in ("컴퓨터 구조", "컴퓨터구조", "디지털 논리", "마이크로프로세서", "어셈블리", "cpu", "하드웨어", "아두이노", "임베디드", "컴파일러")):
            return top, "컴퓨터 구조"
        if any(k in t for k in ("자료구조", "자료 구조", "알고리즘", "코딩 테스트", "코딩테스트", "문제 풀이", "문제풀이")) or "자료구조/알고리즘" in all_c or "알고리즘" in all_c:
            return top, "자료구조 · 알고리즘"
        if any(k in t for k in ("아키텍처", "msa", "마이크로서비스", "분산 시스템", "시스템 설계", "도메인 주도", "ddd", "디자인 패턴", "객체지향", "설계")):
            return top, "소프트웨어 아키텍처"
        if any(k in t for k in ("소프트웨어 공학", "클린 코드", "클린코드", "리팩터링", "리팩토링", "테스트", "애자일", "git", "깃", "코드 리뷰", "디버깅", "품질", "유지보수", "엔지니어링")):
            return top, "소프트웨어 공학"
        if any(k in t for k in ("컴퓨터 개론", "컴퓨터과학", "컴퓨터 과학", "전산학", "컴퓨터 공학", "컴퓨터공학", "이산수학", "양자", "수학")) or "컴퓨터공학/전산학 개론" in all_c:
            return top, "컴퓨터공학 개론"
        return top, "개발 문화 · 커리어"

    if top == "웹 · 모바일":
        has_game_cat = any(
            "게임 프로그래밍" in p or p.split(">")[-1].strip() == "게임"
            for p in sub_paths
        )
        if has_game_cat or any(k in t for k in ("유니티", "unity", "언리얼", "unreal", "게임", "로블록스")):
            return top, "게임 개발"
        if any(k in t for k in ("html", "css", "웹 표준", "리액트", "react", "next", "vue", "프론트엔드", "자바스크립트", "타입스크립트", "웹디자인")):
            return top, "프론트엔드 · 웹"
        if any(k in t for k in ("안드로이드", "android", "코틀린")) or "안드로이드" in all_c:
            return top, "안드로이드"
        if any(k in t for k in ("ios", "스위프트", "swift", "플러터", "flutter", "리액트 네이티브", "모바일 앱", "1인 앱")) or "아이폰" in all_c or "모바일 프로그래밍" in all_c:
            return top, "iOS · 크로스플랫폼"
        if any(k in t for k in ("스프링", "spring", "백엔드", "node", "노드", "장고", "django", "fastapi", "express", "nest", "api", "서버", "배치", "graphql")):
            return top, "백엔드"
        return top, "프론트엔드 · 웹"

    if top == "데이터 · DB":
        if any(k in t for k in ("adsp", "sqld", "빅데이터분석기사", "자격", "준전문가")):
            return top, "데이터 자격증"
        if any(k in t for k in ("sql", "데이터베이스", "postgres", "mysql", "오라클", "oracle", "레디스", "몽고", "카프카", "db", "데이터 중심")) or "데이터베이스" in all_c:
            return top, "데이터베이스 · SQL"
        return top, "데이터 분석 · 통계"

    if top == "인프라 · 보안":
        if any(k in t for k in ("보안", "해킹", "암호", "모의해킹", "사이버", "isms-p")) or "보안" in all_c or "해킹" in all_c:
            return top, "보안 · 해킹"
        if any(k in t for k in ("클라우드", "aws", "애저", "azure", "gcp", "도커", "docker", "쿠버네티스", "kubernetes", "테라폼", "devops", "데브옵스", "인프라", "컨테이너", "ci/cd")):
            return top, "클라우드 · DevOps"
        if any(k in t for k in ("리눅스", "linux", "우분투", "유닉스", "셸", "bash", "윈도우 서버")) or "리눅스" in all_c or "유닉스" in all_c:
            return top, "리눅스 · 서버"
        return top, "네트워크"

    if top == "오피스 · 활용":
        if any(k in t for k in ("엑셀", "파워포인트", "워드", "한글", "오피스", "노션", "구글")) or "오피스" in all_c:
            return top, "엑셀 · 오피스"
        if any(k in t for k in ("자격", "기사", "기능사", "활용능력", "itq", "컴활", "사무자동화")) or "자격" in all_c or "활용능력" in all_c:
            return top, "자격증 · 사무자동화"
        return top, "PC · 맥 · 모바일 활용"

    if top == "디자인 · 영상":
        if any(k in t for k in ("피그마", "figma", "ui", "ux", "웹디자인", "디자인 시스템")):
            return top, "UI/UX · 피그마"
        if any(k in t for k in ("영상", "프리미어", "애프터", "블렌더", "3d", "cad", "캐드", "유튜브", "캡컷", "다빈치")) or any(k in all_c for k in ("CAD", "3ds", "프리미어")):
            return top, "영상 · 3D · CAD"
        return top, "그래픽 · 포토샵"

    if any(k in t for k in ("수학", "물리", "통계", "확률", "미적분", "선형대수", "과학")) or "수학" in all_c or "자연과학" in all_c:
        return top, "수학 · 과학"
    if any(k in t for k in ("전기", "전자", "회로", "반도체", "로봇", "신호", "제어", "기계", "역학")) or any(k in all_c for k in ("전기전자", "기계공학", "반도체")):
        return top, "전자 · 하드웨어"
    return top, "IT 비즈니스 · 교양"


def save_archive(records: List[dict], path: Path = DEFAULT_ARCHIVE_PATH) -> None:
    """아카이브 데이터를 원자적으로 JSON 저장."""
    payload = {
        "updated_at": datetime.now(KST).isoformat(timespec="seconds"),
        "total": len(records),
        "publishers": _publisher_order(records),
        "tags": list(TAG_ORDER),
        "subtags": {k: list(v) for k, v in SUBTAG_ORDER.items()},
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
