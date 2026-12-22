"""핵심 로직 단위 테스트 (표준 unittest 사용)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from archive import merge_records, parse_published_date, update_archive
from config import MAX_SEEN_KEYS, PublisherFeed
from notifier import _book_to_embed, send_discord_notifications
from scrapers import (
    BookItem,
    PublisherResult,
    _normalize_cover_url,
    _normalize_url,
    fetch_aladin,
    fetch_easyspub,
    fetch_onlybook,
    is_excluded,
)
from state import load_seen_keys, save_seen_keys
from store_links import (
    StoreCatalog,
    StoreEntry,
    enrich_missing_store_links,
    parse_aladin_search_html,
    parse_kyobo_search_html,
    parse_yes24_search_html,
    repair_broken_covers,
)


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
            ("[큰글자책] 업무와 일상을 혁신하는 새로운 방법 노션 AI", ""),
            ("[세트] 낢이 사는 이야기 1~2 세트 - 전2권", ""),
            ("[eBook] 파이썬 입문", ""),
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
    def test_book_embed_includes_bookstore_links_and_optional_thumbnail(self) -> None:
        book = BookItem(
            publisher="위키북스",
            title="데이터베이스 입문",
            url="https://example.com/db",
            color=0x1ABC9C,
        )
        embed = _book_to_embed(book)
        self.assertIn("교보문고", embed["description"])
        self.assertIn("예스24", embed["description"])
        self.assertIn("알라딘", embed["description"])
        self.assertNotIn("thumbnail", embed)

        book_with_cover = BookItem(
            publisher="한빛미디어",
            title="클로드 입문",
            url="https://www.hanbit.co.kr/books/claude",
            color=0xE67E22,
            cover_url="https://cdn-prod.hanbit.co.kr/books/claude.jpg",
        )
        embed2 = _book_to_embed(
            book_with_cover,
            store_ids={"kyobo_id": "S0001", "yes24_id": "22222", "aladin_id": "33333"},
        )
        self.assertEqual(embed2["thumbnail"]["url"], "https://cdn-prod.hanbit.co.kr/books/claude.jpg")
        self.assertIn("https://product.kyobobook.co.kr/detail/S0001", embed2["description"])
        self.assertIn("https://www.yes24.com/Product/Goods/22222", embed2["description"])
        self.assertIn("https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=33333", embed2["description"])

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
        self.assertTrue(embed["description"].startswith("게시/출간일: 2026-12-21\n"))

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

    def test_fetch_easyspub_prefers_aladin_2d_cover_and_survives_aladin_error(self) -> None:
        aladin_html = """
        <div class="ss_book_box">
          <div class="cover_area">
            <img class="front_cover" src="https://image.aladin.co.kr/product/40931/7/cover200/k522132376_1.jpg">
          </div>
          <div class="ss_book_list"><ul>
            <li><a href="https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=4093107" class="bo3">클로드로 일하는 법</a></li>
          </ul></div>
        </div>
        """
        easys_html = """
        <div class="book_list_area"><ul>
          <li>
            <a href="#view" class="BtnPageView" alt="V928">
              <div class="img_area"><img src="/upload/BOOK/928/3d.png"></div>
              <div class="brief_info">
                <p class="title">클로드로 일하는 법</p>
                <p class="book_info"><span>오정민</span> <span>2026-12-25</span></p>
              </div>
            </a>
          </li>
        </ul></div>
        """
        pub = PublisherFeed(
            name="이지스퍼블리싱",
            url="https://www.easyspub.co.kr/20_Menu/BookList/PUB",
            kind="easyspub",
            color=0xFF6B6B,
        )

        # 알라딘 조회 성공 시 2D cover500 표지로 교체되고 공식 URL은 유지됨
        session_ok = MagicMock()
        r_aladin = MagicMock()
        r_aladin.content = aladin_html.encode("utf-8")
        r_aladin.raise_for_status.return_value = None
        r_easys = MagicMock()
        r_easys.content = easys_html.encode("utf-8")
        r_easys.raise_for_status.return_value = None
        session_ok.get.side_effect = [r_aladin, r_easys]

        items = fetch_easyspub(pub, session_ok)
        self.assertEqual(len(items), 1)
        self.assertEqual(
            items[0].url,
            "https://www.easyspub.co.kr/20_Menu/BookView/PUB/928/PUB",
        )
        self.assertEqual(
            items[0].cover_url,
            "https://image.aladin.co.kr/product/40931/7/cover500/k522132376_1.jpg",
        )

        # 알라딘 조회 실패 시에도 예외 없이 공식 표지로 폴백됨
        session_err = MagicMock()
        session_err.get.side_effect = [RuntimeError("aladin down"), r_easys]
        fallback_items = fetch_easyspub(pub, session_err)
        self.assertEqual(len(fallback_items), 1)
        self.assertEqual(
            fallback_items[0].cover_url,
            "https://www.easyspub.co.kr/upload/BOOK/928/3d.png",
        )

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


class ArchiveAndCoverTests(unittest.TestCase):
    def test_normalize_cover_url_unwraps_nextjs_proxy_and_protocol_relative(self) -> None:
        proxied = (
            "/_next/image?url=https%3A%2F%2Fcdn-prod.hanbit.co.kr%2Fbooks%2Fabc.jpg"
            "&w=828&q=100"
        )
        self.assertEqual(
            _normalize_cover_url(proxied, "https://www.hanbit.co.kr/books/it-programming"),
            "https://cdn-prod.hanbit.co.kr/books/abc.jpg",
        )
        self.assertEqual(
            _normalize_cover_url("//gimg.gilbut.co.kr/book/BN1.jpg"),
            "https://gimg.gilbut.co.kr/book/BN1.jpg",
        )
        self.assertEqual(
            _normalize_cover_url("https://i0.wp.com/freelec.co.kr/a.jpg?w=1084&#038;ssl=1"),
            "https://i0.wp.com/freelec.co.kr/a.jpg?w=1084&ssl=1",
        )
        self.assertEqual(
            _normalize_cover_url("https://image.aladin.co.kr/product/40931/7/cover200/k522132376_1.jpg"),
            "https://image.aladin.co.kr/product/40931/7/cover500/k522132376_1.jpg",
        )

    def test_parse_published_date_formats(self) -> None:
        self.assertEqual(parse_published_date("2026.12.15"), ("2026.12", "2026-12-15", 2026))
        self.assertEqual(parse_published_date("2026-09-20"), ("2026.09", "2026-09-20", 2026))
        self.assertEqual(parse_published_date("2026년 8월"), ("2026.08", "2026-08-01", 2026))
        self.assertEqual(
            parse_published_date("Wed, 9 Dec 2026 08:53:40 +0900"),
            ("2026.12", "2026-12-09", 2026),
        )
        self.assertEqual(parse_published_date("2025.04"), ("2025.04", "2025-04-01", 2025))
        self.assertEqual(parse_published_date(""), ("", "", None))

    def test_merge_records_prefers_official_url_and_filters_old_years(self) -> None:
        aladin_rec = {
            "title": "AI 엔지니어를 위한 트랜스포머",
            "publisher": "한빛미디어",
            "url": "https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=123",
            "cover_url": "https://image.aladin.co.kr/cover.jpg",
            "published": "2026.11",
            "sort_date": "2026-11-01",
            "year": 2026,
            "discovered_at": "2026-12-22",
        }
        official_rec = {
            "title": "AI 엔지니어를 위한 트랜스포머",
            "publisher": "한빛미디어",
            "url": "https://www.hanbit.co.kr/books/ai-transformer?code=B123",
            "cover_url": "",
            "published": "",
            "sort_date": "2026-12-22",
            "year": 2026,
            "discovered_at": "2026-12-22",
        }
        old_rec = {
            "title": "오래된 책",
            "publisher": "길벗",
            "url": "https://www.gilbut.co.kr/book/view?bookcode=BN0001",
            "cover_url": "",
            "published": "2021.12",
            "sort_date": "2021-12-01",
            "year": 2021,
            "discovered_at": "2026-12-22",
        }
        merged = merge_records([aladin_rec, old_rec], [official_rec], min_year=2022)
        self.assertEqual(len(merged), 1)
        self.assertIn("hanbit.co.kr", merged[0]["url"])
        self.assertEqual(merged[0]["cover_url"], "https://image.aladin.co.kr/cover.jpg")
        self.assertEqual(merged[0]["published"], "2026.11")

    def test_update_archive_skips_write_when_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            archive_path = Path(tmpdir) / "books.json"
            sample = [
                BookItem(
                    publisher="길벗",
                    title="테스트 도서",
                    url="https://www.gilbut.co.kr/book/view?bookcode=BN9999",
                    color=0x3498DB,
                    published="2026.12.01",
                    cover_url="https://gimg.gilbut.co.kr/book/BN9999.jpg",
                )
            ]
            self.assertTrue(update_archive(sample, path=archive_path, discovered_at="2026-12-22"))
            self.assertFalse(update_archive(sample, path=archive_path, discovered_at="2026-12-23"))


class StoreLinksTests(unittest.TestCase):
    def test_parse_kyobo_yes24_aladin_filters_ebooks_and_wrong_publishers(self) -> None:
        kyobo_html = """
        <ul>
          <li class="prod_item">
            <a class="prod_info" href="https://product.kyobobook.co.kr/detail/S000221889884">[국내도서] 클로드 잘하는 사람은 이렇게 AI 팀을 만듭니다</a>
            <div class="prod_publish"><a>한빛미디어</a><span class="date">2026년 11월 12일</span></div>
          </li>
          <li class="prod_item">
            <a class="prod_info" href="https://product.kyobobook.co.kr/detail/S000999999999">[eBook] 클로드 잘하는 사람은 이렇게 AI 팀을 만듭니다</a>
            <div class="prod_publish"><a>한빛미디어</a><span class="date">2026년 11월 12일</span></div>
          </li>
          <li class="prod_item">
            <a class="prod_info" href="https://product.kyobobook.co.kr/detail/S000888888888">[국내도서] 클로드 잘하는 사람은 이렇게 AI 팀을 만듭니다</a>
            <div class="prod_publish"><a>비티인사이트</a><span class="date">2026년 11월 12일</span></div>
          </li>
        </ul>
        """
        k_entries = parse_kyobo_search_html(kyobo_html, publisher="한빛미디어")
        self.assertEqual(len(k_entries), 1)
        self.assertEqual(k_entries[0].item_id, "S000221889884")

        yes24_html = """
        <div>
          <div class="itemUnit">
            <span class="gd_res">[도서]</span>
            <a class="gd_name" href="/product/goods/207034235">내 일을 아는 AI 비서, 뮤즈 & 피클</a>
            <span class="info_pub"><a>한빛미디어</a></span>
            <span class="info_date">2027년 01월</span>
          </div>
          <div class="itemUnit">
            <span class="gd_res">[eBook]</span>
            <a class="gd_name" href="/product/goods/999999999">내 일을 아는 AI 비서, 뮤즈 & 피클</a>
            <span class="info_pub"><a>한빛미디어</a></span>
            <span class="info_date">2027년 01월</span>
          </div>
        </div>
        """
        y_entries = parse_yes24_search_html(yes24_html, publisher="한빛미디어")
        self.assertEqual(len(y_entries), 1)
        self.assertEqual(y_entries[0].item_id, "207034235")

        aladin_html = """
        <div class="ss_book_box">
          <div class="ss_book_list"><ul>
            <li><a class="bo3" href="https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=409238013&amp;start=wz">게임 데이터 분석</a></li>
            <li>러셀 오번스 | 에이콘출판 | 2026년 12월</li>
          </ul></div>
        </div>
        <div class="ss_book_box">
          <div class="ss_book_list"><ul>
            <li><a class="bo3" href="https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=111111">게임 데이터 분석</a></li>
            <li>저자 | 엉뚱한출판 | 2026년 12월</li>
          </ul></div>
        </div>
        """
        a_entries = parse_aladin_search_html(aladin_html, publisher="에이콘출판")
        self.assertEqual(len(a_entries), 1)
        self.assertEqual(a_entries[0].item_id, "409238013")

    def test_store_catalog_edition_aware_lookup(self) -> None:
        cat = StoreCatalog()
        cat.add("데이터 중심 애플리케이션 설계 (2판)", "ED2")
        cat.add("데이터 중심 애플리케이션 설계", "ED1")
        self.assertEqual(cat.lookup("데이터 중심 애플리케이션 설계"), "ED1")
        self.assertEqual(cat.lookup("데이터 중심 애플리케이션 설계 - 개정 2판"), "ED2")

        # 단일 판본만 있을 때는 판수 표기(2/e 등) 생략 제목도 매칭
        cat.add("데이터 마이닝 개념과 기법", "DM1")
        self.assertEqual(cat.lookup("데이터 마이닝 개념과 기법 4/e"), "DM1")

        # BIZ CookBook 등 임의 영문 CookBook 시리즈 접두사 제거
        cat.add("혁신과 가치 창출을 위한 운영관리", "OPS1")
        self.assertEqual(cat.lookup("BIZ CookBook, 혁신과 가치 창출을 위한 운영관리"), "OPS1")

    def test_imprint_and_publisher_aliases(self) -> None:
        yes24_html = """
        <div class="itemUnit">
          <span class="gd_res">[도서]</span>
          <a class="gd_name" href="/product/goods/123456">클린 코드</a>
          <span class="info_pub"><a>인사이트(insight)</a></span>
          <span class="info_date">2026년 03월</span>
        </div>
        """
        y_entries = parse_yes24_search_html(yes24_html, publisher="인사이트")
        self.assertEqual(len(y_entries), 1)
        self.assertEqual(y_entries[0].item_id, "123456")

        kyobo_html = """
        <ul><li class="prod_item">
          <a class="prod_info" href="https://product.kyobobook.co.kr/detail/S000222111000">[국내도서] 피지컬 AI</a>
          <div class="prod_publish"><a>길벗캠퍼스</a><span class="date">2026년 12월 15일</span></div>
        </li></ul>
        """
        k_entries = parse_kyobo_search_html(kyobo_html, publisher="길벗")
        self.assertEqual(len(k_entries), 1)
        self.assertEqual(k_entries[0].item_id, "S000222111000")

    def test_merge_records_preserves_direct_store_ids(self) -> None:
        existing = [
            {
                "title": "파이썬 입문",
                "publisher": "한빛미디어",
                "url": "https://www.hanbit.co.kr/books/py",
                "cover_url": "https://cdn.example/py.jpg",
                "published": "2026.10",
                "sort_date": "2026-10-01",
                "year": 2026,
                "discovered_at": "2026-12-22",
                "kyobo_id": "S0001",
                "yes24_id": "12345",
                "aladin_id": "67890",
            }
        ]
        incoming = [
            {
                "title": "파이썬 입문",
                "publisher": "한빛미디어",
                "url": "https://www.hanbit.co.kr/books/py",
                "cover_url": "https://cdn.example/py.jpg",
                "published": "2026.10",
                "sort_date": "2026-10-01",
                "year": 2026,
                "discovered_at": "2026-12-23",
            }
        ]
        merged = merge_records(existing, incoming, min_year=2022)
        self.assertEqual(merged[0]["kyobo_id"], "S0001")
        self.assertEqual(merged[0]["yes24_id"], "12345")
        self.assertEqual(merged[0]["aladin_id"], "67890")

    def test_repair_broken_covers_replaces_404_via_aladin_id(self) -> None:
        records = [
            {
                "title": "테스트 책",
                "publisher": "책만",
                "url": "https://www.onlybook.co.kr/entry/test",
                "cover_url": "https://broken.example/404.jpg",
                "aladin_id": "4093107",
            }
        ]
        sess = MagicMock()
        head_resp = MagicMock()
        head_resp.status_code = 404
        sess.head.return_value = head_resp

        get_resp = MagicMock()
        get_resp.status_code = 200
        get_resp.content = (
            '<img id="CoverMainImage" src="https://image.aladin.co.kr/product/40931/7/cover200/k1.jpg">'
        ).encode("utf-8")
        sess.get.return_value = get_resp

        repaired = repair_broken_covers(records, sess, sample_size=1, week_index=0)
        self.assertEqual(repaired, 1)
        self.assertEqual(
            records[0]["cover_url"],
            "https://image.aladin.co.kr/product/40931/7/cover500/k1.jpg",
        )

    @patch("store_links.lookup_single_book_entry")
    @patch("store_links.save_archive")
    @patch("store_links.load_archive")
    def test_enrich_missing_store_links_fills_missing_published_date(
        self,
        mock_load: MagicMock,
        mock_save: MagicMock,
        mock_lookup: MagicMock,
    ) -> None:
        mock_load.return_value = [
            {
                "title": "출간일 없는 책",
                "publisher": "위키북스",
                "url": "https://wikibook.co.kr/test",
                "cover_url": "https://wikibook.co.kr/c.jpg",
                "published": "",
                "sort_date": "2026-12-22",
                "year": 2026,
                "kyobo_id": "S0001",
                "yes24_id": "22222",
                "aladin_id": "",
            }
        ]
        mock_lookup.return_value = StoreEntry(
            title="출간일 없는 책",
            item_id="33333",
            publisher="위키북스",
            published="2026년 08월",
        )
        changed = enrich_missing_store_links(max_books=5)
        self.assertTrue(changed)
        saved_records = mock_save.call_args.args[0]
        self.assertEqual(saved_records[0]["aladin_id"], "33333")
        self.assertEqual(saved_records[0]["published"], "2026.08")
        self.assertEqual(saved_records[0]["sort_date"], "2026-08-01")
        mock_save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
