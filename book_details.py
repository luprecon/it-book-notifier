"""알라딘 도서 상세 정보(저자·정가·쪽수·ISBN·소개·목차) 수집 및 연도별 JSON 저장기.

유지보수 메모:
  - 상세 페이지 인라인 HTML을 먼저 파싱하고, 잘리거나 비어 있는 소개·목차·저자소개만
    `getContents.aspx` AJAX로 보강한다.
  - `author_bio`는 인라인/AJAX 모두 `_extract_author_bio_blocks`를 사용해 긴 소개의
    `*_Short` 중복 영역만 제거하고 이름·역할 헤더(`지은이`/`옮긴이`)를 보존한다.
  - `edition_note`는 시리즈 목록·배너 오탐 방지를 위해 상단 정보 영역의 실제 개정 안내만 허용한다.
  - 연도별 파일 키는 `books.json`의 `year` 버킷(`docs/data/details/{year}.json`)과 항상 일치해야 한다.
"""

import argparse
import html as html_lib
import json
import logging
import os
import re
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from archive import (
    DEFAULT_ARCHIVE_PATH,
    DEFAULT_TAG_OVERRIDES_PATH,
    KST,
    classify_book_topic,
    detail_key_for_record,
    load_archive,
    load_tag_overrides,
    save_archive,
)
from config import USER_AGENT
from scrapers import _clean_text, canonical_aladin_url

logger = logging.getLogger(__name__)

DEFAULT_DETAILS_DIR = Path(__file__).resolve().parent / "docs" / "data" / "details"
_ALADIN_ORIGIN = "https://www.aladin.co.kr/"
_REQUEST_TIMEOUT = (6, 12)
_DETAIL_DELAY_SECONDS = 0.25

_ISBN13_RE = re.compile(r"\b(97[89]\d{10})\b")
_PAGES_RE = re.compile(r"(\d{1,5})\s*쪽")
_SIZE_RE = re.compile(r"(\d{2,4}\s*[*xX×]\s*\d{2,4}(?:\s*[*xX×]\s*\d{1,3})?\s*mm)", re.I)
_WEIGHT_RE = re.compile(r"(\d{1,3}(?:,\d{3})*|\d{2,5})\s*g\b", re.I)
_PRICE_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{4,6})\s*원")
_DATE_YMD_RE = re.compile(r"(\d{4})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})")
_ORIGINAL_TITLE_RE = re.compile(r"(?:원서명|원제)\s*[:：]\s*(.+)")
_ALADIN_ITEM_ID_RE = re.compile(r"ItemId=(\d+)", re.I)
_EDITION_NOTE_RE = re.compile(
    r"((?:이\s*책의\s*)?개정판이\s*있\S*|개정판이\s*출간\S*|새\s*개정판\S*)"
)
_GET_CONTENTS_PATH_RE = re.compile(
    r"""["'](/shop/product/getContents\.aspx\?[^"'<>]+)["']""",
    re.I,
)
_DESC_MAX_LEN = 3000
_TOC_MAX_LEN = 8000
_AUTHOR_BIO_MAX_LEN = 4000


def _make_detail_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    retry = Retry(
        total=2,
        backoff_factor=0.4,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _clean_multiline_text(raw: str, max_len: int) -> str:
    """줄바꿈을 보존하면서 과도한 공백·빈 줄·불필요한 접기 문구를 정리."""
    if not raw:
        return ""
    text = html_lib.unescape(raw).replace("\r\n", "\n").replace("\r", "\n")
    lines: List[str] = []
    for line in text.split("\n"):
        cleaned = re.sub(r"[ \t\u00a0]+", " ", line).strip()
        if cleaned in ("접기", "더보기", "펼쳐보기"):
            continue
        lines.append(cleaned)

    collapsed: List[str] = []
    blank_run = 0
    for line in lines:
        if not line:
            blank_run += 1
            if blank_run <= 1 and collapsed:
                collapsed.append("")
        else:
            blank_run = 0
            collapsed.append(line)

    result = "\n".join(collapsed).strip()
    if len(result) > max_len:
        result = result[: max_len - 1].rstrip() + "…"
    return result


def _extract_element_multiline(el) -> str:
    """BeautifulSoup 요소에서 <br>·<p>·<li> 줄바꿈을 살려 텍스트 추출."""
    if el is None:
        return ""
    clone = BeautifulSoup(str(el), "html.parser")
    for tag in clone.select("script, style, button, .Ere_btn_more, .Ere_btn_close"):
        tag.decompose()
    for br in clone.find_all("br"):
        br.replace_with("\n")
    for block in clone.find_all(["p", "div", "li", "tr", "h1", "h2", "h3", "h4"]):
        block.append("\n")
    return clone.get_text("")


def _parse_int(value: object) -> Optional[int]:
    if isinstance(value, int) and value > 0:
        return value
    digits = re.sub(r"[^\d]", "", str(value or ""))
    if digits:
        num = int(digits)
        if num > 0:
            return num
    return None


def _normalize_ymd(raw: str) -> str:
    m = _DATE_YMD_RE.search(raw or "")
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if 1990 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def _parse_json_ld(soup: BeautifulSoup) -> dict:
    """페이지 내 schema.org JSON-LD에서 기본 서지 메타데이터 추출."""
    info: dict = {}
    for script in soup.select('script[type="application/ld+json"]'):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        nodes = payload if isinstance(payload, list) else [payload]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("isbn") and not info.get("isbn13"):
                m = _ISBN13_RE.search(str(node["isbn"]).replace("-", ""))
                if m:
                    info["isbn13"] = m.group(1)
            if node.get("numberOfPages") and not info.get("pages"):
                pages = _parse_int(node["numberOfPages"])
                if pages:
                    info["pages"] = pages
            if node.get("datePublished") and not info.get("published_date"):
                ymd = _normalize_ymd(str(node["datePublished"]))
                if ymd:
                    info["published_date"] = ymd
            if node.get("author") and not info.get("authors"):
                raw_auth = node["author"]
                names: List[str] = []
                if isinstance(raw_auth, dict) and raw_auth.get("name"):
                    names.append(_clean_text(str(raw_auth["name"])))
                elif isinstance(raw_auth, list):
                    for a in raw_auth:
                        if isinstance(a, dict) and a.get("name"):
                            names.append(_clean_text(str(a["name"])))
                        elif isinstance(a, str) and a.strip():
                            names.append(_clean_text(a))
                elif isinstance(raw_auth, str) and raw_auth.strip():
                    names.append(_clean_text(raw_auth))
                if names:
                    info["authors"] = ", ".join(dict.fromkeys(names))
            offers = node.get("offers")
            if isinstance(offers, dict) and offers.get("price") and not info.get("price"):
                price = _parse_int(offers["price"])
                if price:
                    info["price"] = price
    return info


def _extract_authors_from_subtitle(soup: BeautifulSoup) -> str:
    """알라딘 상단 .Ere_sub2_title 영역에서 저자·역자 문자열 추출."""
    sub = soup.select_one("li.Ere_sub2_title") or soup.select_one(".Ere_sub2_title")
    if sub is None:
        return ""
    author_links = sub.select('a[href*="AuthorSearch"], a[href*="authorSearch"]')
    if not author_links:
        return ""

    parts: List[str] = []
    for a in author_links:
        name = _clean_text(a.get_text(" ", strip=True))
        if not name:
            continue
        role = ""
        next_sib = a.next_sibling
        if isinstance(next_sib, str):
            role_match = re.match(r"^\s*(\([^)]+\))", next_sib)
            if role_match:
                role = f" {role_match.group(1)}"
        parts.append(f"{name}{role}")
    return ", ".join(dict.fromkeys(parts))


def _extract_mconts_section(soup: BeautifulSoup, heading_keywords: Tuple[str, ...]) -> str:
    """알라딘 .Ere_prod_mconts_box 블록에서 제목 키워드에 맞는 본문 텍스트 추출."""
    for box in soup.select(".Ere_prod_mconts_box"):
        label_el = box.select_one(
            ".Ere_prod_mconts_LL, .Ere_prod_mconts_LS, .Ere_prod_mconts_L"
        )
        if label_el is None:
            continue
        label = _clean_text(label_el.get_text(" ", strip=True))
        if not any(kw in label for kw in heading_keywords):
            continue
        content_el = box.select_one(".Ere_prod_mconts_R")
        if content_el is None:
            continue
        # '더보기' 접힘 구조가 있으면 전체 본문 영역(*_All)을 우선 선택
        full_el = content_el.select_one('[id$="_All"], [id*="_All"]')
        if full_el is not None:
            text = _extract_element_multiline(full_el)
            if text.strip():
                return text
        text = _extract_element_multiline(content_el)
        if text.strip():
            return text
    return ""


def _extract_ebook_info(soup: BeautifulSoup, current_aladin_id: str = "") -> dict:
    """알라딘 상세 페이지 내 전자책(eBook) 링크·정가 여부 추출."""
    info: dict = {}
    for a in soup.select('a[href*="wproduct.aspx"], a[href*="ItemId="]'):
        label = _clean_text(a.get_text(" ", strip=True))
        parent_text = _clean_text(a.parent.get_text(" ", strip=True)) if a.parent else ""
        combined = f"{label} {parent_text}"
        lower = combined.lower()
        if "전자책" not in combined and "ebook" not in lower and "e-book" not in lower:
            continue
        href = (a.get("href") or "").strip()
        m_id = _ALADIN_ITEM_ID_RE.search(href)
        if m_id and current_aladin_id and m_id.group(1) == current_aladin_id:
            continue
        info["has_ebook"] = True
        if m_id:
            info["ebook_url"] = canonical_aladin_url(m_id.group(1))
        elif href.startswith("/"):
            info["ebook_url"] = urljoin(_ALADIN_ORIGIN, href)
        m_price = _PRICE_RE.search(combined)
        if m_price:
            price = _parse_int(m_price.group(1))
            if price:
                info["ebook_price"] = price
        return info

    for node in soup.select(".info_list li, .Ere_prod_topwrap li, .Ere_prod_Bwrap li"):
        text = _clean_text(node.get_text(" ", strip=True))
        lower = text.lower()
        if "전자책" in text or "ebook" in lower or "e-book" in lower:
            info["has_ebook"] = True
            m_price = _PRICE_RE.search(text)
            if m_price:
                price = _parse_int(m_price.group(1))
                if price:
                    info["ebook_price"] = price
            return info
    return info


def _extract_categories(soup: BeautifulSoup) -> List[str]:
    """알라딘 상품 페이지의 공식 주제 분류(#ulCategory) 경로 목록을 순서대로 추출."""
    categories: List[str] = []
    seen = set()
    for li in soup.select("#ulCategory li"):
        clone = BeautifulSoup(str(li), "html.parser")
        for noise in clone.select("script, style, button, .Ere_btn_more, .Ere_btn_close"):
            noise.decompose()
        text = _clean_text(clone.get_text(" ", strip=True))
        text = re.sub(r"\s+(?:접기|더보기|펼쳐보기)\s*$", "", text).strip()
        if not text or ">" not in text:
            continue
        if text not in seen:
            seen.add(text)
            categories.append(text)
    return categories


def _extract_edition_note(soup: BeautifulSoup) -> str:
    """일반 판매 상태·시리즈 목록·제목 부제는 제외하고 실제 개정판 안내 문구만 추출."""
    for node in soup.select(".Ere_prod_topwrap li, .info_list li"):
        text = _clean_text(node.get_text(" ", strip=True))
        if not text or len(text) > 100:
            continue
        if any(noise in text for noise in ("무료배송", "소득공제", "공유하기", "샘플북")):
            continue
        if _EDITION_NOTE_RE.search(text):
            return text.strip(" |·-")
    return ""


def parse_aladin_detail_html(html_text: str, aladin_id: str = "") -> dict:
    """알라딘 상품 상세 페이지 HTML에서 구조화된 도서 상세 메타데이터 추출."""
    soup = BeautifulSoup(html_text, "html.parser")
    detail: dict = {}
    if aladin_id:
        detail["aladin_id"] = aladin_id

    # 1. JSON-LD
    detail.update(_parse_json_ld(soup))

    # 2. <meta> 태그 보강
    def _meta(attr: str, val: str) -> str:
        el = soup.find("meta", attrs={attr: val})
        return _clean_text(el.get("content", "")) if el else ""

    if not detail.get("isbn13"):
        for raw_isbn in (_meta("property", "books:isbn"), _meta("name", "isbn")):
            m = _ISBN13_RE.search(raw_isbn.replace("-", ""))
            if m:
                detail["isbn13"] = m.group(1)
                break

    if not detail.get("pages"):
        pages = _parse_int(_meta("property", "books:page_count"))
        if pages:
            detail["pages"] = pages

    if not detail.get("published_date"):
        ymd = _normalize_ymd(_meta("property", "books:release_date"))
        if ymd:
            detail["published_date"] = ymd

    if not detail.get("price"):
        price = _parse_int(_meta("property", "product:price:amount"))
        if price:
            detail["price"] = price

    # 3. 상단 HTML 서지 정보 (.Ere_sub2_title, .info_list, .conts_info_list1)
    html_authors = _extract_authors_from_subtitle(soup)
    if html_authors:
        detail["authors"] = html_authors
    elif not detail.get("authors"):
        meta_author = _meta("property", "books:author")
        if meta_author:
            detail["authors"] = meta_author

    sub_el = soup.select_one("li.Ere_sub2_title") or soup.select_one(".Ere_sub2_title")
    if sub_el and not detail.get("published_date"):
        ymd = _normalize_ymd(sub_el.get_text(" ", strip=True))
        if ymd:
            detail["published_date"] = ymd

    # 정가 추출 (info_list 내 '정가' 행 우선, 판매가·할인율·적립금 제외)
    for row in soup.select(".info_list ul li, .Ere_prod_topwrap li"):
        row_text = _clean_text(row.get_text(" ", strip=True))
        if "정가" in row_text:
            m = _PRICE_RE.search(row_text)
            if m:
                price = _parse_int(m.group(1))
                if price:
                    detail["price"] = price
                    break

    # 쪽수 / 크기 / 무게 / ISBN13 / 원서명 추출 (.conts_info_list1)
    info_blocks = soup.select(".conts_info_list1, .Ere_prod_mconts_R")
    for block in info_blocks:
        block_text = _clean_text(block.get_text(" ", strip=True))
        if not detail.get("pages"):
            m_pages = _PAGES_RE.search(block_text)
            if m_pages:
                pages = _parse_int(m_pages.group(1))
                if pages:
                    detail["pages"] = pages
        if not detail.get("size"):
            m_size = _SIZE_RE.search(block_text)
            if m_size:
                detail["size"] = re.sub(r"\s*[*xX×]\s*", "*", m_size.group(1)).lower()
        if not detail.get("weight"):
            m_weight = _WEIGHT_RE.search(block_text)
            if m_weight:
                detail["weight"] = f"{m_weight.group(1)}g"
        if not detail.get("isbn13"):
            m_isbn = _ISBN13_RE.search(block_text.replace("-", ""))
            if m_isbn:
                detail["isbn13"] = m_isbn.group(1)
        if not detail.get("original_title"):
            for li in block.select("li"):
                li_text = _clean_text(li.get_text(" ", strip=True))
                m_orig = _ORIGINAL_TITLE_RE.search(li_text)
                if m_orig:
                    orig = m_orig.group(1).strip()
                    if orig:
                        detail["original_title"] = orig
                        break
        if (
            detail.get("pages")
            and detail.get("size")
            and detail.get("weight")
            and detail.get("isbn13")
            and detail.get("original_title")
        ):
            break

    # 원서명 보강
    if not detail.get("original_title"):
        for node in soup.select(".info_list li, .Ere_prod_topwrap li, .Ere_prod_mconts_box"):
            t = _clean_text(node.get_text(" ", strip=True))
            m_orig = _ORIGINAL_TITLE_RE.search(t)
            if m_orig:
                orig = m_orig.group(1).strip()
                if orig:
                    detail["original_title"] = orig[:200]
                    break

    # eBook 출간 여부 / 링크 / 정가
    ebook_info = _extract_ebook_info(soup, current_aladin_id=aladin_id)
    if ebook_info:
        detail.update(ebook_info)

    # 공식 주제 분류 (#ulCategory)
    categories = _extract_categories(soup)
    if categories:
        detail["categories"] = categories

    # 개정 상태 안내 (일반 판매 상태 제외)
    edition_note = _extract_edition_note(soup)
    if edition_note:
        detail["edition_note"] = edition_note

    # 페이지 전체 텍스트에서 마지막 ISBN13 보강
    if not detail.get("isbn13"):
        m_isbn = _ISBN13_RE.search(html_text)
        if m_isbn:
            detail["isbn13"] = m_isbn.group(1)

    # 4. 인라인 책소개 / 저자·역자 소개 / 목차 섹션
    raw_desc = _extract_mconts_section(soup, ("책소개", "책 소개", "출판사 제공 책소개"))
    if not raw_desc:
        raw_desc = _meta("property", "og:description") or _meta("name", "description")
    cleaned_desc = _clean_multiline_text(raw_desc, max_len=_DESC_MAX_LEN)
    if cleaned_desc:
        detail["description"] = cleaned_desc

    raw_bio = _extract_author_bio_from_soup(soup)
    cleaned_bio = _clean_author_bio(raw_bio)
    if cleaned_bio:
        detail["author_bio"] = cleaned_bio

    raw_toc = _extract_mconts_section(soup, ("목차",))
    cleaned_toc = _clean_multiline_text(raw_toc, max_len=_TOC_MAX_LEN)
    if cleaned_toc:
        detail["toc"] = cleaned_toc

    return detail


_AUTHOR_BIO_NOISE_LINES = (
    "신간알림 신청",
    "신간알리미를 신청하시면 E-mail 또는",
    "알림센터/앱푸시로 알려드립니다.",
    "후속권을 기다리는 시리즈, 좋아하는 저자의 최신간 소식을 가장 빠르게 받아보세요!",
)


_AUTHOR_BIO_INLINE_TOGGLE_RE = re.compile(r"\s+(?:접기|더보기|펼쳐보기)\s*$")
_AUTHOR_BIO_RECENT_LINE_RE = re.compile(r"^최근작\s*:")


def _clean_author_bio(raw: str) -> str:
    """알라딘 저자소개 영역의 UI 문구(저자파일·신간알림 안내·모두보기·최근작·접기/더보기)를 제거."""
    cleaned = _clean_multiline_text(raw, max_len=_AUTHOR_BIO_MAX_LEN)
    if not cleaned:
        return ""
    out: List[str] = []
    for line in cleaned.split("\n"):
        if line in _AUTHOR_BIO_NOISE_LINES or _AUTHOR_BIO_RECENT_LINE_RE.match(line):
            continue
        line = _AUTHOR_BIO_INLINE_TOGGLE_RE.sub("", line)
        line = re.sub(r"\s*저자파일\s*$", "", line)
        line = re.sub(r"\s*\(모두보기\)\s*$", "", line)
        line = _AUTHOR_BIO_INLINE_TOGGLE_RE.sub("", line)
        out.append(line.strip())
    return _clean_multiline_text("\n".join(out), max_len=_AUTHOR_BIO_MAX_LEN)


def _extract_author_bio_blocks(container) -> str:
    """저자 블록(.Ere_prod_mconts_R)에서 이름·역할 헤더를 보존하고 *_Short 중복만 제거해 추출."""
    blocks: List[str] = []
    for r_el in container.select(".Ere_prod_mconts_R"):
        block_soup = BeautifulSoup(str(r_el), "html.parser")
        for noise in block_soup.select(".Ere_btn_check, [id^='div_alarmAuthor_']"):
            noise.decompose()
        if block_soup.select_one('[id$="_All"], [id*="_All"]') is not None:
            for short_el in block_soup.select('[id$="_Short"], [id*="_Short"]'):
                short_el.decompose()
        txt = _extract_element_multiline(block_soup)
        if txt.strip():
            blocks.append(txt.strip())
    return "\n\n".join(blocks)


def _extract_author_bio_from_soup(soup: BeautifulSoup) -> str:
    """상세 페이지 인라인 HTML의 저자·역자 소개 섹션에서 헤더 포함 원문 추출."""
    matched_boxes = []
    for box in soup.select(".Ere_prod_mconts_box"):
        label_el = box.select_one(
            ".Ere_prod_mconts_LL, .Ere_prod_mconts_LS, .Ere_prod_mconts_L"
        )
        if label_el is None:
            continue
        label = _clean_text(label_el.get_text(" ", strip=True))
        if any(
            kw in label
            for kw in ("저자 및 역자 소개", "저자 및 역자소개", "저자 소개", "저자소개", "지은이 소개", "옮긴이 소개")
        ):
            matched_boxes.append(box)
    if not matched_boxes:
        return ""
    blocks: List[str] = []
    for box in matched_boxes:
        extracted = _extract_author_bio_blocks(box)
        if extracted:
            blocks.append(extracted)
    return "\n\n".join(blocks)


def _parse_aladin_contents_fragment(html_text: str, section_kind: str) -> str:
    """알라딘 AJAX 콘텐츠 응답 HTML에서 본문(책소개/목차/저자소개)만 추출."""
    soup = BeautifulSoup(html_text, "html.parser")
    if section_kind == "toc":
        extracted = _extract_mconts_section(soup, ("목차",))
        if not extracted:
            target = soup.select_one('[id$="_All"], .Ere_prod_mconts_R') or soup
            extracted = _extract_element_multiline(target)
        return _clean_multiline_text(extracted, max_len=_TOC_MAX_LEN)

    if section_kind == "author_bio":
        # 공저자·역자가 여러 명이면 모든 저자 블록(.Ere_prod_mconts_R)을 순서대로 결합.
        # 긴 소개는 본문만 *_All div에 들어가고 이름·역할 헤더는 바깥에 있으므로,
        # *_All이 있으면 *_Short 중복 영역만 제거해 헤더·전문·SNS를 함께 보존한다.
        extracted = _extract_author_bio_blocks(soup) or _extract_element_multiline(soup)
        return _clean_author_bio(extracted)

    extracted = _extract_mconts_section(soup, ("책소개", "책 소개", "출판사 제공 책소개"))
    if not extracted:
        target = soup.select_one('[id$="_All"], .Ere_prod_mconts_R') or soup
        extracted = _extract_element_multiline(target)
    return _clean_multiline_text(extracted, max_len=_DESC_MAX_LEN)


_PCONTENT_ISBN_RE = re.compile(
    r"""id=["']([A-Z0-9]{10})_(?:Introduce|AuthorInfo|PublisherDesc|Toc)["']""",
    re.I,
)
_ALADIN_ISBN_RE = re.compile(
    r"""(?:getContents\.aspx\?ISBN=|["']ISBN["']\s*[:=]\s*["']|var\s+ISBN\s*=\s*["']|name=["']ISBN["'][^>]*value=["']|ISBN\s*=\s*["'])([A-Z0-9]{10,13})""",
    re.I,
)


def _find_contents_urls(html_text: str, isbn13: str) -> Dict[str, List[str]]:
    """상세 페이지 스크립트·pContent ID에서 알라딘 AJAX 콘텐츠 경로 후보 목록 생성."""
    urls: Dict[str, List[str]] = {"description": [], "toc": [], "author_bio": []}

    def _add(kind: str, url: str) -> None:
        if url and url not in urls[kind]:
            urls[kind].append(url)

    for match in _GET_CONTENTS_PATH_RE.findall(html_text):
        full = urljoin(_ALADIN_ORIGIN, html_lib.unescape(match))
        lower = full.lower()
        if "name=introduce" in lower:
            _add("description", full)
        elif "name=toc" in lower:
            _add("toc", full)
        elif "name=authorinfo" in lower:
            _add("author_bio", full)

    isbn_candidates: List[str] = []
    for regex in (_PCONTENT_ISBN_RE, _ALADIN_ISBN_RE):
        for m in regex.findall(html_text):
            code = m.strip()
            if code and code not in isbn_candidates:
                isbn_candidates.append(code)
    if isbn13 and isbn13 not in isbn_candidates:
        isbn_candidates.append(isbn13)

    endpoint = urljoin(_ALADIN_ORIGIN, "/shop/product/getContents.aspx")
    for code in isbn_candidates:
        _add("description", f"{endpoint}?ISBN={code}&name=Introduce&type=0&date=1")
        _add("toc", f"{endpoint}?ISBN={code}&name=Toc&type=0&date=1")
        _add("author_bio", f"{endpoint}?ISBN={code}&name=AuthorInfo&type=0&date=1")
    return urls


def fetch_book_detail(aladin_id: str, session: requests.Session) -> dict:
    """알라딘 ItemId로 상품 상세 페이지와 필요 시 AJAX 소개/목차/저자소개를 수집."""
    page_url = canonical_aladin_url(aladin_id)
    resp = session.get(page_url, timeout=_REQUEST_TIMEOUT)
    resp.raise_for_status()
    html_text = resp.content.decode("utf-8", errors="replace")

    detail = parse_aladin_detail_html(html_text, aladin_id=aladin_id)
    isbn13 = detail.get("isbn13", "")
    ajax_urls = _find_contents_urls(html_text, isbn13)
    ajax_headers = {"Referer": page_url, "X-Requested-With": "XMLHttpRequest"}

    # 책소개가 없거나 og:description처럼 잘려('...') 있으면 AJAX로 원문 보강 시도
    # 알라딘 Introduce 응답에 책소개와 목차가 함께 포함되는 경우가 많아 둘 다 추출
    cur_desc = detail.get("description", "")
    need_desc = (
        not cur_desc
        or len(cur_desc) < 200
        or cur_desc.endswith(("...", "…"))
    )
    if need_desc or not detail.get("toc"):
        for url in ajax_urls.get("description", []):
            try:
                r_desc = session.get(url, headers=ajax_headers, timeout=_REQUEST_TIMEOUT)
                if r_desc.status_code != 200:
                    continue
                frag_html = r_desc.content.decode("utf-8", errors="replace")
                frag_soup = BeautifulSoup(frag_html, "html.parser")

                desc_text = _parse_aladin_contents_fragment(frag_html, section_kind="description")
                if len(desc_text) > len(detail.get("description", "")):
                    detail["description"] = desc_text

                if not detail.get("toc"):
                    bundled_toc = _clean_multiline_text(
                        _extract_mconts_section(frag_soup, ("목차",)),
                        max_len=_TOC_MAX_LEN,
                    )
                    if bundled_toc:
                        detail["toc"] = bundled_toc

                if detail.get("description") and not detail["description"].endswith(("...", "…")):
                    break
            except Exception as exc:
                logger.debug("알라딘 책소개 AJAX 조회 실패 (%s): %s", aladin_id, exc)

    if not detail.get("toc"):
        for url in ajax_urls.get("toc", []):
            try:
                r_toc = session.get(url, headers=ajax_headers, timeout=_REQUEST_TIMEOUT)
                if r_toc.status_code != 200:
                    continue
                toc_text = _parse_aladin_contents_fragment(
                    r_toc.content.decode("utf-8", errors="replace"),
                    section_kind="toc",
                )
                if toc_text:
                    detail["toc"] = toc_text
                    break
            except Exception as exc:
                logger.debug("알라딘 목차 AJAX 조회 실패 (%s): %s", aladin_id, exc)

    if not detail.get("author_bio"):
        for url in ajax_urls.get("author_bio", []):
            try:
                r_bio = session.get(url, headers=ajax_headers, timeout=_REQUEST_TIMEOUT)
                if r_bio.status_code != 200:
                    continue
                bio_text = _parse_aladin_contents_fragment(
                    r_bio.content.decode("utf-8", errors="replace"),
                    section_kind="author_bio",
                )
                if bio_text:
                    detail["author_bio"] = bio_text
                    break
            except Exception as exc:
                logger.debug("알라딘 저자소개 AJAX 조회 실패 (%s): %s", aladin_id, exc)

    return detail


def _year_bucket(record: dict) -> str:
    year = record.get("year")
    if isinstance(year, int) and 1990 <= year <= 2035:
        return str(year)
    published = (record.get("published") or "")[:4]
    if published.isdigit():
        return published
    return "unknown"


def load_year_details(year: str, details_dir: Path = DEFAULT_DETAILS_DIR) -> Dict[str, dict]:
    path = details_dir / f"{year}.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        details = data.get("details", {})
        return details if isinstance(details, dict) else {}
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("상세 파일 읽기 실패 (%s): %s", path, exc)
        return {}


def save_year_details(
    year: str,
    details: Dict[str, dict],
    details_dir: Path = DEFAULT_DETAILS_DIR,
) -> None:
    """연도별 상세 JSON(docs/data/details/{year}.json)을 원자적으로 저장."""
    details_dir.mkdir(parents=True, exist_ok=True)
    path = details_dir / f"{year}.json"
    ordered = {k: details[k] for k in sorted(details.keys())}
    payload = {
        "year": int(year) if year.isdigit() else year,
        "updated_at": datetime.now(KST).isoformat(timespec="seconds"),
        "total": len(ordered),
        "details": ordered,
    }
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        dir=details_dir,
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


def enrich_missing_details(
    archive_path: Path = DEFAULT_ARCHIVE_PATH,
    details_dir: Path = DEFAULT_DETAILS_DIR,
    max_books: int = 20,
    target_year: Optional[int] = None,
    force: bool = False,
    save_every: int = 25,
) -> int:
    """아카이브 도서 중 상세 정보가 누락된 항목을 수집해 연도별 JSON에 저장. 갱신 건수 반환."""
    records = load_archive(archive_path)
    if not records:
        return 0

    by_year_cache: Dict[str, Dict[str, dict]] = {}
    dirty_years: set[str] = set()
    targets: List[Tuple[str, str, str, str]] = []

    for rec in records:
        aladin_id = (rec.get("aladin_id") or "").strip()
        if not aladin_id:
            continue
        yb = _year_bucket(rec)
        if target_year is not None and yb != str(target_year):
            continue
        if yb not in by_year_cache:
            by_year_cache[yb] = load_year_details(yb, details_dir=details_dir)
        dkey = detail_key_for_record(rec)
        if not force and dkey in by_year_cache[yb]:
            continue
        targets.append((yb, dkey, aladin_id, rec.get("title", "")))

    if max_books > 0:
        targets = targets[:max_books]

    if not targets:
        logger.info("상세 정보 보강 대상 없음.")
        sync_archive_tags(archive_path=archive_path, details_dir=details_dir)
        return 0

    total = len(targets)
    logger.info("도서 상세 정보 수집 시작: %d건", total)
    updated = 0
    failed = 0

    import sys

    use_tty_bar = sys.stderr.isatty() and total > 1
    started_at = time.monotonic()

    def _fmt_sec(sec: float) -> str:
        s = max(0, int(sec))
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    def _draw_bar(done: int, cur_title: str) -> None:
        if not use_tty_bar:
            return
        ratio = done / total
        width = 24
        filled = int(width * ratio)
        bar = "#" * filled + "-" * (width - filled)
        elapsed = time.monotonic() - started_at
        eta = (elapsed / done) * (total - done) if done > 0 else 0.0
        short_title = (cur_title[:20] + "…") if len(cur_title) > 21 else cur_title
        line = (
            f"\r[{bar}] {done}/{total} ({ratio * 100:5.1f}%) "
            f"| 성공 {updated} 실패 {failed} "
            f"| {_fmt_sec(elapsed)}<{_fmt_sec(eta)} | {short_title}"
        )
        sys.stderr.write(line.ljust(105))
        sys.stderr.flush()

    with _make_detail_session() as session:
        for idx, (yb, dkey, aladin_id, title) in enumerate(targets, start=1):
            try:
                detail = fetch_book_detail(aladin_id, session)
                if detail:
                    by_year_cache[yb][dkey] = detail
                    dirty_years.add(yb)
                    updated += 1
            except Exception as exc:
                failed += 1
                if use_tty_bar:
                    sys.stderr.write("\n")
                logger.warning("상세 수집 실패 [%s] %s: %s", aladin_id, title, exc)

            _draw_bar(idx, title)

            if save_every > 0 and updated > 0 and idx % save_every == 0:
                for y in list(dirty_years):
                    save_year_details(y, by_year_cache[y], details_dir=details_dir)
                dirty_years.clear()
                if not use_tty_bar:
                    logger.info("중간 저장 완료: %d/%d (성공 %d / 실패 %d)", idx, total, updated, failed)

            if idx < total:
                time.sleep(_DETAIL_DELAY_SECONDS)

    if use_tty_bar:
        sys.stderr.write("\n")
        sys.stderr.flush()

    for y in dirty_years:
        save_year_details(y, by_year_cache[y], details_dir=details_dir)

    if updated > 0:
        sync_archive_tags(archive_path=archive_path, details_dir=details_dir)

    logger.info("도서 상세 정보 수집 완료: 성공 %d건 / 실패 %d건", updated, failed)
    return updated


def sync_archive_tags(
    archive_path: Path = DEFAULT_ARCHIVE_PATH,
    details_dir: Path = DEFAULT_DETAILS_DIR,
    overrides_path: Path = DEFAULT_TAG_OVERRIDES_PATH,
) -> int:
    """연도별 상세 파일의 공식 categories와 도서 제목·예외 사전을 2단 분류(tags/sub_tag)로 동기화."""
    records = load_archive(archive_path)
    if not records:
        return 0
    overrides = load_tag_overrides(overrides_path)
    cache: Dict[str, dict] = {}
    changed = 0
    for rec in records:
        dkey = detail_key_for_record(rec)
        yb = _year_bucket(rec)
        if yb not in cache:
            cache[yb] = load_year_details(yb, details_dir=details_dir)
        detail = cache[yb].get(dkey) or {}

        detail_pub = (detail.get("published_date") or "").strip()
        cur_sort = (rec.get("sort_date") or "").strip()
        if (
            len(detail_pub) == 10
            and detail_pub[4] == "-"
            and detail_pub[7] == "-"
            and (
                not cur_sort
                or (
                    cur_sort.endswith("-01")
                    and detail_pub[:7] == cur_sort[:7]
                    and detail_pub != cur_sort
                )
            )
        ):
            rec["sort_date"] = detail_pub
            changed += 1

        if dkey in overrides:
            top_tag, sub_tag = overrides[dkey]
        else:
            cats = detail.get("categories") or []
            if not cats:
                continue
            top_tag, sub_tag = classify_book_topic(rec.get("title", ""), cats)
        new_tags = [top_tag]
        if rec.get("tags") != new_tags or rec.get("sub_tag") != sub_tag:
            rec["tags"] = new_tags
            rec["sub_tag"] = sub_tag
            changed += 1
    if changed:
        records.sort(
            key=lambda r: (
                r.get("sort_date", ""),
                r.get("discovered_at", ""),
                r.get("title", ""),
            ),
            reverse=True,
        )
        save_archive(records, path=archive_path)
        logger.info("아카이브 주제 태그 동기화 완료: %d건 갱신", changed)
    return changed


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="알라딘 도서 상세 정보(소개·목차·서지)를 수집합니다.")
    parser.add_argument(
        "--all",
        action="store_true",
        help="누락된 전체 도서 상세 정보를 제한 없이 수집합니다.",
    )
    parser.add_argument(
        "--max-books",
        type=int,
        default=30,
        help="한 번에 수집할 최대 도서 수 (--all 지정 시 무시).",
    )
    parser.add_argument(
        "--year",
        type=int,
        default=None,
        help="특정 출간 연도만 수집 (예: --year 2026).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="이미 수집된 도서도 덮어써서 재수집합니다.",
    )
    args = parser.parse_args()
    limit = 0 if args.all else max(args.max_books, 1)
    enrich_missing_details(
        max_books=limit,
        target_year=args.year,
        force=args.force,
    )


if __name__ == "__main__":
    main()
