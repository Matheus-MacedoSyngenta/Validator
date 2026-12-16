"""Read a configured Microsoft 365 document library through Microsoft Graph."""
import base64
import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.client import HTTPException, HTTPResponse
from typing import Literal, overload
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from dotenv import dotenv_values

from .sources import SourceFile, SourceReadError

GRAPH = "https://graph.microsoft.com/v1.0"
PREFIX = "D2DV_SHAREPOINT_"


class SharePointError(SourceReadError):
    """A diagnostic suitable for display without private links or tokens."""


@dataclass(frozen=True)
class Library:
    tenant: UUID
    client: UUID
    secret: str = field(repr=False)
    drive: str

    @classmethod
    def configured(cls) -> "Library | None":
        local = dotenv_values(".env")
        tenant, client, secret, drive = (os.getenv(PREFIX + key) or local.get(PREFIX + key)
                                         for key in ("TENANT_ID", "CLIENT_ID", "CLIENT_SECRET", "DRIVE_ID"))
        if not any((tenant, client, secret, drive)):
            return None
        try:
            if not all((tenant, client, secret, drive)) or not re.fullmatch(r"[A-Za-z0-9!_-]+", drive):
                raise ValueError
            return cls(UUID(tenant), UUID(client), secret, drive)
        except ValueError:
            raise SharePointError("Check the four SharePoint settings and restart the validator.") from None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl) -> None:
        return None


def secure_host(url: str) -> str:
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.username is None and parts.password is None
                and parts.port in (None, 443) and not re.search(r"[\s\\\x00-\x1f]", url)):
            return parts.hostname or ""
    except ValueError:
        pass
    return ""


class Graph:
    def __init__(self, library: Library) -> None:
        self.library = library
        self.drive_url = f"{GRAPH}/drives/{library.drive}"
        self.opener = build_opener(NoRedirect())
        self.token = ""
        self.expires = 0.0

    @overload
    def open(self, req: Request) -> HTTPResponse: ...

    @overload
    def open(self, req: Request, *, allow_download_redirect: Literal[True]) -> HTTPResponse | str: ...

    def open(self, req: Request, *, allow_download_redirect: bool = False) -> HTTPResponse | str:
        for attempt in range(3):
            try:
                return self.opener.open(req, timeout=30)
            except HTTPError as exc:
                with exc:
                    if allow_download_redirect and exc.code in (301, 302, 303, 307, 308):
                        return exc.headers.get("Location", "")
                    if exc.code in (429, 502, 503, 504) and attempt < 2:
                        wait = exc.headers.get("Retry-After", "")
                        delay = int(wait) if wait.isascii() and wait.isdigit() and len(wait) < 6 else 2 ** attempt
                        if delay <= 30:
                            time.sleep(delay)
                            continue
                    if exc.code in (401, 403):
                        raise SharePointError("Microsoft denied access. Check the app credential and read grant for this library.") from None
                    if exc.code == 404:
                        raise SharePointError("Microsoft could not find that item in the configured library.") from None
                    raise SharePointError(f"Microsoft returned HTTP {exc.code}. Check the connection and retry.") from None
            except (OSError, HTTPException):
                raise SharePointError("Could not reach Microsoft 365. Check the network and retry.") from None
        raise SharePointError("Microsoft 365 is temporarily unavailable.")

    def read_json(self, req: Request) -> dict:
        with self.open(req) as response:
            try:
                data = json.load(response)
                if isinstance(data, dict):
                    return data
            except (ValueError, OSError, HTTPException):
                pass
        raise SharePointError("Microsoft returned an unreadable response.")

    def authorized(self, url: str) -> Request:
        if not url.startswith(GRAPH + "/") or secure_host(url) != "graph.microsoft.com":
            raise SharePointError("Invalid Microsoft Graph resource address.")
        if time.monotonic() >= self.expires:
            form = urlencode(dict(client_id=str(self.library.client), client_secret=self.library.secret,
                                  grant_type="client_credentials", scope="https://graph.microsoft.com/.default"))
            login = f"https://login.microsoftonline.com/{self.library.tenant}/oauth2/v2.0/token"
            data = self.read_json(Request(login, data=form.encode("ascii"), method="POST"))
            self.token = data.get("access_token")
            if not isinstance(self.token, str) or not self.token:
                raise SharePointError("Microsoft did not issue an access token.")
            self.expires = time.monotonic() + max(0, int(data.get("expires_in", 3600)) - 60)
        return Request(url, headers={"Authorization": "Bearer " + self.token})

    def root(self) -> dict:
        item = self.read_json(self.authorized(self.drive_url + "/root"))
        if not secure_host(item.get("webUrl", "")).endswith(".sharepoint.com") or "folder" not in item:
            raise SharePointError("Use a Microsoft 365 business document library in the public cloud.")
        return item

    def resolve(self, link: str, root: dict) -> dict:
        library_url = root["webUrl"]
        if secure_host(link) != secure_host(library_url):
            raise SharePointError("Use a link from the configured SharePoint or OneDrive for Business library.")
        parts = urlsplit(link)
        library_path = unquote(urlsplit(library_url).path).rstrip("/")
        path = unquote(parts.path).rstrip("/")
        if re.match(r"^/:[a-z]:/r/", path, re.I):
            path = path[6:]  # A path-based Copy link.
        if path.lower().endswith("/forms/allitems.aspx") or path.lower().endswith("/_layouts/15/onedrive.aspx"):
            params = {key.lower(): value for key, value in parse_qs(parts.query).items()}
            folder = params.get("id") or params.get("rootfolder")
            if folder:
                path = folder[0].rstrip("/")
            elif path.lower().endswith("/forms/allitems.aspx"):
                path = path.rsplit("/", 2)[0]
            else:
                raise SharePointError("Use the link to a specific OneDrive file or folder.")
        if path.casefold() == library_path.casefold():
            return root
        if path.casefold().startswith(library_path.casefold() + "/"):
            relative = path[len(library_path) + 1:]
            if any(segment in {"", ".", ".."} for segment in relative.split("/")):
                raise SharePointError("Use a file or folder link inside the configured library.")
            url = self.drive_url + "/root:/" + quote(relative, safe="/")
        else:
            encoded = base64.urlsafe_b64encode(link.encode()).rstrip(b"=").decode()
            url = GRAPH + "/shares/u!" + encoded + "/driveItem"
        item = self.read_json(self.authorized(url))
        if item.get("parentReference", {}).get("driveId") != self.library.drive:
            raise SharePointError("The link points outside the configured library.")
        return item

    def children(self, item_url: str) -> Iterator[dict]:
        url = item_url + "/children"
        pages: set[str] = set()
        while url:
            if url in pages:
                raise SharePointError("Microsoft repeated a page while listing this folder.")
            pages.add(url)
            page = self.read_json(self.authorized(url))
            if not isinstance(page.get("value"), list):
                raise SharePointError("Microsoft returned an incomplete folder listing.")
            yield from page["value"]
            url = page.get("@odata.nextLink")

    @contextmanager
    def content(self, item_url: str, host: str) -> Iterator[HTTPResponse]:
        response = self.open(self.authorized(item_url + "/content"), allow_download_redirect=True)
        for _ in range(4):
            if not isinstance(response, str):
                with response:
                    yield response
                return
            destination = secure_host(response)
            if destination != host and not destination.endswith(".files.1drv.com"):
                raise SharePointError("Microsoft returned an unrecognized file download address.")
            # Graph's short-lived download URL carries its own authorization.
            response = self.open(Request(response), allow_download_redirect=True)
        if not isinstance(response, str):
            response.close()
        raise SharePointError("Too many Microsoft file download redirects.")


@dataclass
class SharePointSource:
    library: Library
    links: list[str]

    def files(self) -> Iterator[SourceFile]:
        graph = Graph(self.library)
        root = graph.root()
        pending = [graph.resolve(link, root) for link in self.links]
        host = secure_host(root["webUrl"])
        seen: set[str] = set()
        found = False
        try:
            while pending:
                item = pending.pop()
                item_id = item["id"]
                if item.get("remoteItem") or item.get("parentReference", {}).get("driveId", self.library.drive) != self.library.drive:
                    raise SharePointError("The selection contains a shortcut or an item outside the configured library.")
                if item_id in seen:
                    continue
                seen.add(item_id)
                url = graph.drive_url + "/items/" + quote(item_id, safe="")
                if "folder" in item:
                    pending.extend(graph.children(url))
                elif "file" in item:
                    with graph.content(url, host) as stream:
                        yield SourceFile(item["name"], url, stream, expected_size=item["size"])
                    found = True
                else:
                    raise SharePointError("The selection contains an item Microsoft cannot provide as a file or folder.")
        except (KeyError, TypeError, HTTPException):
            raise SharePointError("The Microsoft 365 response was incomplete. Retry the import.") from None
        if not found:
            raise SharePointError("The selected SharePoint folders contain no files.")

