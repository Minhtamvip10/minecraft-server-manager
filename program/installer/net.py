"""
Server1-Installer - downloads
=============================

What this does: fetches JSON from the official APIs and downloads files with a
checksum check. Only the Python standard library is used (urllib).

SAFETY:
    * Every download goes to a temporary name first (<name>.part) and only gets its
      real name after the size and checksum (sha1/sha256/sha512/md5, whatever the
      source publishes) match. A failed or interrupted download never looks finished.
    * Only https:// URLs are accepted.

Safe to change: USER_AGENT, TIMEOUT_S, RETRIES.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

USER_AGENT = "Server1-Installer/1.0 (self-hosted Minecraft server tool)"
TIMEOUT_S = 30
RETRIES = 3
CHUNK = 1 << 16


class NetError(Exception):
    """A download or API call failed. The message is meant for the user."""


def _request(url: str, accept: str = "*/*") -> urllib.request.Request:
    if not url.startswith("https://"):
        raise NetError(f"Refusing a non-https address: {url}")
    return urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})


def _describe(e: Exception, url: str) -> str:
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 404:
            return f"not found (HTTP 404) at {url}"
        if e.code == 429:
            return f"the server asks us to slow down (HTTP 429) at {url}"
        return f"HTTP error {e.code} at {url}"
    if isinstance(e, urllib.error.URLError):
        return (f"no connection to {urllib.request.urlparse(url).netloc} ({e.reason}). "
                "Check your internet connection and firewall")
    return f"{type(e).__name__}: {e} ({url})"


def get_bytes(url: str, accept: str = "*/*") -> bytes:
    last = None
    for attempt in range(RETRIES):
        try:
            with urllib.request.urlopen(_request(url, accept), timeout=TIMEOUT_S) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 401, 403, 404, 410):
                break  # retrying won't help
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as e:
            last = e  # HTTPException: e.g. IncompleteRead when the connection drops
        time.sleep(1.5 * (attempt + 1))
    raise NetError(_describe(last, url))


def get_json(url: str):
    data = get_bytes(url, "application/json")
    try:
        return json.loads(data.decode("utf-8"))
    except ValueError:
        raise NetError(f"The answer from {url} is not valid JSON.") from None


def get_text(url: str) -> str:
    return get_bytes(url).decode("utf-8", errors="replace")


def file_hash(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


ProgressFn = Callable[[int, int], None]  # (bytes done, bytes total or 0)


def download(url: str, dest: Path, checksums: Optional[dict] = None, size: Optional[int] = None,
             progress: Optional[ProgressFn] = None) -> Path:
    """Download url to dest, verified. checksums = {"sha1": "...", "sha256": "..."} (any subset).

    The file appears under its real name only after every given check passed.
    Raises NetError (and leaves no file behind) on any problem.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    last: Optional[Exception] = None
    for attempt in range(RETRIES):
        try:
            with urllib.request.urlopen(_request(url), timeout=TIMEOUT_S) as r, open(part, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0) or (size or 0)
                done = 0
                while True:
                    chunk = r.read(CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
                f.flush()
                os.fsync(f.fileno())
            _verify(part, checksums, size, url)
            os.replace(part, dest)
            return dest
        except NetError as e:   # checksum/size mismatch: try once more, then give up
            last = e
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 401, 403, 404, 410):
                break
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as e:
            last = e
        finally:
            if part.exists():  # only left over after a failure (success renamed it)
                try:
                    part.unlink()
                except OSError:
                    pass
        time.sleep(1.5 * (attempt + 1))
    if isinstance(last, NetError):
        raise last
    raise NetError("Download failed: " + _describe(last, url))


def _verify(path: Path, checksums: Optional[dict], size: Optional[int], url: str) -> None:
    actual_size = path.stat().st_size
    if size and actual_size != size:
        raise NetError(f"Download of {url} is incomplete ({actual_size} of {size} bytes).")
    for algo, expected in (checksums or {}).items():
        if not expected:
            continue
        got = file_hash(path, algo)
        if got.lower() != str(expected).strip().lower():
            raise NetError(f"Download of {url} is damaged: its {algo} checksum does not match "
                           "what the official source publishes.")


def maven_checksum(url: str) -> dict:
    """Maven repositories publish <file>.sha256 / .sha1 next to each file. Returns the
    strongest one that exists ({} if none)."""
    for algo in ("sha256", "sha1"):
        try:
            text = get_text(f"{url}.{algo}").strip().split()[0]
            if text and all(c in "0123456789abcdefABCDEF" for c in text):
                return {algo: text}
        except (NetError, IndexError):
            continue
    return {}
