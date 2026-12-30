"""
Read-only Power BI & Microsoft Fabric REST API Client.

Features:
- Strict read-only guard: only GET calls and `POST .../getDefinition` metadata reads are allowed.
- Dual HTTP transport: Python stdlib `urllib` first, with automatic fallback to `curl` passing
  `Authorization: Bearer <token>` on stdin (`-H @-`) so corporate proxies work seamlessly and
  tokens never appear in OS process command-line arguments.
- Automatic 429 Retry-After handling and Fabric 202 Long-Running Operation (LRO) polling.
"""

from __future__ import annotations

import base64
import email.utils
import http.client
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .auth import TokenProvider

PBI_BASE = "https://api.powerbi.com/v1.0/myorg/"
FABRIC_BASE = "https://api.fabric.microsoft.com/v1/"

_ALLOWED_EXACT_HOSTS = frozenset({"api.powerbi.com", "api.fabric.microsoft.com"})
_ALLOWED_HOST_SUFFIXES = (
    ".api.fabric.microsoft.com",
    ".api.powerbi.com",
    ".analysis.windows.net",
    ".pbidedicated.windows.net",
)


def _parse_retry_after(
    header_value: str | None,
    *,
    default: float = 30.0,
    minimum: float = 5.0,
    maximum: float = 120.0,
) -> float:
    """Parse an HTTP Retry-After header (delay-seconds or RFC 7231 HTTP-date) with safe clamping."""
    raw = str(header_value or "").strip()
    if not raw:
        return max(minimum, min(default, maximum))
    try:
        secs = float(raw)
        return max(minimum, min(secs, maximum))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(minimum, min(delta, maximum))
    except (TypeError, ValueError, OverflowError):
        return max(minimum, min(default, maximum))


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: str

    def json(self) -> dict:
        return json.loads(self.body) if self.body.strip() else {}


class PowerBiReadOnlyClient:
    """Strictly read-only client for Power BI REST API and Fabric Semantic Model / Report definitions."""

    def __init__(self, token_provider: TokenProvider, prefer_curl: bool = False, log_fn: Callable[[str], None] | None = None):
        self.token_provider = token_provider
        self.prefer_curl = prefer_curl
        self.log_fn = log_fn
        self._curl_bin = shutil.which("curl.exe") or shutil.which("curl")
        self._ssl_ctx = ssl.create_default_context()
        self._proxies = urllib.request.getproxies()
        self._tls = threading.local()

    def _assert_allowed_host(self, url: str) -> None:
        parsed = urllib.parse.urlsplit(url)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            raise PermissionError(f"Blocked request with empty host: {url}")
        if scheme == "https" and (host in _ALLOWED_EXACT_HOSTS or host.endswith(_ALLOWED_HOST_SUFFIXES)):
            return
        # Allow local mock test servers only when module-level PBI_BASE or FABRIC_BASE is explicitly patched to localhost
        for base in (PBI_BASE, FABRIC_BASE):
            bp = urllib.parse.urlsplit(base)
            bhost = (bp.hostname or "").lower()
            if bhost in ("127.0.0.1", "localhost") and scheme == (bp.scheme or "").lower() and host == bhost and parsed.port == bp.port:
                return
        raise PermissionError(f"Blocked bearer-token request to disallowed host or scheme: {url}")

    def _assert_readonly(self, method: str, url: str) -> None:
        self._assert_allowed_host(url)
        m = method.upper()
        if m == "GET":
            return
        parsed = urllib.parse.urlsplit(url)
        path_low = (parsed.path or "").rstrip("/").lower()
        if m == "POST" and path_low.endswith("/getdefinition"):
            return
        raise PermissionError(f"Blocked non-read-only HTTP call: {method} {url}")

    def _get_persistent_conn(self, scheme: str, host: str, port: int) -> http.client.HTTPConnection:
        conns: dict[tuple[str, str, int], http.client.HTTPConnection] = getattr(self._tls, "conns", None)
        if conns is None:
            conns = {}
            self._tls.conns = conns
        key = (scheme, host, port)
        conn = conns.get(key)
        if conn is None:
            if scheme == "https":
                conn = http.client.HTTPSConnection(host, port=port, timeout=120, context=self._ssl_ctx)
            else:
                conn = http.client.HTTPConnection(host, port=port, timeout=120)
            conns[key] = conn
        return conn

    def _drop_persistent_conn(self, scheme: str, host: str, port: int) -> None:
        conns: dict[tuple[str, str, int], http.client.HTTPConnection] | None = getattr(self._tls, "conns", None)
        if conns:
            old = conns.pop((scheme, host, port), None)
            if old is not None:
                try:
                    old.close()
                except Exception:
                    pass

    def _request_urllib(self, method: str, url: str, token: str) -> HttpResponse:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        body_bytes: bytes | None = None
        if method.upper() == "POST":
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = "0"
            body_bytes = b""

        if not self._proxies:
            parsed = urllib.parse.urlsplit(url)
            scheme = (parsed.scheme or "https").lower()
            host = parsed.hostname or ""
            port = parsed.port or (443 if scheme == "https" else 80)
            target = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
            if host and scheme in ("https", "http"):
                for conn_try in range(2):
                    conn = self._get_persistent_conn(scheme, host, port)
                    try:
                        conn.request(method.upper(), target, body=body_bytes, headers=headers)
                        resp = conn.getresponse()
                        raw = resp.read()
                        hdrs = {k.lower(): v for k, v in resp.getheaders()}
                        if hdrs.get("connection", "").lower() == "close":
                            self._drop_persistent_conn(scheme, host, port)
                        return HttpResponse(
                            status=resp.status,
                            headers=hdrs,
                            body=raw.decode("utf-8", errors="replace"),
                        )
                    except (http.client.HTTPException, OSError, EOFError) as exc:
                        self._drop_persistent_conn(scheme, host, port)
                        if conn_try == 1:
                            raise urllib.error.URLError(exc) from exc

        req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=120, context=self._ssl_ctx) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                body = resp.read().decode("utf-8", errors="replace")
                return HttpResponse(status=resp.status, headers=hdrs, body=body)
        except urllib.error.HTTPError as err:
            hdrs = {k.lower(): v for k, v in (err.headers.items() if err.headers else [])}
            body = err.read().decode("utf-8", errors="replace") if err.fp else ""
            return HttpResponse(status=err.code, headers=hdrs, body=body)

    def _request_curl(self, method: str, url: str, token: str) -> HttpResponse:
        if not self._curl_bin:
            raise RuntimeError("curl is not available for proxy fallback.")
        with tempfile.NamedTemporaryFile(delete=False, mode="w+", encoding="utf-8") as hdr_tmp:
            hdr_path = Path(hdr_tmp.name)
        try:
            args = [
                self._curl_bin,
                "-s",
                "-S",
                "--max-time",
                "120",
                "-H",
                "@-",
                "-D",
                str(hdr_path),
                "-w",
                "\n%{http_code}",
            ]
            if method.upper() == "POST":
                args += ["-X", "POST", "-H", "Content-Type: application/json", "--data", ""]
            args.append(url)
            res = subprocess.run(
                args,
                input=f"Authorization: Bearer {token}\n",
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=135,
            )
            if res.returncode != 0:
                raise RuntimeError(f"curl transport error ({res.returncode}): {(res.stderr or res.stdout or '').strip()}")
            lines = (res.stdout or "").splitlines()
            status = int(lines[-1].strip()) if lines else 0
            body = "\n".join(lines[:-1])
            headers: dict[str, str] = {}
            if hdr_path.exists():
                for line in hdr_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    if ":" in line:
                        k, _, v = line.partition(":")
                        headers[k.strip().lower()] = v.strip()
            return HttpResponse(status=status, headers=headers, body=body)
        finally:
            hdr_path.unlink(missing_ok=True)

    def request(self, method: str, url: str, max_retries: int = 6) -> HttpResponse:
        self._assert_readonly(method, url)
        for attempt in range(1, max_retries + 1):
            token = self.token_provider.get_token()
            try:
                if self.prefer_curl:
                    resp = self._request_curl(method, url, token)
                else:
                    try:
                        resp = self._request_urllib(method, url, token)
                    except urllib.error.URLError:
                        if not self._curl_bin:
                            raise
                        self.prefer_curl = True
                        if self.log_fn:
                            self.log_fn("Switched HTTP transport to system curl for corporate proxy compatibility.")
                        resp = self._request_curl(method, url, token)
            except Exception:
                if attempt == max_retries:
                    raise
                time.sleep(2 * attempt)
                continue

            if resp.status == 401 and attempt == 1 and hasattr(self.token_provider, "refresh_on_unauthorized"):
                try:
                    if self.log_fn:
                        self.log_fn("Session token expired during scan; refreshing token automatically...")
                    self.token_provider.refresh_on_unauthorized()
                    continue
                except Exception:
                    pass

            if resp.status == 429 and attempt < max_retries:
                wait_sec = _parse_retry_after(resp.headers.get("retry-after"), default=30.0, minimum=5.0, maximum=120.0)
                if self.log_fn:
                    self.log_fn(f"API rate-limited (429), waiting {wait_sec:.0f}s...")
                time.sleep(wait_sec)
                continue
            return resp
        raise RuntimeError(f"Exhausted retries for {url}")

    def _request_urllib_bytes(self, method: str, url: str, token: str) -> tuple[int, dict[str, str], bytes]:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "*/*",
            "Connection": "keep-alive",
        }
        body_bytes: bytes | None = None
        if method.upper() == "POST":
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = "0"
            body_bytes = b""

        if not self._proxies:
            parsed = urllib.parse.urlsplit(url)
            scheme = (parsed.scheme or "https").lower()
            host = parsed.hostname or ""
            port = parsed.port or (443 if scheme == "https" else 80)
            target = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
            if host and scheme in ("https", "http"):
                for conn_try in range(2):
                    conn = self._get_persistent_conn(scheme, host, port)
                    try:
                        conn.request(method.upper(), target, body=body_bytes, headers=headers)
                        resp = conn.getresponse()
                        raw = resp.read()
                        hdrs = {k.lower(): v for k, v in resp.getheaders()}
                        if hdrs.get("connection", "").lower() == "close":
                            self._drop_persistent_conn(scheme, host, port)
                        return resp.status, hdrs, raw
                    except (http.client.HTTPException, OSError, EOFError) as exc:
                        self._drop_persistent_conn(scheme, host, port)
                        if conn_try == 1:
                            raise urllib.error.URLError(exc) from exc

        req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=240, context=self._ssl_ctx) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, hdrs, resp.read()
        except urllib.error.HTTPError as err:
            hdrs = {k.lower(): v for k, v in (err.headers.items() if err.headers else [])}
            raw = err.read() if err.fp else b""
            return err.code, hdrs, raw

    def _request_curl_bytes(self, method: str, url: str, token: str) -> tuple[int, dict[str, str], bytes]:
        if not self._curl_bin:
            raise RuntimeError("curl is not available for proxy fallback.")
        with tempfile.NamedTemporaryFile(delete=False, mode="w+", encoding="utf-8") as hdr_tmp:
            hdr_path = Path(hdr_tmp.name)
        with tempfile.NamedTemporaryFile(delete=False) as out_tmp:
            out_path = Path(out_tmp.name)
        try:
            args = [
                self._curl_bin,
                "-s",
                "-S",
                "--max-time",
                "240",
                "-H",
                "@-",
                "-D",
                str(hdr_path),
                "-o",
                str(out_path),
                "-w",
                "%{http_code}",
            ]
            if method.upper() == "POST":
                args += ["-X", "POST", "-H", "Content-Type: application/json", "--data", ""]
            args.append(url)
            res = subprocess.run(
                args,
                input=f"Authorization: Bearer {token}\n",
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=260,
            )
            if res.returncode != 0:
                raise RuntimeError(f"curl transport error ({res.returncode}): {(res.stderr or res.stdout or '').strip()}")
            code_txt = (res.stdout or "").strip().splitlines()
            status = int(code_txt[-1].strip()) if code_txt else 0
            raw = out_path.read_bytes() if out_path.exists() else b""
            headers: dict[str, str] = {}
            if hdr_path.exists():
                for line in hdr_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    if ":" in line:
                        k, _, v = line.partition(":")
                        headers[k.strip().lower()] = v.strip()
            return status, headers, raw
        finally:
            hdr_path.unlink(missing_ok=True)
            out_path.unlink(missing_ok=True)

    def request_bytes(self, method: str, url: str, max_retries: int = 4) -> tuple[int, dict[str, str], bytes]:
        """Binary-safe read-only HTTP request supporting corporate proxies, 401 refresh, and 429 retry."""
        self._assert_readonly(method, url)
        for attempt in range(1, max_retries + 1):
            token = self.token_provider.get_token()
            try:
                if self.prefer_curl:
                    status, hdrs, raw = self._request_curl_bytes(method, url, token)
                else:
                    try:
                        status, hdrs, raw = self._request_urllib_bytes(method, url, token)
                    except urllib.error.URLError:
                        if not self._curl_bin:
                            raise
                        self.prefer_curl = True
                        if self.log_fn:
                            self.log_fn("Switched HTTP transport to system curl for corporate proxy compatibility.")
                        status, hdrs, raw = self._request_curl_bytes(method, url, token)
            except Exception:
                if attempt == max_retries:
                    raise
                time.sleep(2 * attempt)
                continue

            if status == 401 and attempt == 1 and hasattr(self.token_provider, "refresh_on_unauthorized"):
                try:
                    if self.log_fn:
                        self.log_fn("Session token expired during binary download; refreshing token automatically...")
                    self.token_provider.refresh_on_unauthorized()
                    continue
                except Exception:
                    pass

            if status == 429 and attempt < max_retries:
                wait_sec = _parse_retry_after(hdrs.get("retry-after"), default=30.0, minimum=5.0, maximum=120.0)
                if self.log_fn:
                    self.log_fn(f"API rate-limited (429), waiting {wait_sec:.0f}s...")
                time.sleep(wait_sec)
                continue
            return status, hdrs, raw
        raise RuntimeError(f"Exhausted retries for {url}")

    def export_report_pbix(self, workspace_id: str, report_id: str, dest_path: str | Path) -> Path:
        """Opt-in read-only `.pbix` export (IncludeModel) for restricted Pro workspaces lacking Fabric getDefinition."""
        url = f"{PBI_BASE}groups/{workspace_id}/reports/{report_id}/Export?downloadType=IncludeModel"
        status, _hdrs, raw = self.request_bytes("GET", url)
        if status != 200:
            snippet = raw.decode("utf-8", errors="replace").replace("\n", " ")[:240]
            raise RuntimeError(
                f"HTTP {status} exporting report PBIX ({report_id}): {snippet} "
                "(Common causes: incremental refresh enabled, DirectQuery-only model, model >1GB, "
                "live-connected thin report without model, or tenant 'Download reports' setting disabled)"
            )
        out = Path(dest_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        return out

    def pbi_get_list(self, relative_path: str) -> list[dict]:
        resp = self.request("GET", PBI_BASE + relative_path.lstrip("/"))
        if resp.status != 200:
            snippet = (resp.body or "").replace("\n", " ")[:240]
            raise RuntimeError(f"HTTP {resp.status} on {relative_path}: {snippet}")
        return list(resp.json().get("value") or [])

    def pbi_get_json(self, relative_path: str) -> dict:
        resp = self.request("GET", PBI_BASE + relative_path.lstrip("/"))
        if resp.status != 200:
            snippet = (resp.body or "").replace("\n", " ")[:240]
            raise RuntimeError(f"HTTP {resp.status} on {relative_path}: {snippet}")
        return resp.json()

    def _fetch_fabric_definition_parts(self, url: str, keep: Callable[[str], bool] | None = None) -> dict[str, str]:
        """Execute a read-only Fabric `getDefinition` POST (supports immediate 200 and async 202 LRO)."""
        resp = self.request("POST", url)
        if resp.status == 200:
            definition = resp.json().get("definition") or {}
        elif resp.status == 202:
            location = resp.headers.get("location") or ""
            if not location:
                raise RuntimeError("HTTP 202 without Location header on getDefinition.")
            # Fabric returns a static Retry-After: 20 header on 202 Accepted even when definitions
            # finish in < 1s. Progressive polling (1s -> 2s -> 4s -> 8s -> server hint) cuts LRO latency ~10x
            # with zero extra API calls on fast definitions while backing off politely on huge models.
            server_hint = _parse_retry_after(resp.headers.get("retry-after"), default=2.0, minimum=1.0, maximum=30.0)
            poll_schedule = (1.0, 2.0, 4.0, 8.0)
            poll_idx = 0
            deadline = time.time() + 300
            definition = {}
            while time.time() < deadline:
                wait_sec = poll_schedule[poll_idx] if poll_idx < len(poll_schedule) else min(server_hint, 12.0)
                poll_idx += 1
                time.sleep(wait_sec)
                poll = self.request("GET", location)
                state = poll.json()
                st = state.get("status")
                if st == "Succeeded":
                    res = self.request("GET", location.rstrip("/") + "/result")
                    if res.status != 200:
                        raise RuntimeError(f"HTTP {res.status} fetching LRO result.")
                    definition = res.json().get("definition") or {}
                    break
                if st == "Failed":
                    raise RuntimeError(f"Fabric getDefinition failed: {json.dumps(state.get('error') or {})}")
            else:
                raise TimeoutError("Fabric getDefinition timed out after 5 minutes.")
        else:
            snippet = (resp.body or "").replace("\n", " ")[:260]
            raise RuntimeError(f"HTTP {resp.status} on getDefinition: {snippet}")

        files: dict[str, str] = {}
        for part in sorted(definition.get("parts") or [], key=lambda p: p.get("path", "")):
            path = part.get("path") or ""
            payload = part.get("payload") or ""
            if path and payload and (keep is None or keep(path)):
                files[path] = base64.b64decode(payload).decode("utf-8", errors="replace")
        return files

    def get_model_tmdl_files(self, workspace_id: str, dataset_id: str) -> dict[str, str]:
        """Fetch full semantic model definition in TMDL format via Fabric REST API (handles 200 & 202 LRO)."""
        url = f"{FABRIC_BASE}workspaces/{workspace_id}/semanticModels/{dataset_id}/getDefinition?format=TMDL"
        return self._fetch_fabric_definition_parts(url)

    def get_report_definition_files(self, workspace_id: str, report_id: str) -> dict[str, str]:
        """Fetch Power BI report layout/PBIR definition via Fabric REST API (drops binary static resources)."""
        url = f"{FABRIC_BASE}workspaces/{workspace_id}/reports/{report_id}/getDefinition"

        def _keep_json(p: str) -> bool:
            low = p.lower()
            return low.endswith((".json", ".pbir")) and "resources/" not in low

        return self._fetch_fabric_definition_parts(url, keep=_keep_json)

    # Alias for callers expecting PR #19 method name
    get_report_definition_parts = get_report_definition_files

    def get_dataflow_definition(self, workspace_id: str, dataflow_id: str) -> dict:
        """Export a Power BI Dataflow Gen1 `model.json` definition (including the full M section document)."""
        resp = self.request("GET", f"{PBI_BASE}groups/{workspace_id}/dataflows/{dataflow_id}")
        if resp.status != 200:
            snippet = (resp.body or "").replace("\n", " ")[:240]
            raise RuntimeError(f"HTTP {resp.status} exporting dataflow {dataflow_id}: {snippet}")
        body = (resp.body or "").lstrip("\ufeff")
        return json.loads(body) if body.strip() else {}

    def get_fabric_dataflow_definition(self, workspace_id: str, dataflow_id: str) -> dict:
        """Export a Microsoft Fabric Dataflow Gen2 definition (`mashup.pq` + `queryMetadata.json`)."""
        url = f"{FABRIC_BASE}workspaces/{workspace_id}/dataflows/{dataflow_id}/getDefinition"
        parts = self._fetch_fabric_definition_parts(url)
        return {"format": "Gen2", "parts": parts} if parts else {}

    def get_dataflow_upstream(self, workspace_id: str, dataflow_id: str) -> list[dict]:
        """List upstream dataflows this dataflow reads from (linked / computed entities)."""
        return self.pbi_get_list(f"groups/{workspace_id}/dataflows/{dataflow_id}/upstreamDataflows")

    def get_dataflow_datasources(self, workspace_id: str, dataflow_id: str) -> list[dict]:
        return self.pbi_get_list(f"groups/{workspace_id}/dataflows/{dataflow_id}/datasources")

    def get_dataset_dataflow_links(self, workspace_id: str) -> list[dict]:
        """Dataset -> dataflow links for one workspace (`datasetObjectId`, `dataflowObjectId`, `workspaceObjectId`)."""
        return self.pbi_get_list(f"groups/{workspace_id}/datasets/upstreamDataflows")

    def _fabric_get_paginated(self, base_url: str, max_pages: int = 20) -> list[dict]:
        """Fetch paginated Microsoft Fabric list endpoints (handles continuationToken / continuationUri)."""
        url = base_url
        items: list[dict] = []
        seen_urls: set[str] = set()
        for _ in range(max_pages):
            if not url or url in seen_urls:
                break
            seen_urls.add(url)
            try:
                resp = self.request("GET", url)
            except Exception as exc:
                if self.log_fn:
                    self.log_fn(f"Fabric list request failed ({url}): {str(exc)[:160]}")
                return items
            if resp.status != 200:
                if self.log_fn:
                    snippet = (resp.body or "").replace("\n", " ")[:180]
                    self.log_fn(f"Fabric list returned HTTP {resp.status} for {url}: {snippet}")
                return items
            try:
                payload = resp.json()
            except ValueError:
                return items
            page_items = payload.get("data") or payload.get("value") or []
            if isinstance(page_items, list):
                items.extend(item for item in page_items if isinstance(item, dict))
            next_uri = str(payload.get("continuationUri") or "").strip()
            next_tok = str(payload.get("continuationToken") or "").strip()
            if next_uri and next_uri.lower().startswith(("https://", "http://")):
                self._assert_allowed_host(next_uri)
                url = next_uri
            elif next_tok:
                sep = "&" if "?" in base_url else "?"
                url = f"{base_url}{sep}continuationToken={urllib.parse.quote(next_tok, safe='')}"
            else:
                break
        return items

    def get_fabric_workspace_items(self, workspace_id: str) -> list[dict]:
        """Fetch Microsoft Fabric items (Lakehouses, Warehouses, Dataflow Gen2, Notebooks) with full pagination."""
        return self._fabric_get_paginated(f"{FABRIC_BASE}workspaces/{workspace_id}/items")

    def get_fabric_notebook_definition(self, workspace_id: str, notebook_id: str) -> dict[str, str]:
        """Fetch Fabric Notebook definition parts (`notebook-content.py` / `.ipynb` / `.platform`) via getDefinition."""
        url = f"{FABRIC_BASE}workspaces/{workspace_id}/notebooks/{notebook_id}/getDefinition"
        return self._fetch_fabric_definition_parts(url)

    def get_fabric_lakehouse_tables(self, workspace_id: str, lakehouse_id: str) -> list[dict]:
        """List Delta tables inside a Fabric Lakehouse (handles continuationToken / continuationUri up to 20 pages)."""
        return self._fabric_get_paginated(f"{FABRIC_BASE}workspaces/{workspace_id}/lakehouses/{lakehouse_id}/tables")
