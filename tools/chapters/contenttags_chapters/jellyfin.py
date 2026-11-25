"""Settings file and the two Jellyfin API calls the tool needs. The API key never appears in output."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlencode

DEFAULTS = {
    "JELLYFIN_URL": "http://127.0.0.1:8096",
    "CHAPTERS_PATH_MAP": "/media/videos=~/jelly/videos,/media/other=~/jelly/videos-other,/media/supercuts=~/jelly/supercuts",
    "CHAPTERS_DB": "~/jelly/config/data/contenttags/contenttags.db",
    "CHAPTERS_TMP": "~/jelly/.chapters-tmp",
    "SUPERCUTS_DIR": "~/jelly/supercuts",
}
DEFAULT_ENV_FILE = Path("~/keys/jellyfin-api.env").expanduser()


class SettingsError(Exception):
    pass


class ApiError(Exception):
    pass


@dataclass
class Settings:
    url: str
    api_key: str = field(repr=False)
    path_map: list[tuple[str, Path]]
    db_path: Path
    tmp_dir: Path
    supercuts_dir: Path = Path("~/jelly/supercuts").expanduser()


@dataclass(frozen=True)
class Item:
    id: str
    name: str
    path: str


def _read_env(env_file: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def load_settings(env_file: Path) -> Settings:
    try:
        values = {**DEFAULTS, **_read_env(env_file)}
    except OSError as err:
        raise SettingsError(f"can't read {env_file}: {err.strerror}") from None
    if not values.get("JELLYFIN_API_KEY"):
        raise SettingsError(f"JELLYFIN_API_KEY is missing from {env_file}")
    return Settings(
        url=values["JELLYFIN_URL"].rstrip("/"),
        api_key=values["JELLYFIN_API_KEY"],
        path_map=parse_path_map(values["CHAPTERS_PATH_MAP"]),
        db_path=Path(values["CHAPTERS_DB"]).expanduser(),
        tmp_dir=Path(values["CHAPTERS_TMP"]).expanduser(),
        supercuts_dir=Path(values["SUPERCUTS_DIR"]).expanduser(),
    )


def parse_path_map(text: str) -> list[tuple[str, Path]]:
    """"container=host,container=host" → [(container prefix, host folder)]."""
    pairs = []
    for entry in filter(None, (part.strip() for part in text.split(","))):
        if "=" not in entry:
            raise SettingsError(f"bad CHAPTERS_PATH_MAP entry {entry!r} (expected container=host)")
        container, host = entry.split("=", 1)
        pairs.append((container.rstrip("/"), Path(host).expanduser()))
    return pairs


def map_path(container_path: str, path_map: list[tuple[str, Path]]) -> Path | None:
    for container, host in path_map:
        if container_path.startswith(container + "/"):
            return host / container_path[len(container) + 1:]
    return None


def unmap_path(host_path: Path, path_map: list[tuple[str, Path]]) -> str | None:
    """The container path of a host path; the inverse of map_path."""
    for container, host in path_map:
        if host_path == host:
            return container
        if host_path.is_relative_to(host):
            return container + "/" + host_path.relative_to(host).as_posix()
    return None


def is_in(path: Path, folder: Path) -> bool:
    """path lies inside folder, after resolving "..", symlinks and the like."""
    return path.resolve().is_relative_to(folder.resolve())


class JellyfinClient:
    def __init__(self, url: str, api_key: str, timeout: float = 30):
        self._url = url.rstrip("/")
        self._key = api_key
        self._timeout = timeout

    def __repr__(self) -> str:
        return f"JellyfinClient({self._url!r})"

    def _call(self, method: str, path: str) -> bytes:
        request = urllib.request.Request(
            self._url + path, method=method,
            headers={"Authorization": f'MediaBrowser Token="{self._key}"', "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return response.read()
        except urllib.error.HTTPError as err:
            err.close()
            raise ApiError(f"{method} {path.split('?')[0]}: HTTP {err.code}") from None
        except (urllib.error.URLError, OSError) as err:
            reason = getattr(err, "reason", err)
            raise ApiError(f"{method} {self._url}{path.split('?')[0]}: {reason}") from None

    def items(self, ids: list[str]) -> dict[str, Item]:
        """The items Jellyfin knows among ids, keyed by id. Unknown ids are simply absent."""
        if not ids:
            return {}
        body = self._call("GET", "/Items?" + urlencode({"Ids": ",".join(ids), "Fields": "Path"}, safe=","))
        try:
            found = json.loads(body)["Items"]
        except (ValueError, KeyError, TypeError):
            raise ApiError("GET /Items: unexpected response") from None
        return {i["Id"]: Item(i["Id"], i.get("Name") or i["Id"], i.get("Path") or "") for i in found}

    def library_id(self, container_folder: str) -> str | None:
        """The id of the library whose folders include container_folder, or None."""
        try:
            folders = json.loads(self._call("GET", "/Library/VirtualFolders"))
            for folder in folders:
                if container_folder in (folder.get("Locations") or []):
                    return folder["ItemId"]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ApiError("GET /Library/VirtualFolders: unexpected response") from None
        return None

    def scan(self, library_id: str) -> None:
        """Looks for new and removed files in one library ("Scan library" on its card); runs in the background."""
        query = urlencode({"Recursive": "true", "metadataRefreshMode": "Default", "imageRefreshMode": "Default",
                           "replaceAllMetadata": "false", "replaceAllImages": "false"})
        self._call("POST", f"/Items/{quote(library_id)}/Refresh?{query}")

    def children(self, library_id: str) -> dict[str, Item]:
        """The library's videos, keyed by their container path."""
        query = urlencode({"ParentId": library_id, "Recursive": "true", "IncludeItemTypes": "Video", "Fields": "Path"})
        try:
            found = json.loads(self._call("GET", f"/Items?{query}"))["Items"]
            return {i["Path"]: Item(i["Id"], i.get("Name") or i["Id"], i["Path"]) for i in found if i.get("Path")}
        except (ValueError, KeyError, TypeError):
            raise ApiError("GET /Items: unexpected response") from None

    def refresh(self, item_id: str) -> None:
        """Re-reads the file's details, chapters included ("Search for missing metadata" in the web UI).

        Jellyfin 12.4 records the new file time before it picks providers, so a Default refresh would
        skip the probe (and has already dropped the old chapters); FullRefresh runs every provider.
        replaceAllMetadata=false keeps existing metadata.
        """
        query = urlencode({"metadataRefreshMode": "FullRefresh", "imageRefreshMode": "Default",
                           "replaceAllMetadata": "false", "replaceAllImages": "false"})
        self._call("POST", f"/Items/{quote(item_id)}/Refresh?{query}")
