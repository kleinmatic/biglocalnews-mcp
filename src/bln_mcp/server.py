"""MCP server exposing Big Local News (biglocalnews.org) as tools.

Wraps the official `bln` Python client with a small, read-mostly tool surface
suited to chat-style use. File reads are inlined when small and a recognized
text MIME type; otherwise the caller gets a time-limited signed download URL.

Configuration (env):

  BLN_API_TOKEN              required — personal token from biglocalnews.org
  BLN_TIER                   prod (default) | dev | local
  BLN_MAX_INLINE_BYTES       default 1048576 (1 MiB)
  BLN_INLINE_MIME_ALLOWLIST  comma-separated; default covers common text formats
  MCP_HOST                   default 0.0.0.0
  MCP_PORT                   default 8506
"""

from __future__ import annotations

import logging
import mimetypes
import os
from typing import Any

import requests
from bln import Client
from mcp.server.fastmcp import FastMCP
from starlette.types import Receive, Scope, Send

logger = logging.getLogger("bln_mcp")

# HTTP methods the MCP streamable-http transport actually services:
# POST (client→server messages), GET (server→client SSE stream), DELETE
# (session termination). Everything else (HEAD, OPTIONS, PUT, …) is answered
# 405 by the transport — but only *after* the session manager has allocated a
# transport/session and registered it in its in-memory table. Those sessions
# for never-initialized connections are never reaped, so each such request
# leaks ~35 KB. We reject unsupported methods here, before allocation. See
# _reject_unsupported_methods.
_MCP_METHODS = frozenset({"POST", "GET", "DELETE"})

DEFAULT_INLINE_MIMES = {
    "text/csv",
    "text/plain",
    "text/markdown",
    "text/tab-separated-values",
    "application/json",
    "application/x-ndjson",
    "application/geo+json",
    "application/xml",
    "text/xml",
    "text/html",
}

# Server-asserted Content-Type values that mean "I don't know" and should be
# overridden by a filename-extension guess when one is available. GCS in
# particular returns application/octet-stream for any blob without an
# explicit content type set at upload time, which is the common BLN case.
_GENERIC_MIMES = {None, "", "application/octet-stream", "binary/octet-stream"}

# Extension → MIME overrides for common journalism/data formats that
# Python's stdlib `mimetypes` does not know about by default.
_EXTRA_MIMES = {
    ".geojson": "application/geo+json",
    ".ndjson": "application/x-ndjson",
    ".jsonl": "application/x-ndjson",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".tsv": "text/tab-separated-values",
}


def _guess_mime_from_name(file_name: str) -> str | None:
    """Best-effort filename → MIME, consulting our extras before stdlib."""
    lower = file_name.lower()
    for ext, mime in _EXTRA_MIMES.items():
        if lower.endswith(ext):
            return mime
    guessed, _ = mimetypes.guess_type(file_name)
    return guessed


def _resolve_mime(head_mime: str | None, file_name: str) -> str:
    """Decide the effective MIME for a downloaded file.

    Server-asserted Content-Type wins, except when it's the generic
    application/octet-stream catchall and the filename suggests something
    more specific — in that case we trust the filename. Falls back to
    application/octet-stream when nothing else is known.
    """
    guessed = _guess_mime_from_name(file_name)
    if head_mime not in _GENERIC_MIMES:
        return head_mime.lower()
    if guessed:
        return guessed.lower()
    return "application/octet-stream"


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("Ignoring non-integer %s=%r; using default %d", name, raw, default)
        return default


def _env_mime_set(name: str, default: set[str]) -> set[str]:
    raw = os.environ.get(name)
    if not raw:
        return set(default)
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _tag_name(t: Any) -> str | None:
    """Tags can come back as bare strings (the bln client's `_ungraphql`
    collapses `{id, name}` to the value) or as dicts. Normalize either."""
    if isinstance(t, str):
        return t
    if isinstance(t, dict):
        name = t.get("name")
        return name if isinstance(name, str) else None
    return None


def _project_summary(project: dict[str, Any]) -> dict[str, Any]:
    """Trim a project dict to the fields a chat model actually needs."""
    return {
        "id": project.get("id"),
        "name": project.get("name"),
        "description": project.get("description"),
        "isOpen": project.get("isOpen"),
        "createdAt": project.get("createdAt"),
        "updatedAt": project.get("updatedAt"),
        "fileCount": len(project.get("files") or []),
        "tags": [name for name in (_tag_name(t) for t in (project.get("tags") or [])) if name],
    }


def _file_summary(file_obj: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": file_obj.get("name"),
        "size": file_obj.get("size"),
        "createdAt": file_obj.get("createdAt"),
        "updatedAt": file_obj.get("updatedAt"),
        "projectId": file_obj.get("projectId"),
        "projectName": file_obj.get("projectName"),
    }


def build_server() -> FastMCP:
    """Build a FastMCP instance wired to a BLN client.

    Token, tier, host, and port are read from the environment. Raises
    ValueError if BLN_API_TOKEN is missing.
    """
    token = os.environ.get("BLN_API_TOKEN")
    if not token:
        raise ValueError(
            "BLN_API_TOKEN is required. Generate a personal token at "
            "https://biglocalnews.org/ and set BLN_API_TOKEN."
        )
    tier = os.environ.get("BLN_TIER", "prod")
    max_inline_bytes = _env_int("BLN_MAX_INLINE_BYTES", 1024 * 1024)
    inline_mimes = _env_mime_set("BLN_INLINE_MIME_ALLOWLIST", DEFAULT_INLINE_MIMES)
    host = os.environ.get("MCP_HOST", "0.0.0.0")
    port = _env_int("MCP_PORT", 8506)

    client = Client(token=token, tier=tier)
    mcp = FastMCP("BigLocalNews", host=host, port=port)

    @mcp.tool()
    def whoami() -> dict[str, Any]:
        """Return the BLN account associated with the configured API token.

        Useful as a connectivity / auth sanity check.
        """
        return client.user()

    @mcp.tool()
    def list_my_projects() -> list[dict[str, Any]]:
        """List every BLN project the configured account has access to.

        Returns a trimmed summary per project (id, name, description, isOpen,
        timestamps, file count, tags). Use `get_project` for full detail
        including the file list.
        """
        return [_project_summary(p) for p in client.search_projects()]

    @mcp.tool()
    def search_projects(name_contains: str) -> list[dict[str, Any]]:
        """Find accessible projects whose name contains `name_contains` (case-insensitive substring match).

        Returns the same trimmed summary shape as `list_my_projects`.
        """
        needle = (name_contains or "").lower()
        matches = client.search_projects(
            lambda p: needle in (p.get("name") or "").lower()
        )
        return [_project_summary(p) for p in matches]

    @mcp.tool()
    def list_open_projects() -> list[dict[str, Any]]:
        """List BLN projects marked open (publicly readable on the platform).

        Independent of the configured account's project memberships.
        """
        return [_project_summary(p) for p in client.openProjects()]

    @mcp.tool()
    def get_project(project_id: str) -> dict[str, Any]:
        """Fetch a project by id, including its file list.

        Use ids returned by `list_my_projects`, `search_projects`, or
        `list_open_projects`.
        """
        project = client.get_project_by_id(project_id)
        summary = _project_summary(project)
        summary["files"] = [_file_summary(f) for f in (project.get("files") or [])]
        return summary

    @mcp.tool()
    def list_my_groups() -> list[dict[str, Any]]:
        """List BLN groups the configured account belongs to."""
        return [
            {
                "id": (v.get("group") or {}).get("id"),
                "name": (v.get("group") or {}).get("name"),
                "description": (v.get("group") or {}).get("description"),
                "role": v.get("role"),
            }
            for v in client.groupRoles()
        ]

    @mcp.tool()
    def read_file(project_id: str, file_name: str) -> dict[str, Any]:
        """Fetch a file's contents inline if small and a recognized text format.

        Returns one of:
          - {"content": str, "mime_type": str, "size_bytes": int, ...}
              when the file is within the size cap and an allowlisted text MIME.
          - {"error": str, "download_url": str, "expires": "signed URL — fetch promptly"}
              when too large or non-text. Use the URL or call
              `get_file_download_url` for a fresh one.

        Size cap and MIME allowlist are deployment-configured.
        """
        uri_obj = client.createFileDownloadUri(project_id, file_name)
        if not uri_obj or not uri_obj.get("uri"):
            return {"error": f"No download URI for {file_name!r} in project {project_id!r}"}
        url = uri_obj["uri"]

        head_mime: str | None = None
        head_size: int | None = None
        try:
            head = requests.head(url, allow_redirects=True, timeout=15)
            if head.ok:
                head_mime = (head.headers.get("Content-Type") or "").split(";")[0].strip().lower() or None
                cl = head.headers.get("Content-Length")
                if cl and cl.isdigit():
                    head_size = int(cl)
        except requests.RequestException as exc:
            logger.warning("HEAD failed for %s: %s", file_name, exc)

        effective_mime = _resolve_mime(head_mime, file_name)

        if head_size is not None and head_size > max_inline_bytes:
            return {
                "error": (
                    f"File is {head_size} bytes, exceeds inline cap of "
                    f"{max_inline_bytes} bytes."
                ),
                "mime_type": effective_mime,
                "size_bytes": head_size,
                "download_url": url,
                "expires": "signed URL — fetch promptly",
            }

        if effective_mime not in inline_mimes:
            return {
                "error": (
                    f"MIME type {effective_mime!r} is not in the inline allowlist."
                ),
                "mime_type": effective_mime,
                "size_bytes": head_size,
                "download_url": url,
                "expires": "signed URL — fetch promptly",
            }

        try:
            resp = requests.get(url, timeout=60, stream=True)
            resp.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if total > max_inline_bytes:
                    return {
                        "error": (
                            f"File exceeded inline cap of {max_inline_bytes} bytes "
                            "while streaming."
                        ),
                        "mime_type": effective_mime,
                        "size_bytes": total,
                        "download_url": url,
                        "expires": "signed URL — fetch promptly",
                    }
            body = b"".join(chunks)
        except requests.RequestException as exc:
            return {"error": f"Download failed: {exc}"}

        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            return {
                "error": "File is not valid UTF-8 text.",
                "mime_type": effective_mime,
                "size_bytes": len(body),
                "download_url": url,
                "expires": "signed URL — fetch promptly",
            }

        return {
            "content": text,
            "mime_type": effective_mime,
            "size_bytes": len(body),
            "project_id": project_id,
            "file_name": file_name,
        }

    @mcp.tool()
    def get_file_download_url(project_id: str, file_name: str) -> dict[str, Any]:
        """Return a fresh signed download URL for a file, without fetching it.

        Use when `read_file` indicated the file was too large or non-text, or
        when you just want to hand the URL to the user.
        """
        uri_obj = client.createFileDownloadUri(project_id, file_name)
        if not uri_obj or not uri_obj.get("uri"):
            return {"error": f"No download URI for {file_name!r} in project {project_id!r}"}
        return {
            "download_url": uri_obj["uri"],
            "expires": "signed URL — fetch promptly",
            "project_id": project_id,
            "file_name": file_name,
        }

    return mcp


def _reject_unsupported_methods(app: Any) -> Any:
    """ASGI guard that 405s non-MCP HTTP methods before session allocation.

    The streamable-http session manager creates and registers a transport for
    every inbound HTTP request that lacks a session id *before* it inspects the
    method, then hands off to the transport which 405s anything that isn't
    POST/GET/DELETE. Those orphaned transports are never reaped (no session
    lifecycle ever completes, the idle timeout is unset), so a repeated probe
    such as ``HEAD /mcp`` — e.g. a Docker HEALTHCHECK — leaks one session per
    request until the host runs out of memory.

    We intercept unsupported methods here and answer 405 directly, so the
    request never reaches the session manager and no transport is allocated.
    Supported methods pass through untouched, preserving the normal MCP
    lifecycle (initialize → tool calls → streaming).
    """

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in _MCP_METHODS:
            await send(
                {
                    "type": "http.response.start",
                    "status": 405,
                    "headers": [
                        (b"allow", b"GET, POST, DELETE"),
                        (b"content-type", b"application/json"),
                    ],
                }
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": b'{"error":"Method Not Allowed"}',
                }
            )
            return
        await app(scope, receive, send)

    return guarded


def build_app(server: FastMCP | None = None) -> Any:
    """Return the Starlette ASGI app for the streamable-http transport,
    wrapped in the unsupported-method guard."""
    server = server or build_server()
    return _reject_unsupported_methods(server.streamable_http_app())


def main() -> None:
    import uvicorn

    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    server = build_server()
    app = build_app(server)
    uvicorn.run(
        app,
        host=server.settings.host,
        port=server.settings.port,
        log_level=os.environ.get("LOG_LEVEL", "INFO").lower(),
    )


if __name__ == "__main__":
    main()
