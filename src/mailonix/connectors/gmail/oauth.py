"""GmailAuth: Google OAuth 2.0 ka raasta (B2b), `httpx` se.

Do hisse:
1. Hamari app ki pehchan: Google Cloud se download ki hui client JSON (`GOOGLE_OAUTH_CLIENT_FILE`).
   "installed" (Desktop app, rehearsal) ya "web" (Web application, live). Dono ek hi tareeqe se sambhalte hain.
2. Har user ki ijazat: user "Allow" dabata hai, hamein code milta hai, code ke badle refresh token.
   Refresh token se jab chahein naya access token (1 ghanta chalta hai).

Rehearsal mein ijazat ka raasta "loopback" hai: script laptop par ek chhota sa web server kholti hai
(127.0.0.1, koi khaali port), browser Google ka page kholta hai, aur Google code isi chhote server ko
wapas bhejta hai. PKCE (code_verifier/challenge) lagaya hai taake beech mein koi code chura kar istemal na kar sake.
Live mein yahi kaam portal ka "Connect Gmail" button aur API ka callback karega (B3).
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from pathlib import Path

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"


class GmailConfigError(RuntimeError):
    """Settings ya client file mein kami; saaf paighaam ke saath."""


class ReauthRequired(RuntimeError):
    """Refresh token kaam nahi karta (khatam, wapas liya, ya testing mode ke 7 din). User dobara jore."""


@dataclass(frozen=True)
class OAuthClient:
    client_id: str
    client_secret: str
    kind: str              # "installed" (Desktop) ya "web"
    token_uri: str = TOKEN_URL


def load_client(path: Path) -> OAuthClient:
    if not path.exists():
        raise GmailConfigError(
            f"OAuth client file nahi mili: {path.resolve()}. Google Cloud > Google Auth Platform > Clients se "
            "JSON download karo aur GOOGLE_OAUTH_CLIENT_FILE mein us ka raasta do (repo ke bahar)."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    kind = "installed" if "installed" in data else "web" if "web" in data else None
    if kind is None:
        raise GmailConfigError(f"{path.name} Google ki OAuth client file nahi lagti ('installed' ya 'web' nahi mila)")
    c = data[kind]
    return OAuthClient(c["client_id"], c.get("client_secret", ""), kind, c.get("token_uri", TOKEN_URL))


@dataclass(frozen=True)
class Pkce:
    verifier: str
    challenge: str


def make_pkce() -> Pkce:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return Pkce(verifier, challenge)


def build_auth_url(client: OAuthClient, redirect_uri: str, scopes: list[str], state: str, pkce: Pkce,
                   login_hint: str | None = None) -> str:
    params = {
        "client_id": client.client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "access_type": "offline",     # refresh token chahiye
        "prompt": "consent",          # har dafa refresh token mile (dobara jorne par bhi)
        "state": state,
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


@dataclass(frozen=True)
class Tokens:
    access_token: str
    expires_at: float          # time.time() wala waqt
    refresh_token: str | None
    scope: str


async def exchange_code(http: httpx.AsyncClient, client: OAuthClient, code: str, redirect_uri: str,
                        pkce: Pkce) -> Tokens:
    data = await _token_call(http, client, {
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
        "code_verifier": pkce.verifier,
    })
    if not data.get("refresh_token"):
        raise GmailConfigError("Google ne refresh token nahi diya. Dobara jorein (prompt=consent laga hai).")
    return Tokens(data["access_token"], time.time() + float(data.get("expires_in", 3600)),
                  data["refresh_token"], data.get("scope", ""))


async def refresh_access_token(http: httpx.AsyncClient, client: OAuthClient, refresh_token: str) -> Tokens:
    data = await _token_call(http, client, {"grant_type": "refresh_token", "refresh_token": refresh_token})
    return Tokens(data["access_token"], time.time() + float(data.get("expires_in", 3600)),
                  data.get("refresh_token"), data.get("scope", ""))


async def _token_call(http: httpx.AsyncClient, client: OAuthClient, form: dict[str, str]) -> dict:
    form = {**form, "client_id": client.client_id}
    if client.client_secret:
        form["client_secret"] = client.client_secret
    resp = await http.post(client.token_uri, data=form)
    try:
        error = resp.json().get("error") if resp.status_code >= 400 else None
    except ValueError:
        error = None
    if error == "invalid_grant":
        raise ReauthRequired("Google ne token qubool nahi kiya (invalid_grant): mailbox dobara jorein")
    if resp.status_code >= 400:
        raise GmailConfigError(f"Google token endpoint: {resp.status_code} {resp.text[:300]}")
    return resp.json()


class AccessTokenProvider:
    """Refresh token se access token banata aur khatam hone se pehle naya leta hai."""

    def __init__(self, http: httpx.AsyncClient, client: OAuthClient, refresh_token: str) -> None:
        self._http, self._client, self._refresh = http, client, refresh_token
        self._token: str | None = None
        self._expires_at = 0.0

    async def get(self, force: bool = False) -> str:
        if force or self._token is None or time.time() > self._expires_at - 60:
            t = await refresh_access_token(self._http, self._client, self._refresh)
            self._token, self._expires_at = t.access_token, t.expires_at
        return self._token


# ---- Rehearsal: loopback (laptop par chhota server jo Google ka code pakarta hai) ----

@dataclass(frozen=True)
class LoopbackResult:
    code: str
    redirect_uri: str


def run_loopback_consent(client: OAuthClient, scopes: list[str], pkce: Pkce, login_hint: str | None = None,
                         timeout_seconds: float = 300, open_browser: bool = True) -> LoopbackResult:
    if client.kind != "installed":
        raise GmailConfigError("Loopback (script) ke liye Desktop app wala client chahiye; yeh 'web' client hai")
    state = secrets.token_urlsafe(24)
    got: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 5   # browser ka khaali (speculative) connection server ko na atkaye

        def do_GET(self):  # noqa: N802 (http.server ka naam)
            if "code" in got or "error" in got:     # jawab pehle mil chuka (maslan favicon ki request)
                self.send_response(204)
                self.end_headers()
                return
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got and got.get("state") == state
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Mailonix: Gmail jur gaya. Yeh tab band kar dein." if ok else "Mailonix: kuch ghalat hua, terminal dekhein."
            self.wfile.write(f"<html><body><h3>{msg}</h3></body></html>".encode())

        def log_message(self, *a):   # terminal mein shor nahi
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect_uri = f"http://127.0.0.1:{server.server_address[1]}/"
    url = build_auth_url(client, redirect_uri, scopes, state, pkce, login_hint)
    print("Browser mein Google ka page khul raha hai. Na khule to yeh link khud kholein:\n" + url + "\n")
    if open_browser:
        webbrowser.open(url)
    server.timeout = 1
    deadline = time.time() + timeout_seconds
    try:
        while "code" not in got and "error" not in got and time.time() < deadline:
            server.handle_request()          # ek request ya 1 s; phir dobara dekho
    finally:
        server.server_close()
    if "error" in got:
        raise GmailConfigError(f"Google ne ijazat nahi di: {got['error']}")
    if got.get("state") != state or "code" not in got:
        raise GmailConfigError("Google se code nahi aaya (waqt khatam ya state ghalat)")
    return LoopbackResult(got["code"], redirect_uri)
