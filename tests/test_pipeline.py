"""핵심 로직 단위 테스트 (표준 unittest 사용)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from config import MAX_SEEN_KEYS, PublisherFeed
from notifier import _book_to_embed, send_discord_notifications
from scrapers import (
    BookItem,
    PublisherResult,
    _normalize_url,
    fetch_aladin,
    fetch_easyspub,
    fetch_onlybook,
    is_excluded,
)
from state import load_seen_keys, save_seen_keys


class KeywordAndFilterTests(unittest.TestCase):
    def test_exclude_keywords_filter(self) -> None:
        excluded_cases = [
            ("리얼 후쿠오카 2027~2028 여행 가이드", ""),
            ("[스마트폰 사진 잘 찍는 법] 오탈자", ""),
            ("2027 시나공 컴퓨터활용능력 1급 실기 기출문제집", ""),
            ("내 생각부터 지키겠습니다 (편집후기)", ""),
            ("신간 출간 기념 이벤트 증정", ""),
            ("[공지] 배송 지연 안내", ""),
            ("단행본 안내", "오탈자 정보"),
        ]
        for title, tags in excluded_cases:
            with self.subTest(title=title, tags=tags):
                self.assertTrue(is_excluded(title, tags))

        allowed_cases = [
            ("AI 에이전트와 스프링 배치를 활용한 배치 엔지니어링", ""),
            ("LLM 마스터: 모델×시스템 엔지니어링", ""),
            ("데이터 중심 애플리케이션 설계 (2판)", "데이터베이스"),
            ("아빠의 바이브 코딩", "도서 소개 ai 인공지능"),
            ("제미나이는 써 봤는데.. 왜 내 업무는 그대로일까?", "출간 전 책 소식 인공지능"),
        ]
        for title, tags in allowed_cases:
            with self.subTest(title=title, tags=tags):
                self.assertFalse(is_excluded(title, tags))


class UrlNormalizationTests(unittest.TestCase):
    def test_encodes_korean_slug_without_double_encoding(self) -> None:
        raw = "https://acornpub.co.kr/product/유니티로-배우는-c-프로그래밍-8e/6568/"
        encoded = _normalize_url(raw)
        self.assertTrue(encoded.isascii())
        self.assertEqual(encoded, _normalize_url(encoded))

    def test_preserves_already_encoded_url(self) -> None:
        already = (
            "https://www.hanbit.co.kr/books/"
            "%EB%82%B4-%EC%9D%BC?code=B1287355195"
        )
        self.assertEqual(_normalize_url(already), already)


class StateTests(unittest.TestCase):
    def test_preserves_newest_first_order_and_evicts_oldest(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "seen_books.json"
            existing = [f"https://example.com/old-{i}" for i in range(MAX_SEEN_KEYS)]
            new = ["https://example.com/new-1", "https://example.com/new-2"]
            save_seen_keys(existing, new, path=state_path)
            loaded = load_seen_keys(path=state_path)
            self.assertEqual(len(loaded), MAX_SEEN_KEYS)
            self.assertEqual(loaded[0], "https://example.com/new-1")
            self.assertEqual(loaded[1], "https://example.com/new-2")
            self.assertNotIn(f"https://example.com/old-{MAX_SEEN_KEYS - 1}", loaded)
            self.assertNotIn(f"https://example.com/old-{MAX_SEEN_KEYS - 2}", loaded)
            self.assertIn("https://example.com/old-0", loaded)


class HealthcheckTests(unittest.TestCase):
    def test_warning_triggers_on_error_and_zero_raw_only(self) -> None:
        err_result = PublisherResult(
            publisher="A", books=[], raw_count=0, excluded_count=0, error="timeout"
        )
        zero_result = PublisherResult(
            publisher="B", books=[], raw_count=0, excluded_count=0
        )
        filtered_out_result = PublisherResult(
            publisher="C", books=[], raw_count=5, excluded_count=5
        )
        self.assertIsNotNone(err_result.warning)
        self.assertIn("수집 실패", err_result.warning or "")
        self.assertIsNotNone(zero_result.warning)
        self.assertIn("0건", zero_result.warning or "")
        self.assertIsNone(filtered_out_result.warning)


class NotifierTests(unittest.TestCase):
    def test_book_embed_omits_empty_description(self) -> None:
        book = BookItem(
            publisher="위키북스",
            title="데이터베이스 입문",
            url="https://example.com/db",
            color=0x1ABC9C,
        )
        embed = _book_to_embed(book)
        self.assertNotIn("description", embed)

    def test_book_embed_has_no_star_prefix_and_includes_published_date(self) -> None:
        book = BookItem(
            publisher="제이펍",
            title="AI 에이전트와 클로드 코드",
            url="https://example.com/ai-claude",
            color=0x2ECC71,
            published="2026-12-21",
        )
        embed = _book_to_embed(book)
        self.assertEqual(embed["title"], "AI 에이전트와 클로드 코드")
        self.assertEqual(embed["description"], "게시/출간일: 2026-12-21")

    def test_missing_webhook_raises_when_not_dry_run(self) -> None:
        book = BookItem(
            publisher="위키북스",
            title="AI 입문",
            url="https://example.com/ai",
            color=0x1ABC9C,
        )
        with self.assertRaises(RuntimeError):
            send_discord_notifications("", [book], dry_run=False)

    @patch("notifier.requests.post")
    def test_sends_warning_only_payload(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 204
        mock_resp.raise_for_status.return_value = None
        mock_post.return_value = mock_resp

        sent = send_discord_notifications(
            webhook_url="https://discord.example/hook",
            books=[],
            warnings=["⚠️ [위키북스] 수집 0건"],
            dry_run=False,
        )
        self.assertTrue(sent)
        mock_post.assert_called_once()
        payload = mock_post.call_args.kwargs["json"]
        self.assertIn("헬스체크 경고", payload["content"])
        self.assertEqual(len(payload["embeds"]), 1)
        self.assertIn("위키북스", payload["embeds"][0]["description"])


class NewScraperParserTests(unittest.TestCase):
    def test_fetch_easyspub_parses_card_and_sends_brand_cookie(self) -> None:
        html = """
        <div class="book_list_area"><ul>
          <li>
            <a href="#view" class="BtnPageView" alt="V928">
              <div class="brief_info">
                <p class="title">클로드로 일하는 법</p>
                <p class="book_info"><span>오정민</span> <span>2026-12-25</span></p>
              </div>
            </a>
          </li>
        </ul></div>
        """
        session = MagicMock()
        resp = MagicMock()
        resp.content = html.encode("utf-8")
        resp.raise_for_status.return_value = None
        session.get.return_value = resp

        pub = PublisherFeed(
            name="이지스퍼블리싱",
            url="https://www.easyspub.co.kr/20_Menu/BookList/PUB",
            kind="easyspub",
            color=0xFF6B6B,
        )
        items = fetch_easyspub(pub, session)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "클로드로 일하는 법")
        self.assertEqual(items[0].published, "2026-12-25")
        self.assertEqual(
            items[0].url,
            "https://www.easyspub.co.kr/20_Menu/BookView/PUB/928/PUB",
        )
        cookies = session.get.call_args.kwargs.get("cookies", {})
        self.assertIn("BrandCode", cookies)

    def test_fetch_onlybook_parses_post_item_and_date(self) -> None:
        html = """
        <div class="post-item">
          <a href="/entry/weird-ai">
            <span class="title">이상한 AI, 속이는 AI, 위험한 AI</span>
            <span class="meta"><span class="date">2026. 11. 23.</span></span>
          </a>
        </div>
        """
        session = MagicMock()
        resp = MagicMock()
        resp.content = html.encode("utf-8")
        resp.raise_for_status.return_value = None
        session.get.return_value = resp

        pub = PublisherFeed(
            name="책만",
            url="https://www.onlybook.co.kr/category/%2B%20%ED%8E%B4%EB%82%B8%20%EC%B1%85",
            kind="onlybook",
            color=0x16A085,
        )
        items = fetch_onlybook(pub, session)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "이상한 AI, 속이는 AI, 위험한 AI")
        self.assertEqual(items[0].published, "2026.11.23")
        self.assertEqual(items[0].url, "https://www.onlybook.co.kr/entry/weird-ai")

    def test_fetch_aladin_parses_book_box_and_date(self) -> None:
        html = """
        <div class="ss_book_box" itemId="409238013">
          <div class="ss_book_list"><ul>
            <li><span class="tit_category">[국내도서]</span>
              <a href="https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=409238013" class="bo3">게임 데이터 분석</a>
            </li>
            <li>러셀 오번스 (지은이) | 에이콘출판 | 2026년 12월</li>
          </ul></div>
        </div>
        """
        session = MagicMock()
        resp = MagicMock()
        resp.content = html.encode("utf-8")
        resp.raise_for_status.return_value = None
        session.get.return_value = resp

        pub = PublisherFeed(
            name="에이콘출판",
            url="https://www.aladin.co.kr/search/wsearchresult.aspx?SearchTarget=Book&KeyPublisher=test&SortOrder=5",
            kind="aladin",
            color=0xF39C12,
        )
        items = fetch_aladin(pub, session)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "게임 데이터 분석")
        self.assertEqual(items[0].published, "2026년 12월")
        self.assertEqual(
            items[0].url,
            "https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=409238013",
        )


if __name__ == "__main__":
    unittest.main()
