"""핵심 로직 단위 테스트 (표준 unittest 사용)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from archive import (
    SUBTAG_ORDER,
    TAG_ORDER,
    classify_book_topic,
    detail_key_for_record,
    load_tag_overrides,
    map_categories_to_tags,
    merge_records,
    parse_published_date,
    update_archive,
)
from book_details import (
    _parse_aladin_contents_fragment,
    enrich_missing_details,
    fetch_book_detail,
    load_year_details,
    parse_aladin_detail_html,
    save_year_details,
    sync_archive_tags,
)
from config import MAX_SEEN_KEYS, PUBLISHERS, PublisherFeed, build_aladin_feed_url
from notifier import _book_to_embed, send_discord_notifications
from scrapers import (
    BookItem,
    PublisherResult,
    _normalize_cover_url,
    _normalize_url,
    canonical_aladin_url,
    fetch_aladin,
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

_SCHEME = "https://"


def _test_url(path: str) -> str:
    return f"{_SCHEME}example.test{path}"


def _kyobo_url(item_id: str) -> str:
    return f"{_SCHEME}product.kyobobook.co.kr/detail/{item_id}"


def _aladin_cover(size: str, name: str) -> str:
    return f"{_SCHEME}image.aladin.co.kr/product/40931/7/{size}/{name}"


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
        raw = _test_url("/product/유니티로-배우는-c-프로그래밍-8e/6568/")
        encoded = _normalize_url(raw)
        self.assertTrue(encoded.isascii())
        self.assertEqual(encoded, _normalize_url(encoded))

    def test_preserves_already_encoded_url(self) -> None:
        already = _test_url("/books/%EB%82%B4-%EC%9D%BC?code=B1287355195")
        self.assertEqual(_normalize_url(already), already)


class StateTests(unittest.TestCase):
    def test_preserves_newest_first_order_and_evicts_oldest(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "seen_books.json"
            existing = [_test_url(f"/old-{i}") for i in range(MAX_SEEN_KEYS)]
            new = [_test_url("/new-1"), _test_url("/new-2")]
            save_seen_keys(existing, new, path=state_path)
            loaded = load_seen_keys(path=state_path)
            self.assertEqual(len(loaded), MAX_SEEN_KEYS)
            self.assertEqual(loaded[0], _test_url("/new-1"))
            self.assertEqual(loaded[1], _test_url("/new-2"))
            self.assertNotIn(_test_url(f"/old-{MAX_SEEN_KEYS - 1}"), loaded)
            self.assertNotIn(_test_url(f"/old-{MAX_SEEN_KEYS - 2}"), loaded)
            self.assertIn(_test_url("/old-0"), loaded)


class HealthcheckTests(unittest.TestCase):
    def test_warning_triggers_on_error_and_zero_raw_only(self) -> None:
        err_result = PublisherResult(
            publisher="A", books=[], raw_count=0, error="timeout"
        )
        zero_result = PublisherResult(
            publisher="B", books=[], raw_count=0
        )
        filtered_out_result = PublisherResult(
            publisher="C", books=[], raw_count=5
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
            url=_test_url("/db"),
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
            url=_test_url("/claude"),
            color=0xE67E22,
            cover_url=_test_url("/claude.jpg"),
        )
        embed2 = _book_to_embed(
            book_with_cover,
            store_ids={"kyobo_id": "S0001", "yes24_id": "22222", "aladin_id": "33333"},
        )
        self.assertEqual(embed2["thumbnail"]["url"], _test_url("/claude.jpg"))
        self.assertIn("S0001", embed2["description"])
        self.assertIn("22222", embed2["description"])
        self.assertIn("33333", embed2["description"])

    def test_book_embed_has_no_star_prefix_and_includes_published_date(self) -> None:
        book = BookItem(
            publisher="제이펍",
            title="AI 에이전트와 클로드 코드",
            url=_test_url("/ai-claude"),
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
            url=_test_url("/ai"),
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
            webhook_url=_test_url("/hook"),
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


class AladinScraperAndDetailsTests(unittest.TestCase):
    def test_all_publishers_use_aladin_feed(self) -> None:
        self.assertGreaterEqual(len(PUBLISHERS), 10)
        for pub in PUBLISHERS:
            with self.subTest(publisher=pub.name):
                self.assertEqual(pub.kind, "aladin")
                self.assertIn("wsearchresult.aspx", pub.url)
                self.assertTrue(pub.aladin_publisher_id)

    def test_fetch_aladin_parses_book_box_filters_ebooks_and_normalizes_url(self) -> None:
        item_url = canonical_aladin_url("409238013")
        cover_200 = _aladin_cover("cover200", "k522132376_1.jpg")
        cover_500 = _aladin_cover("cover500", "k522132376_1.jpg")
        html = f"""
        <div class="ss_book_box" itemId="409238013">
          <div class="cover_area">
            <img class="front_cover" src="{cover_200}">
          </div>
          <div class="ss_book_list"><ul>
            <li><span class="tit_category">[국내도서]</span>
              <a href="{item_url}&amp;start=wz" class="bo3">게임 데이터 분석</a>
            </li>
            <li>러셀 오번스 (지은이) | 에이콘출판 | 2026년 12월</li>
          </ul></div>
        </div>
        <div class="ss_book_box" itemId="111111">
          <div class="ss_book_list"><ul>
            <li><span class="tit_category">[eBook]</span>
              <a href="/shop/wproduct.aspx?ItemId=111111" class="bo3">게임 데이터 분석</a>
            </li>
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
            url=build_aladin_feed_url("에이콘출판@7509"),
            kind="aladin",
            color=0xF39C12,
            aladin_publisher_id="에이콘출판@7509",
        )
        items = fetch_aladin(pub, session)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "게임 데이터 분석")
        self.assertEqual(items[0].published, "2026년 12월")
        self.assertEqual(items[0].aladin_id, "409238013")
        self.assertEqual(items[0].url, item_url)
        self.assertEqual(items[0].cover_url, cover_500)

    def test_parse_aladin_detail_html_extracts_meta_description_and_toc(self) -> None:
        html = """
        <html>
          <head>
            <meta property="books:isbn" content="9791140712345" />
            <meta property="books:release_date" content="2026-12-20" />
          </head>
          <body>
            <div class="Ere_prod_topwrap">
              <ul>
                <li class="Ere_sub2_title">
                  <a href="/search/wsearchresult.aspx?AuthorSearch=홍길동@1">홍길동</a> (지은이),
                  <a href="/search/wsearchresult.aspx?AuthorSearch=김철수@2">김철수</a> (옮긴이)
                </li>
              </ul>
              <div class="info_list">
                <ul>
                  <li>정가 32,000원</li>
                  <li><a href="/shop/wproduct.aspx?ItemId=999888777">전자책 보기</a> 24,000원</li>
                  <li>이 책의 개정판이 있습니다.</li>
                </ul>
              </div>
            </div>
            <div class="conts_info_list1">
              <ul>
                <li>420쪽 | 188*254*24mm | 980g | 9791140712345</li>
                <li>원제 : Designing Agent Systems</li>
              </ul>
            </div>
            <div class="Ere_prod_mconts_box">
              <div class="Ere_prod_mconts_LL">책소개</div>
              <div class="Ere_prod_mconts_R">
                <div id="Introduce_All">실무 예제로 배우는<br>클로드 에이전트 설계 가이드입니다.</div>
              </div>
            </div>
            <div class="Ere_prod_mconts_box">
              <div class="Ere_prod_mconts_LL">저자 및 역자 소개</div>
              <div class="Ere_prod_mconts_R">홍길동은 AI 시스템 아키텍트입니다.<br>김철수는 전문 번역가입니다.</div>
            </div>
            <div class="Ere_prod_mconts_box">
              <div class="Ere_prod_mconts_LL">목차</div>
              <div class="Ere_prod_mconts_R">
                <div id="Toc_All">1장. 시작하기<br>2장. 실전 아키텍처<br>접기</div>
              </div>
            </div>
          </body>
        </html>
        """
        detail = parse_aladin_detail_html(html, aladin_id="409238013")
        self.assertEqual(detail["aladin_id"], "409238013")
        self.assertEqual(detail["authors"], "홍길동 (지은이), 김철수 (옮긴이)")
        self.assertEqual(detail["price"], 32000)
        self.assertEqual(detail["pages"], 420)
        self.assertEqual(detail["size"], "188*254*24mm")
        self.assertEqual(detail["weight"], "980g")
        self.assertEqual(detail["original_title"], "Designing Agent Systems")
        self.assertTrue(detail["has_ebook"])
        self.assertTrue(detail["ebook_url"].endswith("ItemId=999888777"))
        self.assertEqual(detail["ebook_price"], 24000)
        self.assertIn("개정판이 있습니다", detail["edition_note"])
        self.assertEqual(detail["isbn13"], "9791140712345")
        self.assertEqual(detail["published_date"], "2026-12-20")
        self.assertEqual(detail["description"], "실무 예제로 배우는\n클로드 에이전트 설계 가이드입니다.")
        self.assertEqual(detail["author_bio"], "홍길동은 AI 시스템 아키텍트입니다.\n김철수는 전문 번역가입니다.")
        self.assertEqual(detail["toc"], "1장. 시작하기\n2장. 실전 아키텍처")

    def test_fetch_book_detail_uses_ajax_fallback_for_toc(self) -> None:
        main_html = """
        <html>
          <head><meta property="books:isbn" content="9791140712345" /></head>
          <body>
            <div class="conts_info_list1">300쪽 | 9791140712345</div>
            <div class="pContent" id="K632132075_Introduce"></div>
            <div class="pContent" id="K632132075_AuthorInfo"></div>
          </body>
        </html>
        """
        desc_html = (
            '<div class="Ere_prod_mconts_box"><div class="Ere_prod_mconts_LL">책소개</div>'
            '<div class="Ere_prod_mconts_R">상세한 책 소개 문단입니다. 이 책은 실무 개발자를 위한 핵심 패턴을 다룹니다.</div></div>'
            '<div class="Ere_prod_mconts_box"><div class="Ere_prod_mconts_LL">목차</div>'
            '<div class="Ere_prod_mconts_R">1부. 기초<br>2부. 응용</div></div>'
        )
        bio_html = (
            '<div class="Ere_prod_mconts_box"><div class="Ere_prod_mconts_LL">저자 및 역자 소개</div>'
            '<div class="Ere_prod_mconts_R">홍길동은 15년차 백엔드 엔지니어입니다.</div></div>'
        )

        r_main, r_desc, r_bio = MagicMock(), MagicMock(), MagicMock()
        r_main.content = main_html.encode("utf-8")
        r_main.raise_for_status.return_value = None
        r_desc.status_code = 200
        r_desc.content = desc_html.encode("utf-8")
        r_bio.status_code = 200
        r_bio.content = bio_html.encode("utf-8")

        session = MagicMock()
        session.get.side_effect = [r_main, r_desc, r_bio]

        detail = fetch_book_detail("409238013", session)
        self.assertIn("핵심 패턴", detail["description"])
        self.assertEqual(detail["toc"], "1부. 기초\n2부. 응용")
        self.assertIn("백엔드 엔지니어", detail["author_bio"])
        self.assertEqual(session.get.call_count, 3)

    def test_save_and_enrich_year_details(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            archive_path = tmp / "books.json"
            details_dir = tmp / "details"
            book = BookItem(
                publisher="길벗",
                title="테스트 도서",
                url=canonical_aladin_url("409238013"),
                color=0x3498DB,
                published="2026년 12월",
                aladin_id="409238013",
            )
            update_archive([book], path=archive_path, discovered_at="2026-12-22")

            with patch("book_details.fetch_book_detail") as mock_fetch:
                mock_fetch.return_value = {
                    "aladin_id": "409238013",
                    "authors": "홍길동 (지은이)",
                    "price": 28000,
                    "description": "테스트 소개",
                    "toc": "1장. 개요",
                }
                count = enrich_missing_details(
                    archive_path=archive_path,
                    details_dir=details_dir,
                    max_books=10,
                )
                self.assertEqual(count, 1)
                loaded = load_year_details("2026", details_dir=details_dir)
                self.assertEqual(loaded["409238013"]["toc"], "1장. 개요")

                count_again = enrich_missing_details(
                    archive_path=archive_path,
                    details_dir=details_dir,
                    max_books=10,
                )
                self.assertEqual(count_again, 0)
                save_year_details("2026", loaded, details_dir=details_dir)

    def test_parse_author_bio_preserves_translator_header_and_strips_ui_noise(self) -> None:
        bio_html = """
        <div class="Ere_prod_mconts_box">
          <div class="Ere_prod_mconts_R">
            <div class="Ere_fs18">마크 러츠 (Mark Lutz) <span>(지은이)</span>
              <div class="Ere_btn_check"><a>저자파일</a></div>
              <div class="Ere_btn_check"><a>신간알림 신청</a>
                <div id="div_alarmAuthor_83079">신간알리미를 신청하시면 E-mail 또는</div>
              </div>
            </div>
            <div class="author_box">
              <div class="introduction_nopic">
                파이썬 분야의 저술가다.
                <div class="conts_info_list2"><ul>
                  <li>최근작 : &lt;러닝 파이썬 상편&gt; … 총 28종 <a>(모두보기)</a></li>
                </ul></div>
              </div>
            </div>
          </div>
          <div class="Ere_prod_mconts_R">
            <div class="Ere_fs18">박해선 <span>(옮긴이)</span>
              <div class="Ere_btn_check"><a>저자파일</a></div>
            </div>
            <div class="author_box">
              <div class="introduction">
                <div id="div_AuthorInfo_5259445_Short"><a>축약된 소개... 더보기</a></div>
                <div id="div_AuthorInfo_5259445_All"><a>수십여 권의 책을 우리말로 옮겼습니다. 접기</a></div>
                <div class="conts_info_list2"><ul>
                  <li>최근작 : &lt;혼자 공부하는 머신러닝&gt; … 총 73종 <a>(모두보기)</a></li>
                  <li>SNS : example@blog.test</li>
                </ul></div>
              </div>
            </div>
          </div>
          <div class="Ere_prod_mconts_R"><div class="Ere_line2"></div></div>
        </div>
        """
        result = _parse_aladin_contents_fragment(bio_html, section_kind="author_bio")
        self.assertIn("마크 러츠 (Mark Lutz) (지은이)", result)
        self.assertIn("박해선 (옮긴이)", result)
        self.assertIn("우리말로 옮겼습니다.", result)
        self.assertIn("SNS : example@blog.test", result)
        self.assertNotIn("축약된 소개", result)
        self.assertNotIn("접기", result)
        self.assertNotIn("더보기", result)
        self.assertNotIn("최근작", result)
        self.assertNotIn("저자파일", result)
        self.assertNotIn("신간알림", result)

    def test_parse_inline_author_bio_preserves_author_header(self) -> None:
        html = """
        <html><body>
          <div class="Ere_prod_topwrap"><ul>
            <li class="Ere_sub2_title"><a href="/search?AuthorSearch=홍길동@1">홍길동</a> (지은이)</li>
          </ul></div>
          <div class="Ere_prod_mconts_box">
            <div class="Ere_prod_mconts_LL">저자 및 역자 소개</div>
            <div class="Ere_prod_mconts_R">
              <div class="Ere_fs18">홍길동 <span>(지은이)</span>
                <div class="Ere_btn_check"><a>저자파일</a></div>
              </div>
              <div class="author_box">
                <div id="div_AuthorInfo_1_Short">요약... 더보기</div>
                <div id="div_AuthorInfo_1_All">전체 저자 소개입니다. 접기</div>
              </div>
            </div>
          </div>
        </body></html>
        """
        detail = parse_aladin_detail_html(html, aladin_id="409238013")
        self.assertIn("홍길동 (지은이)", detail["author_bio"])
        self.assertIn("전체 저자 소개입니다.", detail["author_bio"])
        self.assertNotIn("요약...", detail["author_bio"])
        self.assertNotIn("접기", detail["author_bio"])
        self.assertNotIn("저자파일", detail["author_bio"])

    def test_enrich_missing_store_links_aborts_store_on_consecutive_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            archive_path = Path(tmpdir) / "books.json"
            sample = [
                BookItem(
                    publisher="한빛미디어",
                    title=f"테스트 책 {i}",
                    url=canonical_aladin_url(str(100 + i)),
                    color=0xE67E22,
                    published="2026년 12월",
                    aladin_id=str(100 + i),
                )
                for i in range(5)
            ]
            update_archive(sample, path=archive_path, discovered_at="2026-12-22")

            with patch("store_links.lookup_single_book_entry", return_value=None) as mock_lookup:
                enrich_missing_store_links(path=archive_path, max_books=5)
                # kyobo 2회 + yes24 2회 연속 오류 후 즉시 중단되어야 함 (총 4회)
                self.assertEqual(mock_lookup.call_count, 4)

    def test_extract_edition_note_ignores_series_and_banner_noise(self) -> None:
        html = """
        <html><body>
          <div class="Ere_prod_titlewrap">무료배송 소득공제 MySQL로 배우는 데이터베이스 - 개정 2판 공유하기</div>
          <div class="Ere_prod_mconts_box">
            <div class="Ere_prod_mconts_LL">시리즈</div>
            <div class="Ere_prod_mconts_R">MySQL로 배우는 데이터베이스 - 2판 전기전자공학개론 - 개정 7판</div>
          </div>
          <div class="info_list"><ul>
            <li>최신 개정판 샘플북 증정 이벤트</li>
          </ul></div>
        </body></html>
        """
        detail = parse_aladin_detail_html(html, aladin_id="12345")
        self.assertNotIn("edition_note", detail)

    def test_extract_categories_strips_toggle_and_dedups(self) -> None:
        html = """
        <html><body>
          <ul id="ulCategory">
            <li>국내도서 &gt; 컴퓨터/모바일 &gt; 프로그래밍 언어 &gt; 파이썬 접기</li>
            <li>국내도서 &gt; 컴퓨터/모바일 &gt; 인공지능 &gt; 인공지능 일반 더보기</li>
            <li>국내도서 &gt; 컴퓨터/모바일 &gt; 프로그래밍 언어 &gt; 파이썬</li>
          </ul>
        </body></html>
        """
        detail = parse_aladin_detail_html(html, aladin_id="410456932")
        self.assertEqual(
            detail["categories"],
            [
                "국내도서 > 컴퓨터/모바일 > 프로그래밍 언어 > 파이썬",
                "국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반",
            ],
        )


class ArchiveAndCoverTests(unittest.TestCase):
    def test_normalize_cover_url_unwraps_nextjs_proxy_and_protocol_relative(self) -> None:
        proxied = "/_next/image?url=https%3A%2F%2Fexample.test%2Fbooks%2Fabc.jpg&w=828&q=100"
        self.assertEqual(
            _normalize_cover_url(proxied, _test_url("/books")),
            _test_url("/books/abc.jpg"),
        )
        self.assertEqual(
            _normalize_cover_url("//example.test/book/BN1.jpg"),
            _test_url("/book/BN1.jpg"),
        )
        self.assertEqual(
            _normalize_cover_url(_test_url("/a.jpg?w=1084&#038;ssl=1")),
            _test_url("/a.jpg?w=1084&ssl=1"),
        )
        self.assertEqual(
            _normalize_cover_url(_aladin_cover("cover200", "k522132376_1.jpg")),
            _aladin_cover("cover500", "k522132376_1.jpg"),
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

    def test_merge_records_prefers_aladin_url_dedups_by_aladin_id_and_filters_old_years(self) -> None:
        official_rec = {
            "title": "AI 엔지니어를 위한 트랜스포머",
            "publisher": "한빛미디어",
            "url": _test_url("/books/ai-transformer?code=B123"),
            "cover_url": "",
            "published": "",
            "sort_date": "2026-12-22",
            "year": 2026,
            "discovered_at": "2026-12-20",
            "kyobo_id": "S00099",
            "yes24_id": "88888",
            "aladin_id": "123",
        }
        aladin_rec = {
            "title": "AI 엔지니어를 위한 트랜스포머 (개정판)",
            "publisher": "한빛미디어",
            "url": canonical_aladin_url("123"),
            "cover_url": _test_url("/cover.jpg"),
            "published": "2026.11",
            "sort_date": "2026-11-01",
            "year": 2026,
            "discovered_at": "2026-12-22",
            "aladin_id": "123",
        }
        old_rec = {
            "title": "오래된 책",
            "publisher": "길벗",
            "url": _test_url("/book/view?bookcode=BN0001"),
            "cover_url": "",
            "published": "2021.12",
            "sort_date": "2021-12-01",
            "year": 2021,
            "discovered_at": "2026-12-22",
        }
        merged = merge_records([official_rec, old_rec], [aladin_rec], min_year=2022)
        self.assertEqual(len(merged), 1)
        self.assertIn("aladin.co.kr", merged[0]["url"])
        self.assertEqual(merged[0]["cover_url"], _test_url("/cover.jpg"))
        self.assertEqual(merged[0]["published"], "2026.11")
        self.assertEqual(merged[0]["kyobo_id"], "S00099")
        self.assertEqual(merged[0]["yes24_id"], "88888")
        self.assertEqual(merged[0]["discovered_at"], "2026-12-20")
        self.assertEqual(detail_key_for_record(merged[0]), "123")

    def test_map_categories_to_tags_single_primary_and_cs_rules(self) -> None:
        multi = [
            "국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반",
            "국내도서 > 컴퓨터/모바일 > 그래픽/멀티미디어 > 그래픽 일반",
            "국내도서 > 컴퓨터/모바일 > e비즈니스/창업 > 디지털 문화",
        ]
        self.assertEqual(map_categories_to_tags(multi), ["인공지능"])
        self.assertEqual(map_categories_to_tags(multi, max_tags=2), ["인공지능", "디자인 · 영상"])
        self.assertEqual(
            map_categories_to_tags(["국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 컴퓨터공학/전산학 개론"]),
            ["컴퓨터공학"],
        )
        self.assertEqual(
            map_categories_to_tags(["국내도서 > 대학교재/전문서적 > 공학계열 > 컴퓨터공학 > 운영체제/소프트웨어 공학"]),
            ["컴퓨터공학"],
        )
        self.assertEqual(
            map_categories_to_tags(["국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 자료구조/알고리즘"]),
            ["컴퓨터공학"],
        )
        self.assertEqual(
            map_categories_to_tags(["국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 소프트웨어 공학"]),
            ["컴퓨터공학"],
        )
        self.assertEqual(
            map_categories_to_tags(["국내도서 > 컴퓨터/모바일 > 활용능력 > 데이터자격"]),
            ["데이터 · DB"],
        )
        self.assertEqual(
            map_categories_to_tags(["국내도서 > 컴퓨터/모바일 > OS/Networking > 매킨토시"]),
            ["오피스 · 활용"],
        )
        self.assertEqual(
            map_categories_to_tags(["국내도서 > 대학교재/전문서적 > 공학계열 > 전기전자공학"]),
            ["기타 · 교양"],
        )
        self.assertEqual(map_categories_to_tags([]), ["기타 · 교양"])

    def test_classify_book_topic_and_merge_preserves_subtag(self) -> None:
        self.assertEqual(list(SUBTAG_ORDER.keys()), list(TAG_ORDER))
        cases = [
            ("쉽게 배우는 운영체제", ["국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 소프트웨어 공학"], ("컴퓨터공학", "운영체제")),
            ("최신 컴퓨터 구조", ["국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 컴퓨터공학/전산학 개론"], ("컴퓨터공학", "컴퓨터 구조")),
            ("혼자 만들면서 공부하는 자바", ["국내도서 > 컴퓨터/모바일 > 프로그래밍 언어 > 자바"], ("프로그래밍", "Java")),
            ("C# 교과서", ["국내도서 > 컴퓨터/모바일 > 프로그래밍 언어 > .NET > C#"], ("프로그래밍", "C# · .NET")),
            ("러스트 프로그래밍 입문", ["국내도서 > 컴퓨터/모바일 > 프로그래밍 언어 > 프로그래밍 언어 기타"], ("프로그래밍", "Rust")),
            ("GPT-6 실무 가이드", ["국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반"], ("인공지능", "LLM · 생성형 AI")),
            ("에이젠틱 코딩 with 클로드 코드", ["국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반"], ("인공지능", "AI 코딩")),
            ("Do it! HTML+CSS 웹 표준의 정석", ["국내도서 > 컴퓨터/모바일 > 모바일 프로그래밍 > 모바일/임베디드"], ("웹 · 모바일", "프론트엔드 · 웹")),
            ("혼자 공부하는 SQL with AI", ["국내도서 > 컴퓨터/모바일 > 활용능력 > 데이터자격"], ("데이터 · DB", "데이터베이스 · SQL")),
            ("2027 ADsP 데이터분석 준전문가", ["국내도서 > 컴퓨터/모바일 > 활용능력 > 데이터자격"], ("데이터 · DB", "데이터 자격증")),
            ("ISMS-P 인증 실무 가이드", ["국내도서 > 컴퓨터/모바일 > 활용능력 > 신규 자격증/자격증 기타"], ("인프라 · 보안", "보안 · 해킹")),
            ("AWS 공인 클라우드 프랙티셔너", ["국내도서 > 컴퓨터/모바일 > 활용능력 > 신규 자격증/자격증 기타"], ("인프라 · 보안", "클라우드 · DevOps")),
            (
                "AI 에이전트와 애플리케이션",
                [
                    "국내도서 > 컴퓨터/모바일 > 프로그래밍 개발/방법론 > 프로그래밍 기초/개발 방법론",
                    "국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반",
                    "국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 네트워크/데이터 통신",
                ],
                ("인공지능", "AI 에이전트 · RAG"),
            ),
            (
                "바이브 코딩 : 프로덕션의 원칙",
                [
                    "국내도서 > 컴퓨터/모바일 > 프로그래밍 개발/방법론 > 프로그래밍 기초/개발 방법론",
                    "국내도서 > 컴퓨터/모바일 > 인공지능 > 바이브코딩",
                    "국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반",
                ],
                ("인공지능", "AI 코딩"),
            ),
            (
                "Do it! 바이브 코딩 + 클로드 코드",
                [
                    "국내도서 > 컴퓨터/모바일 > 웹디자인/홈페이지 > HTML/JavaScript",
                    "국내도서 > 컴퓨터/모바일 > 인공지능 > 바이브코딩",
                    "국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반",
                ],
                ("인공지능", "AI 코딩"),
            ),
            (
                "AWS 교과서 개정 2판",
                [
                    "국내도서 > 컴퓨터/모바일 > 프로그래밍 언어 > 프로그래밍 언어 기타",
                    "국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반",
                    "국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 네트워크/데이터 통신",
                ],
                ("인프라 · 보안", "클라우드 · DevOps"),
            ),
            (
                "된다! AI 법률 상담",
                [
                    "국내도서 > 컴퓨터/모바일 > PC/게임/디지털 카메라 > 초보자를 위한 컴퓨터 책",
                    "국내도서 > 경제경영 > 기업 경영 > 경영 일반",
                    "국내도서 > 사회과학 > 법과 생활 > 상법/회사법",
                    "국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반",
                ],
                ("인공지능", "AI 활용 · 교양"),
            ),
            (
                "노션하는 직장인의 정리법",
                [
                    "국내도서 > 자기계발 > 시간관리/정보관리 > 정보관리",
                    "국내도서 > 컴퓨터/모바일 > PC/게임/디지털 카메라 > 초보자를 위한 컴퓨터 책",
                ],
                ("오피스 · 활용", "엑셀 · 오피스"),
            ),
            (
                "유니티 게임 개발 입문",
                ["국내도서 > 컴퓨터/모바일 > PC/게임/디지털 카메라 > 게임"],
                ("웹 · 모바일", "게임 개발"),
            ),
            (
                "모두의 딥러닝",
                ["국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 자료구조/알고리즘"],
                ("인공지능", "딥러닝"),
            ),
            (
                "비전공자를 위한 AI 입문",
                ["국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반"],
                ("인공지능", "AI 활용 · 교양"),
            ),
            (
                "에이전틱 코딩 완성의 기술",
                ["국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반"],
                ("인공지능", "AI 코딩"),
            ),
            (
                "쿠버네티스 시작하기",
                ["국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 소프트웨어 공학"],
                ("인프라 · 보안", "클라우드 · DevOps"),
            ),
            (
                "UX/UI 디자인 완벽 가이드",
                ["국내도서 > 컴퓨터/모바일 > 웹디자인/홈페이지 > 웹기획"],
                ("디자인 · 영상", "UI/UX · 피그마"),
            ),
            (
                "카프카 스트림즈와 ksqlDB 정복",
                ["국내도서 > 컴퓨터/모바일 > 프로그래밍 개발/방법론 > 웹 서비스/웹 프로그래밍"],
                ("데이터 · DB", "데이터베이스 · SQL"),
            ),
            (
                "혼자 공부하는 네트워크",
                [
                    "국내도서 > 컴퓨터/모바일 > 컴퓨터 공학 > 네트워크/데이터 통신",
                    "국내도서 > 컴퓨터/모바일 > OS/Networking > 네트워크 보안/해킹",
                ],
                ("인프라 · 보안", "네트워크"),
            ),
        ]
        for title, cats, expected in cases:
            self.assertEqual(classify_book_topic(title, cats), expected, msg=title)

        merged = merge_records(
            [
                {
                    "title": "쉽게 배우는 운영체제",
                    "publisher": "한빛아카데미",
                    "url": _test_url("/os"),
                    "cover_url": _test_url("/os.jpg"),
                    "published": "2026.05",
                    "sort_date": "2026-05-01",
                    "year": 2026,
                    "discovered_at": "2026-12-22",
                    "aladin_id": "99999",
                    "tags": ["컴퓨터공학"],
                    "sub_tag": "운영체제",
                }
            ],
            [
                {
                    "title": "쉽게 배우는 운영체제",
                    "publisher": "한빛아카데미",
                    "url": _test_url("/os"),
                    "cover_url": _test_url("/os.jpg"),
                    "published": "2026.05",
                    "sort_date": "2026-05-01",
                    "year": 2026,
                    "discovered_at": "2026-12-26",
                    "aladin_id": "99999",
                }
            ],
            min_year=2022,
        )
        self.assertEqual(merged[0]["tags"], ["컴퓨터공학"])
        self.assertEqual(merged[0]["sub_tag"], "운영체제")

    def test_tag_overrides_priority_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            archive_path = tmp / "books.json"
            details_dir = tmp / "details"
            overrides_path = tmp / "tag_overrides.json"
            details_dir.mkdir()
            (details_dir / "2026.json").write_text(
                json.dumps(
                    {
                        "year": 2026,
                        "details": {
                            "1001": {
                                "categories": ["국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반"],
                            }
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            archive_path.write_text(
                json.dumps(
                    {
                        "books": [
                            {
                                "id": "abc",
                                "title": "일 잘하는 팀장",
                                "publisher": "한빛미디어",
                                "url": canonical_aladin_url("1001"),
                                "cover_url": "",
                                "published": "2026.05",
                                "sort_date": "2026-05-01",
                                "year": 2026,
                                "discovered_at": "2026-05-01",
                                "aladin_id": "1001",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            overrides_path.write_text(
                json.dumps(
                    {
                        "1001": ["기타 · 교양", "IT 비즈니스 · 교양"],
                        "bad_cat": ["없는분류", "없는소분류"],
                        "bad_len": ["인공지능"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            loaded = load_tag_overrides(overrides_path)
            self.assertEqual(loaded, {"1001": ("기타 · 교양", "IT 비즈니스 · 교양")})

            changed = sync_archive_tags(
                archive_path=archive_path,
                details_dir=details_dir,
                overrides_path=overrides_path,
            )
            self.assertEqual(changed, 1)
            saved = json.loads(archive_path.read_text(encoding="utf-8"))["books"][0]
            self.assertEqual(saved["tags"], ["기타 · 교양"])
            self.assertEqual(saved["sub_tag"], "IT 비즈니스 · 교양")

    def test_merge_preserves_exact_sort_date_and_sync_updates_from_details(self) -> None:
        merged = merge_records(
            [
                {
                    "title": "클로드로 일하는 법",
                    "publisher": "이지스퍼블리싱",
                    "url": canonical_aladin_url("409310768"),
                    "cover_url": _test_url("/a.jpg"),
                    "published": "2026.12",
                    "sort_date": "2026-12-01",
                    "year": 2026,
                    "discovered_at": "2026-12-22",
                    "aladin_id": "409310768",
                }
            ],
            [
                {
                    "title": "클로드로 일하는 법",
                    "publisher": "이지스퍼블리싱",
                    "url": canonical_aladin_url("409310768"),
                    "cover_url": _test_url("/a.jpg"),
                    "published": "2026.12",
                    "sort_date": "2026-12-25",
                    "year": 2026,
                    "discovered_at": "2026-12-22",
                    "aladin_id": "409310768",
                }
            ],
            min_year=2022,
        )
        self.assertEqual(merged[0]["sort_date"], "2026-12-25")

        # Reverse order: exact date already stored, incoming list scrape has -01 placeholder
        merged_rev = merge_records(
            [
                {
                    "title": "클로드로 일하는 법",
                    "publisher": "이지스퍼블리싱",
                    "url": canonical_aladin_url("409310768"),
                    "cover_url": _test_url("/a.jpg"),
                    "published": "2026.12",
                    "sort_date": "2026-12-25",
                    "year": 2026,
                    "discovered_at": "2026-12-22",
                    "aladin_id": "409310768",
                }
            ],
            [
                {
                    "title": "클로드로 일하는 법",
                    "publisher": "이지스퍼블리싱",
                    "url": canonical_aladin_url("409310768"),
                    "cover_url": _test_url("/a.jpg"),
                    "published": "2026.12",
                    "sort_date": "2026-12-01",
                    "year": 2026,
                    "discovered_at": "2026-12-23",
                    "aladin_id": "409310768",
                }
            ],
            min_year=2022,
        )
        self.assertEqual(merged_rev[0]["sort_date"], "2026-12-25")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            archive_path = tmp / "books.json"
            details_dir = tmp / "details"
            overrides_path = tmp / "tag_overrides.json"
            details_dir.mkdir()
            (details_dir / "2026.json").write_text(
                json.dumps(
                    {
                        "year": 2026,
                        "details": {
                            "2001": {
                                "published_date": "2026-12-15",
                                "categories": ["국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반"],
                            },
                            "2002": {
                                "published_date": "2026-12-28",
                                "categories": ["국내도서 > 컴퓨터/모바일 > 인공지능 > 인공지능 일반"],
                            },
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            archive_path.write_text(
                json.dumps(
                    {
                        "books": [
                            {
                                "id": "b1",
                                "title": "먼저 나온 책",
                                "publisher": "길벗",
                                "url": canonical_aladin_url("2001"),
                                "cover_url": "",
                                "published": "2026.12",
                                "sort_date": "2026-12-01",
                                "year": 2026,
                                "discovered_at": "2026-12-22",
                                "aladin_id": "2001",
                                "tags": ["인공지능"],
                                "sub_tag": "AI 활용 · 교양",
                            },
                            {
                                "id": "b2",
                                "title": "나중 나온 책 (오버라이드)",
                                "publisher": "프리렉",
                                "url": canonical_aladin_url("2002"),
                                "cover_url": "",
                                "published": "2026.12",
                                "sort_date": "2026-12-01",
                                "year": 2026,
                                "discovered_at": "2026-12-22",
                                "aladin_id": "2002",
                                "tags": ["인공지능"],
                                "sub_tag": "LLM · 생성형 AI",
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            overrides_path.write_text(
                json.dumps({"2002": ["인공지능", "LLM · 생성형 AI"]}, ensure_ascii=False),
                encoding="utf-8",
            )
            changed = sync_archive_tags(
                archive_path=archive_path,
                details_dir=details_dir,
                overrides_path=overrides_path,
            )
            self.assertGreaterEqual(changed, 2)
            saved_books = json.loads(archive_path.read_text(encoding="utf-8"))["books"]
            self.assertEqual([b["aladin_id"] for b in saved_books], ["2002", "2001"])
            self.assertEqual([b["sort_date"] for b in saved_books], ["2026-12-28", "2026-12-15"])

    def test_update_archive_skips_write_when_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            archive_path = Path(tmpdir) / "books.json"
            sample = [
                BookItem(
                    publisher="길벗",
                    title="테스트 도서",
                    url=canonical_aladin_url("123"),
                    color=0x3498DB,
                    published="2026.12.01",
                    cover_url=_test_url("/123.jpg"),
                    aladin_id="123",
                )
            ]
            self.assertTrue(update_archive(sample, path=archive_path, discovered_at="2026-12-22"))
            self.assertFalse(update_archive(sample, path=archive_path, discovered_at="2026-12-23"))


class StoreLinksTests(unittest.TestCase):
    def test_parse_kyobo_yes24_aladin_filters_ebooks_and_wrong_publishers(self) -> None:
        kyobo_html = f"""
        <ul>
          <li class="prod_item">
            <a class="prod_info" href="{_kyobo_url('S000221889884')}">[국내도서] 클로드 잘하는 사람은 이렇게 AI 팀을 만듭니다</a>
            <div class="prod_publish"><a>한빛미디어</a><span class="date">2026년 11월 12일</span></div>
          </li>
          <li class="prod_item">
            <a class="prod_info" href="{_kyobo_url('S000999999999')}">[eBook] 클로드 잘하는 사람은 이렇게 AI 팀을 만듭니다</a>
            <div class="prod_publish"><a>한빛미디어</a><span class="date">2026년 11월 12일</span></div>
          </li>
          <li class="prod_item">
            <a class="prod_info" href="{_kyobo_url('S000888888888')}">[국내도서] 클로드 잘하는 사람은 이렇게 AI 팀을 만듭니다</a>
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

        aladin_html = f"""
        <div class="ss_book_box">
          <div class="ss_book_list"><ul>
            <li><a class="bo3" href="{canonical_aladin_url('409238013')}&amp;start=wz">게임 데이터 분석</a></li>
            <li>러셀 오번스 | 에이콘출판 | 2026년 12월</li>
          </ul></div>
        </div>
        <div class="ss_book_box">
          <div class="ss_book_list"><ul>
            <li><a class="bo3" href="/shop/wproduct.aspx?ItemId=111111">게임 데이터 분석</a></li>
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

        cat.add("데이터 마이닝 개념과 기법", "DM1")
        self.assertEqual(cat.lookup("데이터 마이닝 개념과 기법 4/e"), "DM1")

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

        kyobo_html = f"""
        <ul><li class="prod_item">
          <a class="prod_info" href="{_kyobo_url('S000222111000')}">[국내도서] 피지컬 AI</a>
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
                "url": _test_url("/books/py"),
                "cover_url": _test_url("/py.jpg"),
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
                "url": _test_url("/books/py"),
                "cover_url": _test_url("/py.jpg"),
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

    def test_merge_records_preserves_tags(self) -> None:
        existing = [
            {
                "title": "파이썬 입문",
                "publisher": "한빛미디어",
                "url": _test_url("/books/py"),
                "cover_url": _test_url("/py.jpg"),
                "published": "2026.10",
                "sort_date": "2026-10-01",
                "year": 2026,
                "discovered_at": "2026-12-22",
                "aladin_id": "67890",
                "tags": ["프로그래밍", "AI/머신러닝"],
            },
            {
                "title": "데이터베이스 기초",
                "publisher": "길벗",
                "url": _test_url("/books/db"),
                "cover_url": _test_url("/db.jpg"),
                "published": "2026.09",
                "sort_date": "2026-09-01",
                "year": 2026,
                "discovered_at": "2026-12-21",
                "aladin_id": "11111",
                "tags": ["데이터/DB"],
            },
        ]
        incoming = [
            {
                "title": "파이썬 입문",
                "publisher": "한빛미디어",
                "url": _test_url("/books/py"),
                "cover_url": _test_url("/py.jpg"),
                "published": "2026.10",
                "sort_date": "2026-10-01",
                "year": 2026,
                "discovered_at": "2026-12-23",
                "aladin_id": "67890",
            }
        ]
        merged = merge_records(existing, incoming, min_year=2022)
        by_id = {r["aladin_id"]: r for r in merged}
        self.assertEqual(by_id["67890"]["tags"], ["프로그래밍", "AI/머신러닝"])
        self.assertEqual(by_id["11111"]["tags"], ["데이터/DB"])

    def test_repair_broken_covers_replaces_404_via_aladin_id(self) -> None:
        records = [
            {
                "title": "테스트 책",
                "publisher": "책만",
                "url": _test_url("/entry/test"),
                "cover_url": _test_url("/404.jpg"),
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
            f'<img id="CoverMainImage" src="{_aladin_cover("cover200", "k1.jpg")}">'
        ).encode("utf-8")
        sess.get.return_value = get_resp

        repaired = repair_broken_covers(records, sess, sample_size=1, week_index=0)
        self.assertEqual(repaired, 1)
        self.assertEqual(records[0]["cover_url"], _aladin_cover("cover500", "k1.jpg"))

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
                "url": _test_url("/test"),
                "cover_url": _test_url("/c.jpg"),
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
