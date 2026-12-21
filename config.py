"""출판사 목록, 관심/제외 키워드 및 실행 설정."""

from dataclasses import dataclass
from typing import Literal, Tuple

PublisherKind = Literal["rss", "hanbit", "gilbut", "wikibook", "acorn"]


@dataclass(frozen=True)
class PublisherFeed:
    name: str
    url: str
    kind: PublisherKind
    color: int  # Discord Embed 색상 (16진수)


# 모니터링할 IT 출판사 목록 (8개)
PUBLISHERS: Tuple[PublisherFeed, ...] = (
    PublisherFeed(
        name="제이펍",
        url="https://jpub.tistory.com/rss",
        kind="rss",
        color=0x2ECC71,
    ),
    PublisherFeed(
        name="인사이트",
        url="https://blog.insightbook.co.kr/feed/",
        kind="rss",
        color=0x9B59B6,
    ),
    PublisherFeed(
        name="한빛미디어",
        url="https://www.hanbit.co.kr/books/it-programming",
        kind="hanbit",
        color=0xE67E22,
    ),
    PublisherFeed(
        name="한빛아카데미",
        url="https://www.hanbit.co.kr/books/textbooks",
        kind="hanbit",
        color=0x5865F2,
    ),
    PublisherFeed(
        name="길벗",
        url=(
            "https://www.gilbut.co.kr/search/search_book_list_result"
            "?code=003000000&list_size=20&order=date&descending=true&page=1"
        ),
        kind="gilbut",
        color=0x3498DB,
    ),
    PublisherFeed(
        name="위키북스",
        url="https://wikibook.co.kr/list/?filter=new",
        kind="wikibook",
        color=0x1ABC9C,
    ),
    PublisherFeed(
        name="프리렉",
        url="https://freelec.co.kr/book/feed/",
        kind="rss",
        color=0xE74C3C,
    ),
    PublisherFeed(
        name="에이콘출판",
        url="https://acornpub.co.kr/product/list.html?cate_no=24",
        kind="acorn",
        color=0xF39C12,
    ),
)

# 알림에 강조 표시(⭐)할 관심 키워드 (대소문자 무시)
HIGHLIGHT_KEYWORDS: Tuple[str, ...] = (
    "ai",
    "인공지능",
    "llm",
    "rag",
    "에이전트",
    "agent",
    "fastapi",
    "파이썬",
    "python",
    "트랜스포머",
    "파인튜닝",
    "클로드",
    "하네스",
    "mcp",
    "소프트웨어",
    "아키텍처",
    "설계",
    "리팩터링",
    "테스트",
    "엔지니어링",
    "mlops",
    "llmops",
)

# IT 개발서와 무관한 항목을 제외하는 필터 키워드 (대소문자 무시, 제목 및 RSS 태그 검사)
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
