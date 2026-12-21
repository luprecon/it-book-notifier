# IT Book Notifier

주요 IT 출판사 8곳(제이펍, 인사이트, 한빛미디어, 한빛아카데미, 길벗, 위키북스, 프리렉, 에이콘출판)의 신간을 매일 밤 10시(KST)에 확인하고, 새로 올라온 책이 있으면 **디스코드 웹훅**으로 알림을 보내는 GitHub Actions 기반 배치 프로젝트입니다.

## 프로젝트 구조

- `config.py`: 모니터링할 8개 출판사 URL, 파서 종류, 강조 키워드(`HIGHLIGHT_KEYWORDS`), 제외 키워드(`EXCLUDE_KEYWORDS`), HTTP 재시도/타임아웃 설정
- `scrapers.py`: 출판사별 RSS 및 웹 페이지 수집기 (재시도 세션, URL percent-encoding 정규화, 키워드 경계 매칭, 제외 필터, 헬스체크 경고 생성)
- `notifier.py`: 디스코드 Embed 메시지 포맷 및 전송 (관심 키워드 상단 정렬 + `⭐` 표시, 10건 단위 분할 전송, 429 재시도, 수집 실패/0건 경고 전송)
- `state.py` / `seen_books.json`: 중복 알림 방지용 최신순 상태 관리 (원자적 저장)
- `main.py`: 실행 엔트리포인트 (`--dry-run`, `--init-state`, `--limit` 지원)
- `tests/test_pipeline.py`: 키워드 매칭, 제외 필터, URL 정규화, 상태 저장 순서, 헬스체크, 알림 가드 단위 테스트
- `.github/workflows/check_books.yml`: 매일 밤 10시 KST 자동 실행 및 상태 파일 자동 커밋 (`concurrency`·`timeout-minutes` 적용)

## 빠른 시작

### 1. 로컬에서 테스트

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 단위 테스트 실행
python -m unittest discover -s tests -v

# 알림 전송 없이 수집 결과만 미리 확인
python main.py --dry-run

# 첫 실행 시 기존 도서를 모두 '이미 본 책'으로 등록 (대량 알림 방지)
python main.py --init-state
```

### 2. Discord Webhook 등록

1. 디스코드 채널 설정 → **연동** → **웹후크** → **새 웹후크** 생성 후 URL 복사
2. GitHub 저장소 **Settings** → **Secrets and variables** → **Actions** → **New repository secret**
3. Name: `DISCORD_WEBHOOK_URL`, Secret: 복사한 웹훅 URL 붙여넣기

> **보안 주의**: 웹훅 URL은 코드, `.env`, 커밋 히스토리에 절대 포함하지 말고 GitHub Repository Secrets에만 등록하세요.

### 3. 원격 저장소 푸시 및 수동 실행 테스트

```powershell
git push -u origin main
```

푸시 후 GitHub 저장소의 **Actions** 탭 → **Check New IT Books** → **Run workflow**를 눌러 수동 실행으로 정상 동작을 확인할 수 있습니다.

## 참고

- 한빛미디어·길벗·위키북스·에이콘출판 등 HTML 파싱 대상 출판사는 사이트 구조 변경에 따라 `scrapers.py`의 CSS 선택자 조정이 필요할 수 있으며, 예외 발생 또는 원본 수집 0건 시 디스코드로 헬스체크 경고가 전송됩니다.
- 관심 키워드는 `config.py`의 `HIGHLIGHT_KEYWORDS`, 제외 키워드는 `EXCLUDE_KEYWORDS`에서 자유롭게 추가/수정하세요.
