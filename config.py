"""출판사 목록, 제외 키워드 및 실행 설정."""

from dataclasses import dataclass
from typing import Literal, Tuple
from urllib.parse import quote

PublisherKind = Literal["aladin"]


@dataclass(frozen=True)
class PublisherFeed:
    name: str
    url: str
    kind: PublisherKind
    color: int  # Discord Embed 색상 (16진수)
    aladin_publisher_id: str = ""
    category_id: str = "351"


def build_aladin_feed_url(
    aladin_publisher_id: str,
    category_id: str = "351",
    page: int = 1,
) -> str:
    """알라딘 출판사별 신간순(SortOrder=5) 검색 URL 생성."""
    base = (
        "https://www.aladin.co.kr/search/wsearchresult.aspx"
        f"?PublisherSearch={quote(aladin_publisher_id)}&BranchType=1"
    )
    if category_id:
        base += f"&CategorySearch={quote(f'{category_id},0@0')}"
    url = f"{base}&SortOrder=5"
    if page > 1:
        url += f"&page={page}"
    return url


def _aladin_feed(
    name: str,
    aladin_publisher_id: str,
    color: int,
    category_id: str = "351",
) -> PublisherFeed:
    return PublisherFeed(
        name=name,
        url=build_aladin_feed_url(aladin_publisher_id, category_id=category_id),
        kind="aladin",
        color=color,
        aladin_publisher_id=aladin_publisher_id,
        category_id=category_id,
    )


# 모니터링할 IT 출판사 피드 목록 (10개 출판사 / 11개 피드, 알라딘 컴퓨터/모바일 카테고리 통일)
PUBLISHERS: Tuple[PublisherFeed, ...] = (
    _aladin_feed("제이펍", "제이펍@33202", 0x2ECC71),
    _aladin_feed("인사이트", "인사이트@10799", 0x9B59B6),
    _aladin_feed("한빛미디어", "한빛미디어@6555", 0xE67E22),
    _aladin_feed("한빛아카데미", "한빛아카데미(교재)@80548", 0x5865F2),
    _aladin_feed("길벗", "길벗@663", 0x3498DB),
    _aladin_feed("길벗(캠퍼스)", "길벗캠퍼스@459706", 0x2980B9),
    _aladin_feed("위키북스", "위키북스@20415", 0x1ABC9C),
    _aladin_feed("프리렉", "프리렉@8202", 0xE74C3C),
    _aladin_feed("에이콘출판", "에이콘출판@7509", 0xF39C12),
    _aladin_feed("이지스퍼블리싱", "이지스퍼블리싱@48022", 0xFF6B6B),
    _aladin_feed("책만", "책만@286290", 0x16A085),
)

# IT 개발서와 무관한 항목을 제외하는 필터 키워드 (대소문자 무시, 제목 및 부가 텍스트 검사)
EXCLUDE_KEYWORDS: Tuple[str, ...] = (
    "여행",
    "자격증",
    "수험서",
    "이기적",
    "시나공",
    "기출문제",
    "컴퓨터활용능력",
    "숨은그림찾기",
    "공지",
    "이벤트",
    "증정",
    "후기",
    "오탈자",
    "정오표",
    "서평단",
    "큰글자책",
    "큰글자도서",
    "[세트]",
    "[ebook",
    "전자책",
    "전2권",
    "전3권",
)

# 수집 및 HTTP 요청 설정
MAX_BOOKS_PER_PUBLISHER = 20
REQUEST_TIMEOUT_SECONDS = 15
MAX_HTTP_RETRIES = 2
HTTP_BACKOFF_FACTOR = 0.5
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# seen_books.json에 보관할 최대 키 수
MAX_SEEN_KEYS = 500
