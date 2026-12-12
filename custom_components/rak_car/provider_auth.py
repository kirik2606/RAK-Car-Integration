"""Authentication for the documented external cloud APIs.

No secrets in logs; no redirects; no retry of a challenge or command.
StarLine challenge fields follow the official API and the HA Core flow.
"""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import md5, sha1
from http.cookies import SimpleCookie
from time import time
from urllib.parse import urlsplit, urlunsplit

from aiohttp import BasicAuth

from .http_transport import AccessDenied, CloudError, CloudHTTP, InvalidCredentials, TokenRejected

STAR_ID = "https://id.starline.ru/apiV3/"
STAR_API = "https://developer.starline.ru/json/"
ZONT_API = "https://my.zont.online/api/"


def star_code(value):
    """Validate documented response status without leaking the response."""
    try:
        code = int(value["code"])
    except (KeyError, ValueError, TypeError):
        raise CloudError("Unexpected StarLine response") from None
    if code == 401:
        raise TokenRejected("StarLine authentication rejected")
    if code == 403:
        raise AccessDenied("StarLine access denied")
    if code == 429:
        raise CloudError("StarLine request limit", 3600)
    if code != 200:
        raise CloudError("StarLine request rejected")


def captcha_link(value):
    """Only show a server-provided CAPTCHA on the documented identity host."""
    if not isinstance(value, str):
        raise CloudError("CAPTCHA link missing")
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or url.netloc != "id.starline.ru"
            or not url.path.startswith("/apiV3/captcha/") or url.fragment):
        raise CloudError("Unrecognized CAPTCHA link")
    return urlunsplit(("https", url.netloc, url.path, url.query, ""))


class StarlineAuth:
    def __init__(self, session):
        self.http = CloudHTTP(session)

    async def application(self, app_id, app_secret):
        digest = md5(app_secret.encode("utf-8"), usedforsecurity=False).hexdigest()
        result, _ = await self.http.request("GET", STAR_ID + "application/getCode",
                                            params={"appId": app_id, "secret": digest})
        if result.get("state") not in (1, "1"):
            raise InvalidCredentials("Application authorization rejected")
        code = result.get("desc", {}).get("code")
        if not isinstance(code, str) or not code:
            raise CloudError("Application challenge missing")
        digest = md5((app_secret + code).encode("utf-8"), usedforsecurity=False).hexdigest()
        result, _ = await self.http.request("GET", STAR_ID + "application/getToken",
                                            params={"appId": app_id, "secret": digest})
        if result.get("state") not in (1, "1"):
            raise InvalidCredentials("Application authorization rejected")
        token = result.get("desc", {}).get("token")
        if not isinstance(token, str) or not token:
            raise CloudError("Application token missing")
        return token

    async def login(self, app_token, username, password, sms=None, captcha_sid=None, captcha_code=None):
        data = {"login": username, "pass": sha1(password.encode("utf-8"), usedforsecurity=False).hexdigest()}
        if sms is not None:
            data["smsCode"] = sms
        if captcha_sid is not None and captcha_code is not None:
            data.update(captchaSid=captcha_sid, captchaCode=captcha_code)
        result, _ = await self.http.request("POST", STAR_ID + "user/login",
                                            headers={"token": app_token}, data=data)
        desc = result.get("desc")
        if not isinstance(desc, dict):
            raise InvalidCredentials("User authorization rejected")
        if result.get("state") in (1, "1") and isinstance(desc.get("user_token"), str) and desc["user_token"]:
            return "complete", desc["user_token"]
        if isinstance(desc.get("captchaSid"), str) and desc["captchaSid"]:
            return "captcha", (desc["captchaSid"], captcha_link(desc.get("captchaImg")))
        if desc.get("message") == "Need confirmation" or "phone" in desc:
            return "mfa", None
        raise InvalidCredentials("User authorization rejected")

    async def exchange(self, slid):
        result, headers = await self.http.request("POST", STAR_API + "v2/auth.slid",
                                                  json={"slid_token": slid})
        star_code(result)
        cookies = SimpleCookie()
        for header in headers.getall("Set-Cookie", []):
            cookies.load(header)
        cookie = cookies.get("slnet")
        if not cookie or not cookie.value or not str(result.get("user_id", "")).isdigit():
            raise CloudError("StarLine session missing")
        expires = time() + 4 * 3600  # Conservative fallback if the server omits expiry.
        if cookie["max-age"]:
            try:
                expires = time() + int(cookie["max-age"])
            except ValueError:
                pass
        elif cookie["expires"]:
            try:
                date = parsedate_to_datetime(cookie["expires"])
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                expires = date.timestamp()
            except (TypeError, ValueError, OverflowError):
                pass
        return {"slid": slid, "slnet": cookie.value, "user_id": str(result["user_id"]),
                "expires": expires}


async def zont_token(session, username, password, client_email):
    """Request a token with the manufacturer's documented Basic-auth method."""
    result, _ = await CloudHTTP(session).request(
        "POST", ZONT_API + "get_authtoken",
        auth=BasicAuth(username, password),
        headers={"X-ZONT-Client": client_email},
        json={"client_name": "RAK Car Integration"},
    )
    token = result.get("token")
    if result.get("ok") is False or not isinstance(token, str) or not token:
        raise InvalidCredentials("ZONT token request rejected")
    return token
