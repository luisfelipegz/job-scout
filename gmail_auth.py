"""Desktop OAuth. No mailbox calls, no account passwords or persisted access tokens."""

import base64
import hashlib
import http.client
import json
import secrets
import tempfile
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
HOME = Path(__file__).resolve().parent / "private/gmail"
RECONNECT = "Gmail access expired or revoked. Reconnect Gmail."


class AuthorizationError(Exception):
    """Only fixed, safe messages may cross the UI boundary."""


def connected(home: Path = HOME) -> bool:
    return (home / "grant.json").is_file()


def disconnect(home: Path = HOME) -> None:
    (home / "grant.json").unlink(missing_ok=True)


def _read(path: Path) -> dict[str, Any]:
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise AuthorizationError("Set Gmail credential file permissions to 600.")
    data: dict[str, Any] = json.loads(path.read_bytes())
    return data


def _client(home: Path) -> dict[str, str]:
    try:
        values = _read(home / "client.json")["installed"]
        return {k: values[k] for k in ("client_id", "client_secret")}
    except (OSError, TypeError, KeyError, ValueError):
        raise AuthorizationError(
            "Configure private/gmail/client.json using the README."
        ) from None


def _exchange(client: dict[str, str], **params: str) -> dict[str, Any]:
    # Fixed origin and no redirect handling, even if the client file supplies URLs.
    with closing(
        http.client.HTTPSConnection("oauth2.googleapis.com", timeout=8)
    ) as conn:
        conn.request(
            "POST",
            "/token",
            urlencode(client | params),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        response = conn.getresponse()
        data: dict[str, Any] = json.loads(response.read(65536))
    if data.get("error") == "invalid_grant":
        raise AuthorizationError(RECONNECT)
    if (
        response.status != 200
        or data.get("scope", "").split() != [SCOPE]
        or not data.get("access_token")
    ):
        raise AuthorizationError(
            "Gmail authorization failed. Check the read-only grant."
        )
    return data


def _save(home: Path, refresh: str) -> None:
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as f:
        path = Path(f.name)
        try:
            f.write(json.dumps({"refresh_token": refresh}).encode())
            f.flush()
            path.replace(home / "grant.json")
        finally:
            path.unlink(missing_ok=True)


def access(home: Path) -> str:
    try:
        refresh = _read(home / "grant.json")["refresh_token"]
        result = _exchange(
            _client(home), grant_type="refresh_token", refresh_token=refresh
        )
        if not connected(home):
            raise AuthorizationError("Gmail disconnected.")
        return str(result["access_token"])
    except AuthorizationError as exc:
        if str(exc) == RECONNECT:
            disconnect(home)
        raise
    except Exception:  # noqa: BLE001 - redact errors from OAuth and browser libraries
        raise AuthorizationError(
            "Gmail token unavailable. Check setup or reconnect."
        ) from None


def authorize(home: Path = HOME) -> None:
    try:
        _authorize(home)
    except AuthorizationError:
        raise
    except Exception:  # noqa: BLE001 - redact errors from OAuth and browser libraries
        raise AuthorizationError(
            "Could not connect Gmail. Check OAuth setup and retry."
        ) from None


def _authorize(home: Path) -> None:
    client = _client(home)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    code = ""

    class Callback(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            nonlocal code
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if (
                self.headers.get("Host") == host
                and url.path == "/callback"
                and query.get("state") == [state]
                and len(query.get("code", [])) == 1
                and "error" not in query
            ):
                code = query["code"][0]
            self.send_response(200 if code else 400)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Return to Job Scout to check connection status.")

    class Loopback(HTTPServer):
        def handle_error(self, request: Any, client_address: Any) -> None:
            # Never print a callback or its authorization code.
            pass

    with Loopback(("127.0.0.1", 0), Callback) as server:
        host = f"127.0.0.1:{server.server_port}"
        redirect = f"http://{host}/callback"
        params = {
            "client_id": client["client_id"],
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
        server.timeout = 120
        if webbrowser.open(
            "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)
        ):
            server.handle_request()
    if not code:
        raise AuthorizationError("Gmail connection cancelled, expired or invalid.")
    tokens = _exchange(
        client,
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
        redirect_uri=redirect,
    )
    if not tokens.get("refresh_token"):
        raise AuthorizationError("Gmail did not grant offline access. Reconnect.")
    _save(home, tokens["refresh_token"])
