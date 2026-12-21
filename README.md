# IT Book Notifier

주요 IT 출판사 신간을 매일 밤 10시(KST)에 확인해 디스코드 웹훅으로 알려주는 GitHub Actions 봇입니다.

## 대상 출판사 (10곳 / 11개 피드)

제이펍 · 인사이트 · 한빛미디어 · 한빛아카데미 · 길벗(IT전문서·IT대학교재) · 위키북스 · 프리렉 · 에이콘출판(알라딘) · 이지스퍼블리싱 · 책만

## 파일 구성

- `config.py`: 출판사 목록, 제외 키워드(`EXCLUDE_KEYWORDS`), 요청 설정
- `scrapers.py`: 출판사별 신간 수집 및 필터링
- `notifier.py`: 디스코드 알림 및 수집 실패 경고 전송
- `state.py` / `seen_books.json`: 중복 알림 방지 상태 저장
- `main.py`: 실행 진입점 (`--dry-run`, `--init-state`, `--limit`)
- `.github/workflows/check_books.yml`: 매일 밤 10시(KST) 자동 실행

## 실행

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python main.py --dry-run    # 전송 없이 확인
python main.py --init-state # 현재 목록 기준선 저장
```

GitHub Repository Secrets에 `DISCORD_WEBHOOK_URL`을 등록하면 Actions가 자동으로 실행됩니다.
