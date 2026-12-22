"""출판사 목록, 제외 키워드 및 실행 설정."""

from dataclasses import dataclass
from typing import Literal, Tuple

PublisherKind = Literal["rss", "hanbit", "gilbut", "wikibook", "aladin", "easyspub", "onlybook"]


@dataclass(frozen=True)
class PublisherFeed:
    name: str
    url: str
    kind: PublisherKind
    color: int  # Discord Embed 색상 (16진수)


# 모니터링할 IT 출판사 피드 목록 (10개 출판사 / 11개 피드)
PUBLISHERS: Tuple[PublisherFeed, ...] = (
    PublisherFeed(
        name="제이펍",
        url=(
            "https://www.aladin.co.kr/search/wsearchresult.aspx"
            "?PublisherSearch=%EC%A0%9C%EC%9D%B4%ED%8E%8D@33202"
            "&BranchType=1&CategorySearch=351,0@0&SortOrder=5"
        ),
        kind="aladin",
        color=0x2ECC71,
    ),
    PublisherFeed(
        name="인사이트",
        url=(
            "https://www.aladin.co.kr/search/wsearchresult.aspx"
            "?PublisherSearch=%EC%9D%B8%EC%82%AC%EC%9D%B4%ED%8A%B8@10799"
            "&BranchType=1&CategorySearch=351,0@0&SortOrder=5"
        ),
        kind="aladin",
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
        name="길벗(IT대학교재)",
        url=(
            "https://www.gilbut.co.kr/search/search_book_list_result"
            "?code=041000000&list_size=20&order=date&descending=true&page=1"
        ),
        kind="gilbut",
        color=0x2980B9,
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
        url=(
            "https://www.aladin.co.kr/search/wsearchresult.aspx"
            "?PublisherSearch=%EC%97%90%EC%9D%B4%EC%BD%98%EC%B6%9C%ED%8C%90@7509"
            "&BranchType=1&CategorySearch=351,0@0&SortOrder=5"
        ),
        kind="aladin",
        color=0xF39C12,
    ),
    PublisherFeed(
        name="이지스퍼블리싱",
        url="https://www.easyspub.co.kr/20_Menu/BookList/PUB",
        kind="easyspub",
        color=0xFF6B6B,
    ),
    PublisherFeed(
        name="책만",
        url="https://www.onlybook.co.kr/category/%2B%20%ED%8E%B4%EB%82%B8%20%EC%B1%85",
        kind="onlybook",
        color=0x16A085,
    ),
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
