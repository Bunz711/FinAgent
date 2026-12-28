"""Account provisioning, password verification and revocable login sessions."""
import argparse
import hashlib
import re
import secrets
from dataclasses import dataclass
from functools import lru_cache
from getpass import getpass
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from sqlalchemy import text

from src.storage.postgres import get_engine

HASHER = PasswordHasher(memory_cost=19456, time_cost=2, parallelism=1)
SESSION_SECONDS = 8 * 3600


@dataclass(frozen=True)
class Principal:
    id: UUID
    username: str
    role: str


@lru_cache(maxsize=1)
def _dummy_hash():
    return HASHER.hash(secrets.token_urlsafe(32))


def create_user(username: str, password: str, role: str = "user") -> Principal:
    name = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,47}", name):
        raise ValueError("用户名需为 3–48 位英文、数字或 _.-，以字母或数字开头")
    if not 15 <= len(password) <= 256:
        raise ValueError("密码长度需为 15–256 个字符")
    if role not in ("user", "admin"):
        raise ValueError("未知角色")
    encoded = HASHER.hash(password)
    with get_engine().begin() as db:
        uid = db.scalar(text("""
            INSERT INTO users(id,issuer,subject) VALUES (:id,'password',:name)
            ON CONFLICT (issuer,subject) DO NOTHING RETURNING id
        """), dict(id=uuid4(), name=name))
        if uid is None:
            raise ValueError("用户名已存在")
        db.execute(text("INSERT INTO credentials(user_id,password_hash,role) VALUES (:id,:pw,:role)"),
                   dict(id=uid, pw=encoded, role=role))
    return Principal(uid, name, role)


def authenticate(username: str, password: str) -> Principal | None:
    with get_engine().connect() as db:
        row = db.execute(text("""
            SELECT u.id,u.subject,c.password_hash,c.role
            FROM users u JOIN credentials c ON u.id=c.user_id
            WHERE u.issuer='password' AND u.subject=:name AND c.enabled
        """), {"name": username.strip().lower()}).one_or_none()
    try:
        HASHER.verify(row.password_hash if row else _dummy_hash(), password)
    except VerifyMismatchError:
        return None
    return Principal(row.id,row.subject,row.role) if row else None


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def issue_session(user: Principal) -> str:
    token = secrets.token_urlsafe(32)
    with get_engine().begin() as db:
        db.execute(text("DELETE FROM sessions WHERE expires_at <= now()"))
        db.execute(text("""
            INSERT INTO sessions(digest,user_id,expires_at)
            VALUES (:digest,:user,now()+make_interval(secs => :ttl))
        """), dict(digest=_digest(token), user=user.id, ttl=SESSION_SECONDS))
    return token


def resolve(token: str) -> Principal | None:
    if not token or len(token)>128:
        return None
    with get_engine().connect() as db:
        row = db.execute(text("""
            SELECT u.id,u.subject,c.role FROM sessions s
            JOIN credentials c USING(user_id) JOIN users u ON u.id=s.user_id
            WHERE s.digest=:digest AND s.expires_at>now() AND c.enabled
        """), dict(digest=_digest(token))).one_or_none()
    return Principal(*row) if row else None


def revoke(token: str) -> None:
    with get_engine().begin() as db:
        db.execute(text("DELETE FROM sessions WHERE digest=:digest"), dict(digest=_digest(token)))


def main():
    parser = argparse.ArgumentParser(description="Create a FinAgent account in the configured database")
    parser.add_argument("username")
    parser.add_argument("--admin",action="store_true")
    args = parser.parse_args()
    password = getpass("设置密码（至少 15 个字符）: ")
    if getpass("确认密码: ") != password:
        parser.error("两次密码不一致")
    try:
        user = create_user(args.username,password,"admin" if args.admin else "user")
    except ValueError as exc:
        parser.error(str(exc))
    print(f"已创建 {user.username} ({user.role})")


if __name__ == "__main__":
    main()
