"""Process settings. AnalysisConfig remains scoped to a single invocation."""
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

import dotenv


def load_environment() -> None:
    # Preserve the existing local .env precedence for CLI and web.
    dotenv.load_dotenv(dotenv_path=Path(__file__).resolve().parents[1] / ".env", override=True)


@dataclass(frozen=True)
class WebSettings:
    api_token: str = field(repr=False)
    concurrent_analyses: int
    job_ttl: int
    stream_timeout: int

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "WebSettings":
        env = os.environ if env is None else env

        def positive(key: str, default: int) -> int:
            try:
                value = int(env.get(key, str(default)))
                if value > 0:
                    return value
            except ValueError:
                pass
            raise ValueError(f"{key} must be a positive integer")

        return cls(
            env.get("API_TOKEN", "").strip(),
            positive("MAX_CONCURRENT_ANALYSES", 3),
            positive("JOB_TTL_SECONDS", 1800),
            positive("MAX_STREAM_SECONDS", 600),
        )


def accounts_enabled() -> bool:
    mode = os.getenv("FINAGENT_AUTH_MODE", "local")
    if mode not in {"local", "accounts"}:
        raise ValueError("FINAGENT_AUTH_MODE must be local or accounts")
    if mode == "accounts" and not os.getenv("FINAGENT_DATABASE_URL", "").strip():
        raise ValueError("Account mode requires FINAGENT_DATABASE_URL")
    return mode == "accounts"


def web_origin() -> str:
    from urllib.parse import urlsplit

    origin = os.getenv("FINAGENT_ORIGIN", "http://localhost:8899").rstrip("/")
    url = urlsplit(origin)
    if (not url.hostname or url.username or url.password or url.path or url.query or url.fragment
            or not (url.scheme == "https" or (
                url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}))):
        raise ValueError("Use an HTTPS origin or a loopback HTTP origin")
    return origin
