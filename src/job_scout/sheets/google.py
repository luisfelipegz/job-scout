"""Local OAuth desktop flow and restricted Google Sheets transport."""

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
import tomllib
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

ROOT = Path("private/sheets")
SCOPE = "https://www.googleapis.com/auth/spreadsheets"
TOKEN = "https://oauth2.googleapis.com/token"
Data = dict[str, Any]


def directory() -> None:
    if ROOT.parent.is_symlink() or ROOT.is_symlink():
        raise ValueError("Refusing symlinked private folder.")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and ROOT.stat().st_mode & 0o077:
        raise ValueError("Run chmod 700 private/sheets.")


def save(name: str, data: Data) -> None:
    directory()
    with tempfile.NamedTemporaryFile(dir=ROOT, mode="w", delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(f.name, ROOT / name)


def config() -> str:
    directory()
    with (ROOT / "config.toml").open("rb") as stream:
        book = tomllib.load(stream).get("spreadsheet_id")
    if not isinstance(book, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{10,}", book):
        raise ValueError("Set spreadsheet_id in private/sheets/config.toml.")
    return book


def read(name: str) -> Data:
    p = ROOT / name
    if p.is_symlink() or (os.name == "posix" and p.stat().st_mode & 0o077):
        raise ValueError(f"Use a private regular file with chmod 600 for {name}.")
    data = json.loads(p.read_text())
    if not isinstance(data, dict):
        raise TypeError("Invalid private file.")
    return data


def login(client_id: str) -> Data:
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    result: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            if url.path != "/" or params.get("state") != [state]:
                self.send_error(400)
                return
            result["code"] = params.get("code", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(
                b"Return to the Job Scout terminal to check authorization."
            )

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/"
        args = {
            "client_id": client_id,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
        if not webbrowser.open(
            "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(args)
        ):
            raise ValueError("Set a default local browser and retry sheets auth.")
        deadline = time.monotonic() + 180
        server.timeout = 1
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result.get("code"):
        raise ValueError("Consent denied or timed out.")
    return {
        "grant_type": "authorization_code",
        "code": result["code"],
        "redirect_uri": redirect,
        "code_verifier": verifier,
    }


class Google:
    def __init__(self, book: str, client: httpx.Client):
        self.client = client
        self.url = f"https://sheets.googleapis.com/v4/spreadsheets/{book}"

    def token(self, *, authorize: bool = False, force: bool = False) -> str:
        if not (ROOT / "client.json").is_file():
            raise ValueError(
                "Install a Desktop OAuth client in private/sheets/client.json. See docs/SHEETS.md."
            )
        info = read("client.json").get("installed", {})
        cid = info.get("client_id")
        if not cid or not info.get("client_secret"):
            raise ValueError("Expected Google Desktop OAuth client.")
        if authorize:
            grant = login(cid)
        else:
            if not (ROOT / "token.json").is_file():
                raise ValueError("Run sheets auth first.")
            token = read("token.json")
            if token.get("client") != cid or not token.get("refresh_token"):
                raise ValueError("Run sheets auth again.")
            if not force and token["expires_at"] > time.time() + 90:
                return str(token["access_token"])
            grant = {
                "grant_type": "refresh_token",
                "refresh_token": token["refresh_token"],
            }
        response = self.client.post(
            TOKEN,
            data={**grant, "client_id": cid, "client_secret": info["client_secret"]},
        )
        if response.status_code != 200:
            raise ValueError("OAuth failed. Check connectivity or rerun sheets auth.")
        payload = response.json()
        refresh = payload.get("refresh_token") or grant.get("refresh_token")
        if (
            not refresh
            or not payload.get("access_token")
            or payload.get("scope", SCOPE) != SCOPE
        ):
            raise ValueError(
                "Missing offline consent or unexpected scope. Rerun sheets auth."
            )
        save(
            "token.json",
            {
                "client": cid,
                "access_token": payload["access_token"],
                "refresh_token": refresh,
                "expires_at": time.time() + int(payload["expires_in"]),
            },
        )
        return str(payload["access_token"])

    def request(self, requests: list[Data] | None = None) -> Data:
        for refresh in (False, True):
            headers = {"Authorization": "Bearer " + self.token(force=refresh)}
            if requests is None:
                response = self.client.get(
                    self.url, headers=headers, params={"includeGridData": "true"}
                )
            else:
                response = self.client.post(
                    self.url + ":batchUpdate",
                    headers=headers,
                    json={"requests": requests},
                )
            if response.status_code != 401:
                break
        if response.status_code != 200:
            raise ValueError(
                f"Sheets HTTP {response.status_code}. Check permissions and reconcile before retrying."
            )
        data = response.json()
        if not isinstance(data, dict):
            raise TypeError("Invalid API response.")
        return data
