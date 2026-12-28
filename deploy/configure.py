"""Generate URL-safe local credentials. Never replace an existing volume's credentials."""
import os
import secrets
from pathlib import Path


def credentials():
    return {key: secrets.token_hex(32) for key in ("FINAGENT_ADMIN_PASSWORD", "FINAGENT_DB_PASSWORD")}


if __name__ == "__main__":
    path = Path(__file__).resolve().parents[1] / ".compose.env"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise SystemExit("Existing .compose.env left unchanged") from None
    with os.fdopen(fd, "w") as f:
        for key, value in credentials().items():
            print(f"{key}={value}", file=f)
    print("Created .compose.env. Keep it with the database volume.")
