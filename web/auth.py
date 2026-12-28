"""Same-origin browser sessions. Local compatibility stays in the server adapter."""
from collections import deque
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr

from src.settings import web_origin
from src.storage import accounts

COOKIE = "finagent_session"
_attempts: deque[tuple[float, str]] = deque(maxlen=1024)
_lock = Lock()


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=48)
    password: SecretStr = Field(min_length=1, max_length=256)


def same_origin(request: Request):
    origin = web_origin()
    if request.headers.get("host") != urlsplit(origin).netloc:
        raise HTTPException(403, "站点地址不匹配")
    source = request.headers.get("origin")
    if source != origin:
        # Same-origin EventSource GET can omit Origin. No navigations or forms.
        if not (source is None and request.method == "GET"
                and request.headers.get("sec-fetch-site") == "same-origin"
                and request.headers.get("sec-fetch-mode") == "cors"
                and "text/event-stream" in request.headers.get("accept", "")):
            raise HTTPException(403, "请通过本站操作")


def throttle(request: Request):
    address = request.client.host if request.client else "unknown"
    with _lock:
        now = monotonic()
        while _attempts and _attempts[0][0] <= now-60:
            _attempts.popleft()
        if len(_attempts) == _attempts.maxlen or sum(ip == address for _,ip in _attempts) >= 10:
            raise HTTPException(429, "请稍后重试", headers={"Retry-After":"60"})
        _attempts.append((now,address))


def login(request: Request, body: Login, response: Response):
    same_origin(request)
    throttle(request)
    principal = accounts.authenticate(body.username,body.password.get_secret_value())
    if principal is None:
        raise HTTPException(401, "用户名或密码错误")
    old = request.cookies.get(COOKIE)
    if old:
        accounts.revoke(old)
    response.set_cookie(COOKIE, accounts.issue_session(principal), path="/api",
                        max_age=accounts.SESSION_SECONDS, httponly=True,
                        secure=web_origin().startswith("https://"), samesite="strict")
    return {"username":principal.username,"role":principal.role}


def require_session(request: Request):
    if request.method != "GET" or request.url.path in {"/api/analyze","/api/stop"}:
        same_origin(request)
    token = request.cookies.get(COOKIE,"")
    user = accounts.resolve(token)
    if user is None:
        raise HTTPException(401, "请先登录")
    return user


def logout(request: Request, response: Response):
    same_origin(request)
    accounts.revoke(request.cookies.get(COOKIE,""))
    response.delete_cookie(COOKIE, path="/api", httponly=True,
                           secure=web_origin().startswith("https://"), samesite="strict")
    return {"ok": True}
