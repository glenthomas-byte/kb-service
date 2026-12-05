"""Sign in with Google (D-057 step 2): Google only tells the memory who the person is (openid, email, profile —
nothing else is asked for). The standard authorisation-code flow with PKCE:

1. /auth/google/start makes a random `state`, `nonce` and PKCE verifier, keeps them in a short-lived signed cookie
   (auth.session_secret signs it) and sends the browser to Google.
2. Google sends the browser back to /auth/google/callback with a code; the state must match the cookie's.
3. The code (with the verifier and the client secret) is exchanged at Google's token address for an ID token,
   whose signature is checked against Google's published keys, and whose issuer, audience, expiry and nonce are
   checked. The email must be one Google has verified.

Settings: auth.google.client_id / client_secret, auth.base_url (the callback is <base_url>/auth/google/callback),
auth.session_secret — secrets in config.local.yaml (git-ignored)."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlencode

import httpx
import jwt

from kb import config
from kb.services.errors import KbError

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
STATE_COOKIE = "kb_google"
STATE_SECONDS = 600
_jwks: jwt.PyJWKClient | None = None


def _setting(*keys: str, what: str) -> str:
    v = config.get("auth", *keys)
    if not v:
        raise KbError("internal", f"auth.{'.'.join(keys)} is not set",
                      f"put {what} in config.local.yaml (see config.local.example.yaml)")
    return str(v)


def client_id() -> str:
    return _setting("google", "client_id", what="the Google client id")


def client_secret() -> str:
    return _setting("google", "client_secret", what="the Google client secret")


def base_url() -> str:
    return str(config.get("auth", "base_url", default="http://localhost:8765")).rstrip("/")


def redirect_uri() -> str:
    return base_url() + "/auth/google/callback"


def secure_cookies() -> bool:
    return base_url().startswith("https://")


# ------------------------------------------------------------------------------------------- the signed state cookie
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(payload: bytes) -> str:
    key = _setting("session_secret", what="a long random session_secret").encode()
    return _b64(hmac.new(key, payload, hashlib.sha256).digest())


def pack(data: dict) -> str:
    body = json.dumps({**data, "exp": int(time.time()) + STATE_SECONDS}, separators=(",", ":")).encode()
    return f"{_b64(body)}.{_sign(body)}"


def unpack(value: str | None) -> dict | None:
    """The cookie's contents when its signature is right and it has not expired; else None."""
    try:
        body_s, sig = (value or "").split(".", 1)
        body = _unb64(body_s)
        if not hmac.compare_digest(sig, _sign(body)):
            return None
        data = json.loads(body)
        return data if data.get("exp", 0) > time.time() else None
    except (ValueError, json.JSONDecodeError):
        return None


# ------------------------------------------------------------------------------------------------- the flow
def start(next_path: str) -> tuple[str, str]:
    """(the Google address to send the browser to, the state cookie's value)."""
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    url = AUTHORIZE_URL + "?" + urlencode({
        "client_id": client_id(), "redirect_uri": redirect_uri(), "response_type": "code",
        "scope": "openid email profile", "state": state, "nonce": nonce, "code_challenge": challenge,
        "code_challenge_method": "S256", "prompt": "select_account"})
    return url, pack({"state": state, "nonce": nonce, "verifier": verifier, "next": next_path})


def exchange_code(code: str, verifier: str) -> str:
    """The ID token for an authorisation code (Google's token address)."""
    try:
        r = httpx.post(TOKEN_URL, timeout=15, data={
            "code": code, "client_id": client_id(), "client_secret": client_secret(),
            "redirect_uri": redirect_uri(), "grant_type": "authorization_code", "code_verifier": verifier})
    except httpx.HTTPError as e:
        raise KbError("internal", f"Google could not be reached ({type(e).__name__})", "try again") from None
    if r.status_code != 200 or "id_token" not in r.json():
        raise KbError("unauthorized", "Google did not accept the sign-in", "start again")
    return r.json()["id_token"]


def _signing_key(token: str):
    global _jwks
    if _jwks is None:
        _jwks = jwt.PyJWKClient(CERTS_URL, cache_keys=True, lifespan=3600)
    return _jwks.get_signing_key_from_jwt(token).key


def verify_id_token(token: str, nonce: str, key=None) -> dict:
    """The ID token's claims, after checking its signature (Google's keys, or `key` in tests), issuer, audience,
    expiry and nonce."""
    try:
        claims = jwt.decode(token, key if key is not None else _signing_key(token), algorithms=["RS256"],
                            audience=client_id(), options={"require": ["iss", "aud", "exp", "iat", "sub"]},
                            leeway=60)
    except jwt.PyJWTError as e:
        raise KbError("unauthorized", f"Google's answer could not be checked ({type(e).__name__})",
                      "start again") from None
    if claims.get("iss") not in ISSUERS:
        raise KbError("unauthorized", "the sign-in did not come from Google", "start again")
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise KbError("unauthorized", "the sign-in did not match this browser", "start again")
    return claims


def identify(code: str, verifier: str, nonce: str) -> dict:
    """Who signed in: {email, name, sub}. The email must be verified by Google."""
    claims = verify_id_token(exchange_code(code, verifier), nonce)
    if not claims.get("email") or claims.get("email_verified") not in (True, "true"):
        raise KbError("forbidden", "Google has not confirmed this email address", "use an address Google verified")
    return {"email": claims["email"].lower(), "name": claims.get("name"), "sub": claims["sub"]}
