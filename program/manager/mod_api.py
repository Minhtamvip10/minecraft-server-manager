"""
Mod Manager - online mod sources (Modrinth and CurseForge)
==========================================================

What this does: talks to the official web APIs of Modrinth and CurseForge:
search, list versions, read dependencies, identify installed jars by their
checksum, and download files. Everything is turned into the same small data
classes (RemoteProject / RemoteVersion / RemoteFile / RemoteDependency), so
the rest of the Mod Manager doesn't care where a mod came from.

Only the Python standard library is used (urllib) - no extra packages.

APIs used
    Modrinth   https://docs.modrinth.com/api/   (no key; needs a User-Agent; 300 requests/min)
    CurseForge https://docs.curseforge.com/rest-api/   (needs an API key from
               https://console.curseforge.com - set curseforge_api_key in config.json)

SAFETY:
    * The CurseForge key is only ever sent in the x-api-key header to
      api.curseforge.com - never to download servers, never in a URL, never in
      an error message. load_config() registers it so manager logs show ****.
    * Every download is checked against the checksum the API published
      (sha512/sha1/md5) and its size before anything else looks at it.
    * Downloads go to a temporary *.part file in the staging folder, never
      to the mods folder.

Safe to change: USER_AGENT, PAGE_SIZE, the cache times.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

USER_AGENT = "MinecraftServerManager-ModManager/1.0 (self-hosted server tool)"
MODRINTH_API = "https://api.modrinth.com/v2"
CURSEFORGE_API = "https://api.curseforge.com/v1"
PAGE_SIZE = 20                       # search results per page
MAX_DOWNLOAD_BYTES = 512 << 20       # refuse anything bigger (no mod is this big)
SUPPORTED_LOADERS = ("fabric", "forge", "neoforge", "quilt")

CF_GAME_MINECRAFT = 432
CF_CLASS_MODS = 6
CF_MAX_RESULTS = 10000               # CurseForge: index + pageSize must stay <= 10000
CF_LOADER_TYPE = {"forge": 1, "fabric": 4, "quilt": 5, "neoforge": 6}
CF_RELEASE_TYPE = {1: "release", 2: "beta", 3: "alpha"}
CF_RELATION = {1: "embedded", 2: "optional", 3: "required", 4: "tool", 5: "incompatible", 6: "embedded"}
CF_HASH_ALGO = {1: "sha1", 2: "md5"}
MC_VERSION_RE = re.compile(r"^\d+\.\d+(\.\d+)?(-(pre|rc)\d+)?$")


class ApiError(Exception):
    """An online request failed. The message is meant for the user."""


class ApiNotFound(ApiError):
    """The project/version does not exist (HTTP 404)."""


# ----- data classes (the same for both sources) ---------------------------------------

@dataclass
class RemoteProject:
    source: str             # "modrinth" or "curseforge"
    id: str                 # Modrinth project id / CurseForge mod id (as text)
    slug: str
    title: str
    author: str = ""
    summary: str = ""
    downloads: int = 0
    server_side: str = ""   # Modrinth: required / optional / unsupported / unknown ("" = not given)
    url: str = ""


@dataclass
class RemoteFile:
    filename: str
    url: str                # "" = the author does not allow downloads through other apps
    size: int
    hashes: dict            # "sha512" / "sha1" / "md5" -> hex digest


@dataclass
class RemoteDependency:
    source: str
    project_id: str         # "" if only version_id is known (Modrinth allows that)
    version_id: str = ""    # Modrinth may pin one exact version
    kind: str = "required"  # required / optional / incompatible / embedded / tool


@dataclass
class RemoteVersion:
    source: str
    project_id: str
    id: str
    name: str
    version_number: str
    version_type: str       # release / beta / alpha
    game_versions: list
    loaders: list
    published: str
    file: Optional[RemoteFile]
    dependencies: list = field(default_factory=list)
    environment: str = ""   # Modrinth "environment", or client/server tags from CurseForge


# ----- small helpers -------------------------------------------------------------------

def loader_family(loader: str) -> list:
    """Loaders whose mods can run on this server loader (Quilt also runs most Fabric mods)."""
    return ["quilt", "fabric"] if loader == "quilt" else [loader]


class TtlCache:
    """A tiny thread-safe memory cache: avoids asking the API the same thing twice."""

    def __init__(self, ttl_s: float = 600.0, max_items: int = 1000):
        self.ttl_s = ttl_s
        self.max_items = max_items
        self._data: dict = {}
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            item = self._data.get(key)
            if item is None or item[0] < time.monotonic():
                return None
            return item[1]

    def put(self, key, value) -> None:
        with self._lock:
            if len(self._data) >= self.max_items:
                self._data.clear()
            self._data[key] = (time.monotonic() + self.ttl_s, value)


class HttpClient:
    """JSON requests with timeouts, retries and rate-limit handling."""

    TIMEOUT_S = 20
    RETRIES = 2
    MAX_PAUSE_S = 60

    def __init__(self, base: str, name: str, headers: Optional[dict] = None):
        self.base = base
        self.name = name  # e.g. "Modrinth (api.modrinth.com)" - used in messages
        self._headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
        self._lock = threading.Lock()
        self._pause_until = 0.0

    def get(self, path: str, params: Optional[dict] = None):
        return self.request("GET", path, params=params)

    def post(self, path: str, body: dict):
        return self.request("POST", path, body=body)

    def request(self, method: str, path: str, params: Optional[dict] = None, body=None):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = dict(self._headers)
        if data is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(self.RETRIES + 1):
            self._wait_for_rate_limit()
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.TIMEOUT_S) as resp:
                    self._note_rate_limit(resp.headers)
                    raw = resp.read()
            except urllib.error.HTTPError as e:
                self._note_rate_limit(e.headers)
                if e.code == 429 and attempt < self.RETRIES:   # too many requests: wait, retry
                    self._pause(_retry_after(e.headers, 5.0))
                    continue
                if e.code >= 500 and attempt < self.RETRIES:   # server trouble: short wait, retry
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise self._http_error(e.code) from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt < self.RETRIES:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                reason = getattr(e, "reason", None) or e
                raise ApiError(f"Cannot reach {self.name}: {reason}. Check the internet connection.") from None
            try:
                return json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                raise ApiError(f"{self.name} sent an answer that can't be read.") from None
        raise ApiError(f"{self.name} is busy (too many requests). Try again in a minute.")

    def _http_error(self, code: int) -> ApiError:
        # SAFETY: built from the status code only - never from headers (API key).
        if code == 404:
            return ApiNotFound(f"{self.name}: not found (HTTP 404).")
        if code in (401, 403):
            return ApiError(f"{self.name} refused the request (HTTP {code}). If this is CurseForge, "
                            "check curseforge_api_key in config.json.")
        if code == 429:
            return ApiError(f"{self.name}: too many requests (HTTP 429). Wait a minute and try again.")
        return ApiError(f"{self.name} answered with an error (HTTP {code}). Try again later.")

    # Modrinth sends X-Ratelimit-Remaining / X-Ratelimit-Reset on every answer.
    def _note_rate_limit(self, headers) -> None:
        if headers is None:
            return
        try:
            remaining = int(headers.get("X-Ratelimit-Remaining", "100"))
            reset = float(headers.get("X-Ratelimit-Reset", "0"))
        except (TypeError, ValueError):
            return
        if remaining <= 2:
            self._pause(max(reset, 1.0))

    def _pause(self, seconds: float) -> None:
        with self._lock:
            self._pause_until = max(self._pause_until, time.monotonic() + min(seconds, self.MAX_PAUSE_S))

    def _wait_for_rate_limit(self) -> None:
        with self._lock:
            wait = self._pause_until - time.monotonic()
        if wait > 0:
            time.sleep(wait)


def _retry_after(headers, default: float) -> float:
    for key in ("Retry-After", "X-Ratelimit-Reset"):
        try:
            return max(float(headers.get(key)), 1.0)
        except (TypeError, ValueError, AttributeError):
            continue
    return default


# ----- downloading ---------------------------------------------------------------------

def download_file(rfile: RemoteFile, staging_dir: Path, progress: Callable[[int, int], None],
                  cancel: threading.Event) -> tuple:
    """Download rfile into staging_dir and verify it. Returns (path, sha1).

    SAFETY: the data is written to <staging>/<random>.part and only renamed to
    <staging>/<sha1>.jar after the size and EVERY published checksum match.
    On any problem the .part file is deleted. Nothing here touches the mods folder.
    """
    if not rfile.url:
        raise ApiError(f"{rfile.filename}: the author does not allow downloads through other "
                       "programs. Download it from the website and add it by hand.")
    parsed = urllib.parse.urlparse(rfile.url)
    if parsed.scheme != "https":
        raise ApiError(f"{rfile.filename}: refusing a download that is not https.")
    if rfile.size > MAX_DOWNLOAD_BYTES:
        raise ApiError(f"{rfile.filename}: file is too large ({rfile.size} bytes).")
    wanted = {k: v.lower() for k, v in rfile.hashes.items() if k in ("sha512", "sha1", "md5") and v}
    if not wanted:
        raise ApiError(f"{rfile.filename}: the API gives no checksum, so the download can't be "
                       "verified. Not downloading.")
    staging_dir.mkdir(exist_ok=True)  # SAFETY: only inside an existing data folder, never a new tree
    part = staging_dir / f"{uuid.uuid4().hex}.part"
    hashers = {name: hashlib.new(name) for name in set(wanted) | {"sha1"}}
    done = 0
    # Download servers get the User-Agent only (never the CurseForge API key).
    req = urllib.request.Request(rfile.url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=HttpClient.TIMEOUT_S) as resp, open(part, "xb") as out:
            while True:
                if cancel.is_set():
                    raise ApiError("Download cancelled.")
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_DOWNLOAD_BYTES or (rfile.size and done > rfile.size):
                    raise ApiError(f"{rfile.filename}: the download is bigger than announced. Discarded.")
                out.write(chunk)
                for h in hashers.values():
                    h.update(chunk)
                progress(done, rfile.size)
            out.flush()
        if rfile.size and done != rfile.size:
            raise ApiError(f"{rfile.filename}: download incomplete ({done} of {rfile.size} bytes). Discarded.")
        for name, expected in wanted.items():
            if hashers[name].hexdigest() != expected:
                raise ApiError(f"{rfile.filename}: {name} checksum does not match - the download is "
                               "damaged or was changed. Discarded.")
        sha1 = hashers["sha1"].hexdigest()
        final = staging_dir / f"{sha1}.jar"
        if final.exists():
            part.unlink()
        else:
            part.replace(final)
        return final, sha1
    except urllib.error.HTTPError as e:
        raise ApiError(f"{rfile.filename}: download failed (HTTP {e.code}).") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise ApiError(f"{rfile.filename}: download failed ({getattr(e, 'reason', e)}).") from None
    except OSError as e:
        raise ApiError(f"{rfile.filename}: could not save the download ({e.strerror or e}).") from None
    finally:
        try:
            part.unlink()
        except OSError:
            pass


# ----- Modrinth --------------------------------------------------------------------------

class ModrinthClient:
    source = "modrinth"
    label = "Modrinth"
    enabled = True
    disabled_reason = ""

    def __init__(self):
        self.http = HttpClient(MODRINTH_API, "Modrinth (api.modrinth.com)")
        self.cache = TtlCache(ttl_s=600)

    def search(self, query: str, loader: str, mc: str, page: int, hide_client_only: bool = True) -> tuple:
        """One page of search results: (list of RemoteProject, total number of results)."""
        facets = [["project_type:mod"], [f"categories:{x}" for x in loader_family(loader)], [f"versions:{mc}"]]
        if hide_client_only:
            facets.append(["server_side:required", "server_side:optional", "server_side:unknown"])
        params = {"query": query, "facets": json.dumps(facets), "limit": PAGE_SIZE,
                  "offset": page * PAGE_SIZE, "index": "relevance" if query.strip() else "downloads"}
        key = ("search", json.dumps(params, sort_keys=True))
        res = self.cache.get(key)
        if res is None:
            res = self.http.get("/search", params)
            self.cache.put(key, res)
        hits = [self._project(h, h.get("project_id", "")) for h in res.get("hits", [])]
        return hits, int(res.get("total_hits", 0) or 0)

    def project(self, project_id: str) -> RemoteProject:
        return self.projects([project_id])[project_id]

    def projects(self, ids: list) -> dict:
        """id -> RemoteProject (one request for all ids that aren't cached)."""
        out, missing = {}, []
        for pid in ids:
            p = self.cache.get(("project", pid))
            if p is None:
                missing.append(pid)
            else:
                out[pid] = p
        for i in range(0, len(missing), 100):
            chunk = missing[i:i + 100]
            for raw in self.http.get("/projects", {"ids": json.dumps(chunk)}) or []:
                p = self._project(raw, raw.get("id", ""))
                for key in {p.id, p.slug}:
                    self.cache.put(("project", key), p)
                    if key in chunk:
                        out[key] = p
        for pid in ids:
            if pid not in out:
                raise ApiNotFound(f"Modrinth: project {pid} not found.")
        return out

    def versions(self, project_id: str, loader: str, mc: str) -> list:
        """Versions of a project for this loader + Minecraft version, newest first."""
        key = ("versions", project_id, loader, mc)
        res = self.cache.get(key)
        if res is None:
            params = {"loaders": json.dumps(loader_family(loader)), "game_versions": json.dumps([mc])}
            res = [self._version(v) for v in self.http.get(f"/project/{urllib.parse.quote(project_id)}/version",
                                                            params) or []]
            res.sort(key=lambda v: v.published, reverse=True)
            self.cache.put(key, res)
        return res

    def version(self, version_id: str) -> RemoteVersion:
        v = self.cache.get(("version", version_id))
        if v is None:
            v = self._version(self.http.get(f"/version/{urllib.parse.quote(version_id)}"))
            self.cache.put(("version", version_id), v)
        return v

    def identify(self, sha1s: list) -> dict:
        """sha1 -> RemoteVersion for every file Modrinth knows (unknown files are left out)."""
        out = {}
        for i in range(0, len(sha1s), 200):
            res = self.http.post("/version_files", {"hashes": sha1s[i:i + 200], "algorithm": "sha1"}) or {}
            for sha1, raw in res.items():
                out[sha1.lower()] = self._version(raw)
        return out

    @staticmethod
    def _project(raw: dict, pid: str) -> RemoteProject:
        slug = raw.get("slug") or pid
        return RemoteProject(source="modrinth", id=pid, slug=slug, title=raw.get("title") or slug,
                             author=raw.get("author", "") or "", summary=raw.get("description", "") or "",
                             downloads=int(raw.get("downloads", 0) or 0),
                             server_side=raw.get("server_side", "") or "",
                             url=f"https://modrinth.com/mod/{slug}")

    @staticmethod
    def _version(raw: dict) -> RemoteVersion:
        files = raw.get("files") or []
        primary = next((f for f in files if f.get("primary")), files[0] if files else None)
        rfile = None
        if primary:
            rfile = RemoteFile(filename=primary.get("filename", ""), url=primary.get("url", "") or "",
                               size=int(primary.get("size", 0) or 0), hashes=dict(primary.get("hashes") or {}))
        deps = [RemoteDependency("modrinth", d.get("project_id") or "", d.get("version_id") or "",
                                 d.get("dependency_type") or "required") for d in raw.get("dependencies") or []]
        return RemoteVersion(source="modrinth", project_id=raw.get("project_id", ""), id=raw.get("id", ""),
                             name=raw.get("name", "") or "", version_number=raw.get("version_number", "") or "",
                             version_type=raw.get("version_type", "release") or "release",
                             game_versions=list(raw.get("game_versions") or []),
                             loaders=[x.lower() for x in raw.get("loaders") or []],
                             published=raw.get("date_published", "") or "", file=rfile, dependencies=deps,
                             environment=raw.get("environment", "") or "")


# ----- CurseForge -------------------------------------------------------------------------

def curseforge_fingerprint(data: bytes) -> int:
    """CurseForge's file fingerprint: 32-bit MurmurHash2 (seed 1) of the file
    with all tab/newline/carriage-return/space bytes removed."""
    data = data.translate(None, b"\t\n\r ")
    m, length = 0x5BD1E995, len(data)
    h = (1 ^ length) & 0xFFFFFFFF
    end = length - length % 4
    for (k,) in struct.iter_unpack("<I", data[:end]):
        k = (k * m) & 0xFFFFFFFF
        k ^= k >> 24
        k = (k * m) & 0xFFFFFFFF
        h = ((h * m) & 0xFFFFFFFF) ^ k
    rest = length - end
    if rest == 3:
        h ^= data[end + 2] << 16
    if rest >= 2:
        h ^= data[end + 1] << 8
    if rest >= 1:
        h ^= data[end]
        h = (h * m) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * m) & 0xFFFFFFFF
    h ^= h >> 15
    return h


class CurseForgeClient:
    source = "curseforge"
    label = "CurseForge"

    def __init__(self, api_key: str):
        self.enabled = bool(api_key)
        self.disabled_reason = "" if api_key else (
            "CurseForge is off: it needs an API key. Get one at console.curseforge.com and put it in "
            "config.json as curseforge_api_key (or in the CURSEFORGE_API_KEY environment variable).")
        # SAFETY: the key lives only inside this header dictionary.
        self.http = HttpClient(CURSEFORGE_API, "CurseForge (api.curseforge.com)", {"x-api-key": api_key})
        self.cache = TtlCache(ttl_s=600)

    def _require(self) -> None:
        if not self.enabled:
            raise ApiError(self.disabled_reason)

    def search(self, query: str, loader: str, mc: str, page: int, hide_client_only: bool = True) -> tuple:
        self._require()
        index = page * PAGE_SIZE
        if index + PAGE_SIZE > CF_MAX_RESULTS:
            return [], CF_MAX_RESULTS
        params = {"gameId": CF_GAME_MINECRAFT, "classId": CF_CLASS_MODS, "searchFilter": query,
                  "gameVersion": mc, "sortField": 2, "sortOrder": "desc", "index": index,
                  "pageSize": PAGE_SIZE}
        if loader in CF_LOADER_TYPE:
            params["modLoaderType"] = CF_LOADER_TYPE[loader]
        key = ("search", json.dumps(params, sort_keys=True))
        res = self.cache.get(key)
        if res is None:
            res = self.http.get("/mods/search", params) or {}
            self.cache.put(key, res)
        total = int((res.get("pagination") or {}).get("totalCount", 0) or 0)
        out = []
        for raw in res.get("data") or []:
            p = self._project(raw)
            self.cache.put(("project", p.id), p)
            out.append(p)
        return out, min(total, CF_MAX_RESULTS)

    def project(self, project_id: str) -> RemoteProject:
        return self.projects([project_id])[project_id]

    def projects(self, ids: list) -> dict:
        self._require()
        out, missing = {}, []
        for pid in ids:
            p = self.cache.get(("project", str(pid)))
            if p is None:
                missing.append(str(pid))
            else:
                out[str(pid)] = p
        if missing:
            res = self.http.post("/mods", {"modIds": [int(x) for x in missing if x.isdigit()],
                                           "filterPcOnly": True}) or {}
            for raw in res.get("data") or []:
                p = self._project(raw)
                self.cache.put(("project", p.id), p)
                out[p.id] = p
        for pid in ids:
            if str(pid) not in out:
                raise ApiNotFound(f"CurseForge: mod {pid} not found.")
        return out

    def versions(self, project_id: str, loader: str, mc: str) -> list:
        self._require()
        key = ("versions", project_id, loader, mc)
        res = self.cache.get(key)
        if res is None:
            res, index = [], 0
            while index < 200:  # the newest 200 files are plenty
                params = {"gameVersion": mc, "index": index, "pageSize": 50}
                if loader in CF_LOADER_TYPE:
                    params["modLoaderType"] = CF_LOADER_TYPE[loader]
                page = self.http.get(f"/mods/{int(project_id)}/files", params) or {}
                data = page.get("data") or []
                res += [self._version(f) for f in data]
                total = int((page.get("pagination") or {}).get("totalCount", 0) or 0)
                index += 50
                if not data or index >= total:
                    break
            res.sort(key=lambda v: v.published, reverse=True)
            self.cache.put(key, res)
        return res

    def version(self, version_id: str, project_id: str = "") -> RemoteVersion:
        self._require()
        res = self.http.get(f"/mods/{int(project_id)}/files/{int(version_id)}") or {}
        return self._version(res.get("data") or {})

    def identify(self, fingerprints: list) -> dict:
        """fingerprint -> RemoteVersion for every file CurseForge knows."""
        self._require()
        out = {}
        for i in range(0, len(fingerprints), 200):
            res = self.http.post(f"/fingerprints/{CF_GAME_MINECRAFT}",
                                 {"fingerprints": fingerprints[i:i + 200]}) or {}
            for match in (res.get("data") or {}).get("exactMatches") or []:
                raw = match.get("file") or {}
                fp = raw.get("fileFingerprint")
                if fp is not None:
                    out[int(fp)] = self._version(raw)
        return out

    @staticmethod
    def _project(raw: dict) -> RemoteProject:
        authors = raw.get("authors") or []
        return RemoteProject(source="curseforge", id=str(raw.get("id", "")), slug=raw.get("slug", "") or "",
                             title=raw.get("name", "") or "", author=(authors[0].get("name", "") if authors else ""),
                             summary=raw.get("summary", "") or "",
                             downloads=int(raw.get("downloadCount", 0) or 0), server_side="",
                             url=((raw.get("links") or {}).get("websiteUrl") or ""))

    @staticmethod
    def _version(raw: dict) -> RemoteVersion:
        tags = raw.get("gameVersions") or []
        lower = [str(t).lower() for t in tags]
        loaders = [t for t in lower if t in CF_LOADER_TYPE]
        if "client" in lower and "server" not in lower:
            env = "client_only"
        elif "server" in lower and "client" not in lower:
            env = "server_only"
        elif "server" in lower:
            env = "client_and_server"
        else:
            env = ""
        hashes = {CF_HASH_ALGO[h["algo"]]: h.get("value", "") for h in raw.get("hashes") or []
                  if h.get("algo") in CF_HASH_ALGO}
        rfile = RemoteFile(filename=raw.get("fileName", "") or "", url=raw.get("downloadUrl") or "",
                           size=int(raw.get("fileLength", 0) or 0), hashes=hashes) if raw else None
        deps = [RemoteDependency("curseforge", str(d.get("modId", "")), "",
                                 CF_RELATION.get(d.get("relationType"), "optional"))
                for d in raw.get("dependencies") or []]
        return RemoteVersion(source="curseforge", project_id=str(raw.get("modId", "")), id=str(raw.get("id", "")),
                             name=raw.get("displayName", "") or "", version_number=raw.get("displayName", "") or "",
                             version_type=CF_RELEASE_TYPE.get(raw.get("releaseType"), "release"),
                             game_versions=[t for t in tags if MC_VERSION_RE.match(str(t))],
                             loaders=loaders, published=raw.get("fileDate", "") or "", file=rfile,
                             dependencies=deps, environment=env)
