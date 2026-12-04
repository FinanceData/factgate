"""설정. 모든 값은 환경변수로 바꿀 수 있다.

FACTGATE_HOME            작업 폴더(DB, 업로드, 반출 묶음, 사용자). 기본 ~/factgate-home
FACTGATE_CONFIG_DIR      민감어 사전·페이크·허용 도메인. 기본 작업 폴더의 config/
                         (처음 실행할 때 패키지에 든 기본값을 복사한다. 업데이트해도 편집 내용이 남는다)
FACTGATE_DECOY_RATIO     진짜 주장 1개당 페이크 수. 기본 0.5 (진짜 2 : 페이크 1)
FACTGATE_MAX_CLAIMS_PER_BUNDLE  반출 묶음 하나의 최대 주장 수. 기본 50
FACTGATE_SEND_INTERVAL_HOURS    묶음을 나눌 때 권장 반출 간격. 기본 24
FACTGATE_SIM_JACCARD     원문 유사도 경고 기준(문자 3-gram 자카드). 기본 0.85
FACTGATE_SIM_COSINE      원문 유사도 경고 기준(임베딩 코사인). 기본 0.92
FACTGATE_PACK_TTL_DAYS   팩트 팩 유효기간. 기본 90
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent  # factgate_internal/ (config/, data/, schemas/를 함께 설치한다)


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass
class Settings:
    home: Path = field(default_factory=lambda: Path(os.environ.get("FACTGATE_HOME") or Path.home() / "factgate-home").expanduser())
    config_dir: Path | None = field(default_factory=lambda: Path(p) if (p := os.environ.get("FACTGATE_CONFIG_DIR")) else None)
    decoy_ratio: float = field(default_factory=lambda: _f("FACTGATE_DECOY_RATIO", 0.5))
    max_claims_per_bundle: int = field(default_factory=lambda: _i("FACTGATE_MAX_CLAIMS_PER_BUNDLE", 50))
    send_interval_hours: int = field(default_factory=lambda: _i("FACTGATE_SEND_INTERVAL_HOURS", 24))
    sim_jaccard: float = field(default_factory=lambda: _f("FACTGATE_SIM_JACCARD", 0.85))
    sim_cosine: float = field(default_factory=lambda: _f("FACTGATE_SIM_COSINE", 0.92))
    pack_ttl_days: int = field(default_factory=lambda: _i("FACTGATE_PACK_TTL_DAYS", 90))

    @property
    def db_path(self) -> Path:
        return self.home / "factgate.db"

    @property
    def users_path(self) -> Path:
        return self.home / "users.toml"

    @property
    def llm_config_path(self) -> Path:
        return self.home / "llm.json"

    @property
    def sessions_path(self) -> Path:
        return self.home / "sessions.json"

    @property
    def uploads_dir(self) -> Path:
        return self.home / "uploads"

    @property
    def outbox_dir(self) -> Path:
        return self.home / "outbox"

    @property
    def inbox_dir(self) -> Path:
        return self.home / "inbox"

    @property
    def config_path(self) -> Path:
        return self.config_dir or self.home / "config"

    @property
    def sensitive_terms_path(self) -> Path:
        return self.config_path / "sensitive_terms.txt"

    @property
    def decoys_path(self) -> Path:
        return self.config_path / "decoys.txt"

    @property
    def allowed_domains_path(self) -> Path:
        return self.config_path / "allowed_domains.txt"

    def ensure_dirs(self) -> None:
        for d in (self.home, self.uploads_dir, self.outbox_dir, self.inbox_dir, self.config_path):
            d.mkdir(parents=True, exist_ok=True)
        # 패키지 안 기본값은 설치·업데이트 때 바뀌므로, 작업 폴더로 한 번만 복사해 그쪽을 고쳐 쓴다
        for f in (PACKAGE_ROOT / "config").glob("*.txt"):
            target = self.config_path / f.name
            if not target.exists():
                shutil.copyfile(f, target)


def read_list(path: Path) -> list[str]:
    """한 줄에 하나, '#'으로 시작하는 줄은 주석."""
    if not path.exists():
        return []
    return [t.strip() for t in path.read_text(encoding="utf-8").splitlines() if t.strip() and not t.strip().startswith("#")]
