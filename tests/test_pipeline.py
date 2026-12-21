"""핵심 로직 단위 테스트 (표준 unittest 사용)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from config import MAX_SEEN_KEYS
from notifier import _book_to_embed, send_discord_notifications
from scrapers import BookItem, PublisherResult, _normalize_url, is_excluded
from state import load_seen_keys, save_seen_keys


class KeywordAndFilterTests(unittest.TestCase):
    def test_short_ascii_keyword_word_boundary(self) -> None:
        matched_book = BookItem(
            publisher="테스트",
            title="여기, AI 시대와 AI×제미나이 입문",
            url="https://example.com/1",
            color=0x000000,
        )
        false_positive_book = BookItem(
            publisher="테스트",
            title="Email Architecture and Main Container Design",
            url="https://example.com/2",
            color=0x000000,
        )
        self.assertIn("ai", matched_book.matched_keywords)
        self.assertNotIn("ai", false_positive_book.matched_keywords)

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


if __name__ == "__main__":
    unittest.main()
