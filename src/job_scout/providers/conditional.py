"""Optional per-URL validators for public feeds, never credentials or tracker data."""

import gzip
import hashlib
import json
import os
import tempfile
from pathlib import Path

import httpx


def get(
    client: httpx.Client, url: str, params: dict[str, str] | None, root: Path
) -> httpx.Response:
    target = str(httpx.URL(url, params=params))
    cache = root / (hashlib.sha256(target.encode()).hexdigest() + ".gz")
    headers = {}
    body = b""
    try:
        with gzip.open(cache, "rb") as f:
            meta = json.loads(f.readline())
            body = f.read()
        if hashlib.sha256(body).hexdigest() == meta["hash"]:
            for h, k in (
                ("etag", "If-None-Match"),
                ("last-modified", "If-Modified-Since"),
            ):
                if meta.get(h):
                    headers[k] = meta[h]
    except (OSError, ValueError, EOFError, KeyError, TypeError):
        headers = {}
    response = client.get(url, params=params, headers=headers, timeout=10.0)
    if response.status_code == 304 and headers:
        return httpx.Response(200, content=body, request=response.request)
    if response.status_code == 200:
        meta = {
            k: response.headers[k]
            for k in ("etag", "last-modified")
            if k in response.headers
        }
        if not meta or "no-store" in response.headers.get("cache-control", "").lower():
            cache.unlink(missing_ok=True)
        else:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            meta["hash"] = hashlib.sha256(response.content).hexdigest()
            with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
                tmp.write(
                    gzip.compress(
                        json.dumps(meta).encode() + b"\n" + response.content,
                        compresslevel=2,
                    )
                )
            os.replace(tmp.name, cache)
    return response
