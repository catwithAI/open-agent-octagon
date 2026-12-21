"""Resolve immutable ``RunSpec.assets`` snapshots into mountable skill files.

The Skill Studio service is reached **only** over HTTP: this module never
imports anything from ``skill-studio/``.  A snapshot is content addressed by a
canonical SHA-256 over::

    {"schema_version": "studio-snapshot-v1", "kind": ..., "asset_id": ...,
     "source": ..., "source_revision": ..., "content": ...}

so the resolver can recompute the digest locally and refuse tampered or
mismatched snapshot bodies before any file reaches an agent session.

Resolution is deliberately offline-tolerant: when no studio base URL is
configured the resolver still writes ``attempt_dir/mounted_assets.json`` with
the immutable references it was given.  That keeps ``agent="fake"`` contract
tests (and any local run without a studio server) useful while never inventing
file content.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Iterable, Mapping
from urllib.parse import quote

import httpx

if TYPE_CHECKING:
    from .contracts import AssetRef

SNAPSHOT_SCHEMA_VERSION = "studio-snapshot-v1"
MOUNTED_ASSETS_SCHEMA_VERSION = "octagon-mounted-assets-v1"
STUDIO_BASE_URL_ENV = "SKILL_STUDIO_BASE_URL"
SNAPSHOT_TIMEOUT_SECONDS = 15.0

_ALLOWED_FILE_ENCODINGS = frozenset({"utf-8", "base64"})
_SNAPSHOT_FIELDS = (
    "schema_version",
    "kind",
    "asset_id",
    "source",
    "source_revision",
    "content",
)


# ---------------------------------------------------------------------------
# canonical hashing (mirrors the studio contract, reimplemented locally)
# ---------------------------------------------------------------------------


def normalize_snapshot_hash(value: str) -> str:
    """Normalize ``sha256:<hex>`` / bare ``<hex>`` to the prefixed canonical form."""
    raw = str(value).strip().lower()
    if len(raw) == 64 and all(ch in "0123456789abcdef" for ch in raw):
        return "sha256:" + raw
    return raw


def canonical_json(value: Any) -> str:
    """Stable canonical JSON: sorted keys, minimal separators, UTF-8 preserved."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_snapshot_hash(payload: Mapping[str, Any]) -> str:
    """Recompute the content address of a snapshot payload."""
    canonical = canonical_json(
        {field: payload.get(field) for field in _SNAPSHOT_FIELDS}
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# asset refs / path validation
# ---------------------------------------------------------------------------


def _asset_to_dict(asset: Any) -> dict[str, Any]:
    if isinstance(asset, Mapping):
        data = dict(asset)
    elif hasattr(asset, "model_dump"):
        data = dict(asset.model_dump(mode="json"))
    else:
        data = {
            key: getattr(asset, key)
            for key in ("kind", "source", "asset_id", "snapshot_hash")
            if hasattr(asset, key)
        }
    data["snapshot_hash"] = normalize_snapshot_hash(data.get("snapshot_hash", ""))
    return data


def _validate_relative_path(raw: Any) -> str:
    """Strictly validate a snapshot file path.

    Rejects absolute paths, ``..`` traversal, empty / ``.`` components,
    backslashes (Windows separators), drive letters and non-canonical
    spellings such as ``a//b``.
    """
    if not isinstance(raw, str):
        raise ValueError(f"snapshot file path must be a string, got {type(raw).__name__}")
    text = raw.strip()
    if not text:
        raise ValueError("snapshot file path must not be empty")
    if "\x00" in text:
        raise ValueError(f"snapshot file path contains NUL byte: {raw!r}")
    if "\\" in text:
        raise ValueError(f"snapshot file path must use '/' separators: {raw!r}")
    if text.startswith("/"):
        raise ValueError(f"snapshot file path must be relative: {raw!r}")
    path = PurePosixPath(text)
    if path.is_absolute():
        raise ValueError(f"snapshot file path must be relative: {raw!r}")
    if path.as_posix() != text:
        raise ValueError(f"snapshot file path is not canonical: {raw!r}")
    parts = path.parts
    if not parts:
        raise ValueError(f"snapshot file path is empty: {raw!r}")
    for part in parts:
        if part in {"", ".", ".."}:
            raise ValueError(f"snapshot file path traversal is not allowed: {raw!r}")
        if len(part) >= 2 and part[1] == ":":
            raise ValueError(f"snapshot file path must not contain a drive: {raw!r}")
    return text


def _normalize_file_entry(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("snapshot content.files entries must be objects")
    path = _validate_relative_path(raw.get("path"))
    content = raw.get("content")
    if not isinstance(content, str):
        raise ValueError(f"snapshot file {path!r} content must be a string")
    encoding = raw.get("encoding") or "utf-8"
    if encoding not in _ALLOWED_FILE_ENCODINGS:
        raise ValueError(
            f"snapshot file {path!r} has unsupported encoding {encoding!r}"
        )
    if encoding == "base64":
        try:
            base64.b64decode(content.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise ValueError(
                f"snapshot file {path!r} is not valid base64 content"
            ) from exc
    executable = raw.get("executable", False)
    return {
        "path": path,
        "content": content,
        "encoding": encoding,
        "executable": bool(executable),
    }


def _extract_files(content: Any) -> list[dict[str, Any]]:
    if content is None:
        return []
    if not isinstance(content, Mapping):
        raise ValueError("snapshot content must be an object")
    files = content.get("files")
    if files is None:
        return []
    if not isinstance(files, list):
        raise ValueError("snapshot content.files must be a list")
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in files:
        file_entry = _normalize_file_entry(entry)
        if file_entry["path"] in seen:
            raise ValueError(
                f"snapshot contains duplicate file path {file_entry['path']!r}"
            )
        seen.add(file_entry["path"])
        resolved.append(file_entry)
    return resolved


# ---------------------------------------------------------------------------
# HTTP reverse-pull + integrity verification
# ---------------------------------------------------------------------------


def _fetch_snapshot(base_url: str, snapshot_hash: str) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/v1/snapshots/{quote(snapshot_hash, safe=':')}"
    try:
        with httpx.Client(timeout=SNAPSHOT_TIMEOUT_SECONDS) as client:
            response = client.get(url)
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        raise ValueError(
            f"failed to fetch snapshot {snapshot_hash!r} from {url}: "
            f"HTTP {exc.response.status_code}"
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise ValueError(
            f"failed to fetch snapshot {snapshot_hash!r} from {url}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ValueError(
            f"snapshot {snapshot_hash!r} response must be a JSON object"
        )
    return payload


def _verify_snapshot(
    snapshot: Mapping[str, Any], *, asset: Mapping[str, Any]
) -> None:
    expected_hash = normalize_snapshot_hash(str(asset.get("snapshot_hash", "")))
    returned_hash = normalize_snapshot_hash(str(snapshot.get("snapshot_hash", "")))
    if returned_hash != expected_hash:
        raise ValueError(
            "snapshot hash mismatch: requested "
            f"{expected_hash!r}, studio returned {returned_hash!r}"
        )

    expected_schema = SNAPSHOT_SCHEMA_VERSION
    returned_schema = snapshot.get("schema_version") or expected_schema
    if returned_schema != expected_schema:
        raise ValueError(
            f"unsupported snapshot schema_version {returned_schema!r}, "
            f"expected {expected_schema!r}"
        )

    # Identity fields must describe the asset the caller asked for; otherwise a
    # valid snapshot for a different skill could be mounted under this id.
    for field in ("kind", "asset_id", "source"):
        expected = str(asset.get(field, ""))
        actual = str(snapshot.get(field, ""))
        if expected and actual and expected != actual:
            raise ValueError(
                f"snapshot {field} mismatch: requested {expected!r}, "
                f"studio returned {actual!r}"
            )

    payload = {
        "schema_version": expected_schema,
        "kind": snapshot.get("kind"),
        "asset_id": snapshot.get("asset_id"),
        "source": snapshot.get("source"),
        "source_revision": snapshot.get("source_revision"),
        "content": snapshot.get("content"),
    }
    recomputed = compute_snapshot_hash(payload)
    if recomputed != expected_hash:
        raise ValueError(
            "snapshot integrity check failed: canonical sha256 "
            f"{recomputed!r} != requested {expected_hash!r}"
        )


# ---------------------------------------------------------------------------
# audit manifest
# ---------------------------------------------------------------------------


def _manifest_entry(
    asset: Mapping[str, Any],
    *,
    resolved: bool,
    files: Iterable[Mapping[str, Any]] = (),
    source_revision: Any = None,
    error: str | None = None,
) -> dict[str, Any]:
    file_list = list(files)
    entry: dict[str, Any] = {
        "kind": asset.get("kind"),
        "asset_id": asset.get("asset_id"),
        "source": asset.get("source"),
        "snapshot_hash": normalize_snapshot_hash(
            str(asset.get("snapshot_hash", ""))
        ),
        "source_revision": (
            source_revision
            if source_revision is not None
            else asset.get("source_revision")
        ),
        "resolved": resolved,
        "file_count": len(file_list),
        # Audit only: absolute local paths and file contents never enter here.
        "files": [
            {"path": item["path"], "executable": bool(item.get("executable"))}
            for item in file_list
        ],
    }
    if error:
        entry["error"] = error
    return entry


def _write_manifest(attempt_dir: Path, entries: Iterable[Mapping[str, Any]]) -> None:
    attempt_dir = Path(attempt_dir)
    attempt_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": MOUNTED_ASSETS_SCHEMA_VERSION,
        "resolved_at": datetime.now(timezone.utc).isoformat(),
        "assets": list(entries),
    }
    (attempt_dir / "mounted_assets.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def write_asset_refs_manifest(
    assets: list[Any], *, attempt_dir: Path
) -> list[dict[str, Any]]:
    """Write a manifest of unresolved asset refs and return placeholder results.

    Used by ``agent="fake"`` and any offline environment where no studio base
    URL is configured: the immutable references are still audited, but no
    content is fetched and no files are fabricated.
    """
    if not assets:
        return []
    resolved: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for asset in assets:
        data = _asset_to_dict(asset)
        resolved.append(
            {
                "kind": data.get("kind"),
                "asset_id": data.get("asset_id"),
                "source": data.get("source"),
                "source_revision": data.get("source_revision"),
                "snapshot_hash": data["snapshot_hash"],
                "resolved": False,
                "files": [],
            }
        )
        entries.append(
            _manifest_entry(
                data,
                resolved=False,
                error="studio_base_url_not_configured",
            )
        )
    _write_manifest(attempt_dir, entries)
    return resolved


def write_resolved_assets_manifest(
    assets: list[Any], *, attempt_dir: Path
) -> list[dict[str, Any]]:
    """Write the audit manifest for already-resolved asset dicts.

    Adapters may receive assets that a caller resolved earlier (e.g. a reused
    dispatch plan).  The audit file must still exist without re-fetching.
    """
    if not assets:
        return []
    entries: list[dict[str, Any]] = []
    for asset in assets:
        data = dict(asset) if isinstance(asset, Mapping) else _asset_to_dict(asset)
        entries.append(
            _manifest_entry(
                data,
                resolved=bool(data.get("resolved")),
                files=data.get("files") or (),
                source_revision=data.get("source_revision"),
            )
        )
    _write_manifest(attempt_dir, entries)
    return list(assets)


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------


def resolve_run_assets(
    assets: list[AssetRef],
    *,
    attempt_dir: Path,
    studio_base_url: str | None = None,
) -> list[dict[str, Any]]:
    """Resolve ``RunSpec.assets`` into validated file lists.

    * Empty ``assets`` -> ``[]`` and no side effects.
    * With a studio base URL (explicit or ``SKILL_STUDIO_BASE_URL``) every
      asset is pulled from ``GET /v1/snapshots/{snapshot_hash}`` and verified.
    * Without a base URL, refs are recorded in ``mounted_assets.json`` but no
      HTTP call is made (offline / fake-agent contract runs).

    Raises ``ValueError`` for network failures, hash mismatches, tampered
    content, unsafe file paths or unsupported encodings.
    """
    if not assets:
        return []

    base_url = (studio_base_url or os.environ.get(STUDIO_BASE_URL_ENV, "")).strip()
    base_url = base_url.rstrip("/") or None

    resolved_assets: list[dict[str, Any]] = []
    manifest_entries: list[dict[str, Any]] = []

    for asset in assets:
        data = _asset_to_dict(asset)
        if not base_url:
            resolved_assets.append(
                {
                    "kind": data.get("kind"),
                    "asset_id": data.get("asset_id"),
                    "source": data.get("source"),
                    "source_revision": data.get("source_revision"),
                    "snapshot_hash": data["snapshot_hash"],
                    "resolved": False,
                    "files": [],
                    "skip_reason": "studio_base_url_not_configured",
                }
            )
            manifest_entries.append(
                _manifest_entry(
                    data,
                    resolved=False,
                    error="studio_base_url_not_configured",
                )
            )
            continue

        snapshot_hash = data["snapshot_hash"]
        snapshot = _fetch_snapshot(base_url, snapshot_hash)
        _verify_snapshot(snapshot, asset=data)
        files = _extract_files(snapshot.get("content"))
        source_revision = snapshot.get("source_revision")
        resolved_assets.append(
            {
                "kind": snapshot.get("kind") or data.get("kind"),
                "asset_id": snapshot.get("asset_id") or data.get("asset_id"),
                "source": snapshot.get("source") or data.get("source"),
                "source_revision": source_revision,
                "snapshot_hash": snapshot_hash,
                "resolved": True,
                "files": files,
            }
        )
        manifest_entries.append(
            _manifest_entry(
                data,
                resolved=True,
                files=files,
                source_revision=source_revision,
            )
        )

    _write_manifest(attempt_dir, manifest_entries)
    return resolved_assets


__all__ = [
    "MOUNTED_ASSETS_SCHEMA_VERSION",
    "SNAPSHOT_SCHEMA_VERSION",
    "STUDIO_BASE_URL_ENV",
    "canonical_json",
    "compute_snapshot_hash",
    "normalize_snapshot_hash",
    "resolve_run_assets",
    "write_asset_refs_manifest",
    "write_resolved_assets_manifest",
]