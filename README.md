# IT Book Notifier

주요 IT 출판사 10곳의 신간을 매일 밤 10시(KST)에 알라딘 기준으로 수집해 디스코드 웹훅으로 알리고, **2022년 이후 신간 아카이브**를 GitHub Pages에 자동 배포하는 프로젝트입니다.

- **아카이브 사이트**: https://luprecon.github.io/it-book-notifier/

## 대상 출판사

길벗 · 에이콘출판 · 위키북스 · 이지스퍼블리싱 · 인사이트 · 제이펍 · 책만 · 프리렉 · 한빛미디어 · 한빛아카데미

## 파일 구성

- `config.py`: 출판사별 알라딘 피드 목록, 제외 키워드(`EXCLUDE_KEYWORDS`), 요청 설정
- `scrapers.py`: 알라딘 컴퓨터/모바일 신간 및 고해상도 표지(`cover500`) 수집·필터링
- `archive.py` / `docs/data/books.json`: 아카이브 중복 제거·병합 및 목록 저장소
- `book_details.py` / `docs/data/details/{year}.json`: 알라딘 도서 상세(저자·정가·쪽수·ISBN·책 소개·목차) 수집 및 연도별 저장소
- `store_links.py`: 교보문고·예스24·알라딘 상품 ID 매칭 및 표지·출간월 자동 보강
- `backfill.py`: 2022년~현재 과거 목록 및 상세 정보 일괄 수집 스크립트
- `notifier.py`: 디스코드 신간 알림(표지·서점 링크 포함) 및 수집 실패 경고 전송
- `state.py` / `seen_books.json`: 중복 알림 방지 상태 저장
- `main.py`: 실행 진입점 (`--dry-run`, `--init-state`, `--limit`)
- `docs/`: GitHub Pages 정적 웹 아카이브 (`index.html`, `styles.css`, `app.js`, `favicon.png`) — 도서 클릭 시 상세 팝업(소개·목차·3사 서점 버튼) 표시
- `.github/workflows/check_books.yml`: 매일 밤 10시(KST) 자동 수집·알림·배포 (일요일 자가 점검 포함)

## 실행

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python main.py --dry-run             # 전송 없이 수집 결과 확인
python main.py --init-state          # 현재 목록 기준선 저장 (seen_books.json 동기화)
python backfill.py                   # 2022년~현재 과거 목록 일괄 수집
python backfill.py --details-only    # 기존 아카이브 전체 도서 상세(소개·목차) 일괄 수집
python book_details.py --all         # 누락된 도서 상세 정보만 전체 수집
python store_links.py --health-check # 깨진 표지·빈 서점 ID 점검 및 보강
```

GitHub Repository Secrets에 `DISCORD_WEBHOOK_URL`을 등록하면 Actions가 자동으로 실행됩니다.
