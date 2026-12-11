import json
import os
import re
from functools import lru_cache
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from markupsafe import Markup, escape

from .config import STATIC_DIR
from .services.deployment_cache_service import get_deployment_release_id


ASSET_MANIFEST_PATH = STATIC_DIR / "vendor" / "manifest.json"
VITE_DIST_DIR = STATIC_DIR / "dist"
VITE_MANIFEST_PATH = VITE_DIST_DIR / "manifest.json"


def _normalize_static_path(value: str) -> str:
    raw_value = str(value or "").replace("\\", "/").lstrip("/")
    if raw_value.startswith("static/"):
        raw_value = raw_value[len("static/"):]

    path = PurePosixPath(raw_value)
    parts: list[str] = []
    for part in path.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError(f"Invalid static asset path: {value!r}")
        parts.append(part)

    if not parts:
        raise ValueError("Static asset path cannot be empty")

    return PurePosixPath(*parts).as_posix()


def _resolve_static_file(relative_path: str) -> Path:
    return STATIC_DIR.joinpath(*PurePosixPath(relative_path).parts)


def _resolve_asset_revision(file_path: Path, entry: dict) -> str:
    version = str(entry.get("version") or "").strip()
    if version:
        return version
    return str(int(file_path.stat().st_mtime))


def _manifest_stamp(path: Path) -> tuple[int, int]:
    # Local builds can replace a manifest without restarting the development app.
    if get_deployment_release_id() == "dev" and path.is_file():
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size
    return 0, 0


_HASHED_GRAPH_TARGET = re.compile(r"^assets/(?P<hash>[a-f0-9]{64})/(?P<source>.+)$")

LEGACY_ISLAND_MODULES = (
    "ui.js",
    "chat.js",
    "classroom_private_messages.js",
    "app_files.js",
    "classroom_materials.js",
    "app_exams.js",
    "classroom_page.js",
    "learning_progress.js",
    "classroom_interactions.js",
    "collaboration.js",
    "classroom_polls.js",
    "dashboard.js",
    "dashboard_agenda_widget.js",
    "materials_manage.js",
    "message_center.js",
    "lq/layer.js",
)


def legacy_module_hashes() -> dict[str, str]:
    """Map legacy island modules to their 64-hex per-file hashes for Vite islands."""
    graph = load_static_asset_graph()
    entries = graph.get("entries")
    if not isinstance(entries, dict) or not entries:
        return {}
    mapping: dict[str, str] = {}
    for module in LEGACY_ISLAND_MODULES:
        hashed_path = entries.get(f"js/{module}")
        if not hashed_path:
            continue
        matched = _HASHED_GRAPH_TARGET.fullmatch(_normalize_static_path(hashed_path))
        if matched is not None:
            mapping[module] = matched.group("hash")
    return mapping


def legacy_module_urls() -> dict[str, str]:
    """Map legacy island modules to their per-file hashed URLs for Vite islands."""
    return {
        module: f"/static/assets/{digest}/js/{module}"
        for module, digest in legacy_module_hashes().items()
    }


@lru_cache(maxsize=8)
def _load_static_graph(release_id: str, stamp: tuple[int, int]) -> dict:
    path = STATIC_DIR / "assets" / "manifest.json"
    if not path.is_file():
        return {}
    manifest = json.loads(path.read_text(encoding="utf-8"))
    revision = manifest.get("revision", "")
    schema = manifest.get("schema")
    if schema not in (1, 2) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("Invalid static asset graph manifest")
    entries = manifest.get("entries")
    if not isinstance(entries, dict):
        raise ValueError("Invalid static asset graph entries")
    for source, target in entries.items():
        normalized_source = _normalize_static_path(source)
        normalized_target = _normalize_static_path(target)
        if schema == 1:
            if normalized_target != f"assets/{revision}/{normalized_source}":
                raise ValueError(f"Static asset graph escapes its revision: {source}")
        else:
            # Schema 2 addresses every file by its own content hash, so editing
            # one module no longer republishes all ~600 URLs. The hash segment
            # still has to be a real digest and the path has to end at the
            # source it claims to version.
            matched = _HASHED_GRAPH_TARGET.fullmatch(normalized_target)
            if matched is None or matched.group("source") != normalized_source:
                raise ValueError(f"Static asset graph escapes its revision: {source}")
        if not _resolve_static_file(normalized_target).is_file():
            raise FileNotFoundError(f"Static asset graph dependency missing: {target}")
    return manifest


def load_static_asset_graph() -> dict:
    return _load_static_graph(
        get_deployment_release_id(), _manifest_stamp(STATIC_DIR / "assets" / "manifest.json")
    )


def static_asset_revision() -> str:
    return str(load_static_asset_graph().get("revision") or get_deployment_release_id())


@lru_cache(maxsize=8)
def _load_frontend_asset_manifest(release_id: str, stamp: tuple[int, int]) -> dict[str, dict]:
    if not ASSET_MANIFEST_PATH.is_file():
        return {}

    raw_manifest = json.loads(ASSET_MANIFEST_PATH.read_text(encoding="utf-8"))
    assets: dict[str, dict] = {}

    for asset_name, entry in raw_manifest.items():
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid asset manifest entry: {asset_name}")

        relative_path = _normalize_static_path(entry.get("path", ""))
        file_path = _resolve_static_file(relative_path)
        if not file_path.is_file():
            raise FileNotFoundError(f"Static asset not found for manifest entry {asset_name}: {file_path}")

        asset_data = dict(entry)
        asset_data["path"] = relative_path
        asset_data["revision"] = _resolve_asset_revision(file_path, entry)
        assets[str(asset_name)] = asset_data

    return assets


def load_frontend_asset_manifest() -> dict[str, dict]:
    return _load_frontend_asset_manifest(get_deployment_release_id(), _manifest_stamp(ASSET_MANIFEST_PATH))


# Preserve the cache-reset interface used by tests and development commands.
load_frontend_asset_manifest.cache_clear = _load_frontend_asset_manifest.cache_clear
load_static_asset_graph.cache_clear = _load_static_graph.cache_clear


def get_frontend_asset(name_or_path: str) -> dict:
    manifest = load_frontend_asset_manifest()
    asset = manifest.get(str(name_or_path))
    if asset:
        return dict(asset)

    relative_path = _normalize_static_path(name_or_path)
    file_path = _resolve_static_file(relative_path)
    revision = str(int(file_path.stat().st_mtime)) if file_path.exists() else ""
    return {
        "path": relative_path,
        "revision": revision,
    }


def asset_url(name_or_path: str) -> str:
    asset = load_frontend_asset_manifest().get(str(name_or_path))
    relative_path = asset["path"] if asset is not None else _normalize_static_path(name_or_path)
    graph = load_static_asset_graph()
    hashed_path = graph.get("entries", {}).get(relative_path)
    if hashed_path:
        # The graph loader already validated the immutable target. A source
        # file mtime cannot change this URL, so avoid its filesystem lookup.
        return f"/static/{hashed_path}"
    if graph and (
        relative_path.startswith(("js/", "css/", "vendor/", "fonts/"))
        or relative_path == "google_css.css"
    ):
        raise FileNotFoundError(f"Application asset is absent from the built graph; rebuild assets: {relative_path}")
    if asset is None:
        # Unbuilt/dev media retains the existing per-call mtime contract.
        asset = get_frontend_asset(name_or_path)
    url = f"/static/{asset['path']}"
    revision = str(asset.get("revision") or "").strip()
    if revision:
        return f"{url}?v={quote(revision, safe='')}"
    return url


def _vite_dev_server_url() -> str:
    return os.getenv("LANSHARE_VITE_DEV_SERVER", "").strip().rstrip("/")


def _normalize_vite_dist_file(value: str) -> str:
    raw_value = str(value or "").replace("\\", "/").lstrip("/")
    for prefix in ("static/dist/", "dist/"):
        if raw_value.startswith(prefix):
            raw_value = raw_value[len(prefix):]

    path = PurePosixPath(raw_value)
    parts: list[str] = []
    for part in path.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError(f"Invalid Vite asset path: {value!r}")
        parts.append(part)

    if not parts:
        raise ValueError("Vite asset path cannot be empty")

    return PurePosixPath(*parts).as_posix()


def _normalize_vite_entry_path(value: str) -> str:
    path = _normalize_static_path(value)
    return path


def _vite_asset_url(file_name: str) -> str:
    return f"/static/dist/{_normalize_vite_dist_file(file_name)}"


@lru_cache(maxsize=8)
def _load_vite_manifest(release_id: str, dev_server: str, stamp: tuple[int, int]) -> dict[str, dict]:
    if _vite_dev_server_url() or not VITE_MANIFEST_PATH.is_file():
        return {}

    raw_manifest = json.loads(VITE_MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw_manifest, dict):
        raise ValueError("Invalid Vite manifest")

    manifest: dict[str, dict] = {}
    for entry_name, entry in raw_manifest.items():
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid Vite manifest entry: {entry_name}")

        file_name = entry.get("file")
        if file_name:
            dist_file = _normalize_vite_dist_file(str(file_name))
            file_path = VITE_DIST_DIR.joinpath(*PurePosixPath(dist_file).parts)
            if not file_path.is_file():
                raise FileNotFoundError(f"Vite asset not found for manifest entry {entry_name}: {file_path}")

        manifest[str(entry_name)] = dict(entry)

    return manifest


def load_vite_manifest() -> dict[str, dict]:
    return _load_vite_manifest(
        get_deployment_release_id(), _vite_dev_server_url(), _manifest_stamp(VITE_MANIFEST_PATH)
    )


load_vite_manifest.cache_clear = _load_vite_manifest.cache_clear


def get_vite_entry(entry_name: str) -> dict | None:
    manifest = load_vite_manifest()
    if not manifest:
        return None

    normalized_entry_name = _normalize_vite_entry_path(entry_name)
    entry = manifest.get(normalized_entry_name) or manifest.get(str(entry_name))
    if entry:
        return dict(entry)

    for key, candidate in manifest.items():
        candidate_src = str(candidate.get("src") or "").replace("\\", "/").lstrip("/")
        candidate_name = str(candidate.get("name") or "").strip()
        if (
            candidate_src == normalized_entry_name
            or key.replace("\\", "/").lstrip("/") == normalized_entry_name
            or candidate_name == entry_name
        ):
            return dict(candidate)

    return None


def _collect_vite_css(entry: dict, manifest: dict[str, dict], seen: set[str] | None = None) -> list[str]:
    seen = seen or set()
    css_files: list[str] = []

    for import_name in entry.get("imports") or []:
        imported_entry = manifest.get(str(import_name))
        if imported_entry:
            css_files.extend(_collect_vite_css(imported_entry, manifest, seen))

    for css_file in entry.get("css") or []:
        normalized_css = _normalize_vite_dist_file(str(css_file))
        if normalized_css not in seen:
            seen.add(normalized_css)
            css_files.append(normalized_css)

    return css_files


def _collect_vite_import_files(entry: dict, manifest: dict[str, dict], seen: set[str] | None = None) -> list[str]:
    seen = seen or set()
    files: list[str] = []

    for import_name in entry.get("imports") or []:
        imported_entry = manifest.get(str(import_name))
        if not imported_entry:
            continue

        imported_file = str(imported_entry.get("file") or "").strip()
        if imported_file:
            normalized_file = _normalize_vite_dist_file(imported_file)
            if normalized_file not in seen:
                seen.add(normalized_file)
                files.append(normalized_file)

        files.extend(_collect_vite_import_files(imported_entry, manifest, seen))

    return files


def vite_entry_tags(entry_name: str) -> Markup:
    dev_server_url = _vite_dev_server_url()
    normalized_entry_name = _normalize_vite_entry_path(entry_name)
    if dev_server_url:
        dev_client = f"{dev_server_url}/@vite/client"
        dev_entry = f"{dev_server_url}/{normalized_entry_name}"
        return Markup(
            f'<script type="module" src="{escape(dev_client)}"></script>\n'
            f'<script type="module" src="{escape(dev_entry)}"></script>'
        )

    entry = get_vite_entry(normalized_entry_name)
    if not entry:
        return Markup("")

    manifest = load_vite_manifest()
    tags: list[str] = []
    for import_file in _collect_vite_import_files(entry, manifest):
        href = _vite_asset_url(import_file)
        tags.append(f'<link rel="modulepreload" crossorigin href="{escape(href)}">')

    for css_file in _collect_vite_css(entry, manifest):
        href = _vite_asset_url(css_file)
        tags.append(f'<link rel="stylesheet" href="{escape(href)}">')

    script_file = str(entry.get("file") or "").strip()
    if script_file:
        src = _vite_asset_url(script_file)
        tags.append(f'<script type="module" crossorigin src="{escape(src)}"></script>')

    return Markup("\n".join(tags))
