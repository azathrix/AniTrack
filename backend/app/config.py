from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from . import VERSION


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ANITRICK_")
    config_dir: Path = Path("data/config")
    allowed_roots: str = "/data"
    static_dir: Path = Path("frontend/dist")
    resolver_url: str = ""
    resolver_token: str = ""
    rule_catalog_url: str = "https://raw.githubusercontent.com/Predidit/KazumiRules/main/index.json"
    secure_cookie: bool = False
    scheduler: bool = True
    user_agent: str = f"AniTrack/{VERSION} (media manager)"

    @property
    def roots(self) -> list[Path]:
        return [Path(p).resolve() for p in self.allowed_roots.split(";") if p]


@lru_cache
def settings() -> Settings:
    return Settings()

