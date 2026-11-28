"""Server-only environment configuration. Secrets never enter frontend config."""

from dataclasses import dataclass, field
import os
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    data_dsn: str = field(repr=False)
    model: str | None = None
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = None
    cors_origins: tuple[str, ...] = ()
    search_pool_size: int = 4
    internal_api_token: str | None = field(default=None, repr=False)
    cloudflare_gateway_id: str | None = None

    def __post_init__(self):
        if not self.data_dsn.strip():
            raise ValueError("SUPPORT_DATA_DSN is required")
        if bool(self.model) != bool(self.api_key):
            raise ValueError("Set both SUPPORT_LLM_MODEL and SUPPORT_LLM_API_KEY, or neither")
        if self.search_pool_size < 1:
            raise ValueError("SUPPORT_SEARCH_POOL_SIZE must be positive")
        for origin in self.cors_origins:
            url = urlsplit(origin)
            if (url.scheme not in {"http", "https"} or not url.netloc or url.path or
                    url.query or url.fragment or url.username or url.password):
                raise ValueError("SUPPORT_CORS_ORIGINS must contain explicit HTTP(S) origins")

    @classmethod
    def from_env(cls):
        return cls(
            data_dsn=os.environ.get("SUPPORT_DATA_DSN", ""),
            model=os.environ.get("SUPPORT_LLM_MODEL") or None,
            api_key=os.environ.get("SUPPORT_LLM_API_KEY") or None,
            internal_api_token=os.environ.get("SUPPORT_INTERNAL_API_TOKEN") or None,
            base_url=os.environ.get("SUPPORT_LLM_BASE_URL") or None,
            cloudflare_gateway_id=os.environ.get("SUPPORT_LLM_CLOUDFLARE_GATEWAY_ID") or None,
            cors_origins=tuple(x.strip() for x in os.environ.get("SUPPORT_CORS_ORIGINS", "").split(",") if x.strip()),
            search_pool_size=int(os.environ.get("SUPPORT_SEARCH_POOL_SIZE", "4")),
        )
