"""신간 중복 알림 방지용 상태 저장소 (`seen_books.json`).

유지보수 메모:
  - 키는 알라딘 정규 URL(`https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=...`) 기준이며,
    최신순으로 앞에 삽입하고 `MAX_SEEN_KEYS` 초과 시 오래된 항목부터 제거한다.
"""

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Set

from config import MAX_SEEN_KEYS

logger = logging.getLogger(__name__)

DEFAULT_STATE_PATH = Path(__file__).resolve().parent / "seen_books.json"


def load_seen_keys(path: Path = DEFAULT_STATE_PATH) -> List[str]:
    """seen_books.json의 키 목록을 최신순 그대로 반환."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw_keys = data.get("seen_keys", [])
        if not isinstance(raw_keys, list):
            logger.warning("seen_books.json의 seen_keys 형식이 올바르지 않아 빈 목록으로 시작합니다.")
            return []
        return [str(k) for k in raw_keys if isinstance(k, str) and k]
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("seen_books.json 읽기 실패 (%s): 빈 목록으로 시작합니다.", exc)
        return []


def save_seen_keys(
    existing_keys: Iterable[str],
    new_keys: Iterable[str],
    path: Path = DEFAULT_STATE_PATH,
) -> None:
    """최신순 유지 + 중복 제거 후 MAX_SEEN_KEYS개만 원자적으로 저장."""
    merged: List[str] = []
    seen: Set[str] = set()
    for key in list(new_keys) + list(existing_keys):
        if key not in seen:
            seen.add(key)
            merged.append(key)
    merged = merged[:MAX_SEEN_KEYS]

    payload: Dict[str, object] = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "seen_keys": merged,
    }
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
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
