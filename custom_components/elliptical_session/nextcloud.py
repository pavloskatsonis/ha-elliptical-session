"""Minimal WebDAV client for uploading session files to Nextcloud."""

from __future__ import annotations

import logging
import ssl
from urllib.parse import quote

import aiohttp

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)
TIMEOUT = aiohttp.ClientTimeout(total=60)


class NextcloudError(Exception):
    """Upload or connection problem; `reason` is a config-flow error key."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


def _ssl_context(ca_file: str | None, skip_hostname: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if ca_file:
        ctx.load_verify_locations(cafile=ca_file)
        # Allow pinning the server's own certificate (private CA / self-signed).
        ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
        # Python 3.13 adds strict RFC 5280 checks that home-made CAs often fail
        # ("CA cert does not include key usage extension", "Missing Authority Key
        # Identifier"). Signature, chain, expiry and hostname are still verified.
        ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    if skip_hostname:
        ctx.check_hostname = False
    return ctx


class NextcloudClient:
    """Uploads files below <folder> in the user's Nextcloud files over WebDAV."""

    def __init__(
        self,
        hass: HomeAssistant,
        url: str,
        user: str,
        password: str,
        folder: str,
        ca_file: str | None = None,
        skip_hostname: bool = False,
    ) -> None:
        self.hass = hass
        self.url = url.rstrip("/")
        self.user = user
        self.password = password
        self.folder = folder.strip("/")
        self.ca_file = ca_file or None
        self.skip_hostname = skip_hostname

    def _dav(self, *parts: str) -> str:
        path = "/".join(quote(p, safe="") for part in parts for p in part.split("/") if p)
        return f"{self.url}/remote.php/dav/files/{quote(self.user, safe='')}/{path}"

    async def _session(self) -> aiohttp.ClientSession:
        connector_ssl: ssl.SSLContext | bool = False
        if self.url.startswith("https://"):
            try:
                connector_ssl = await self.hass.async_add_executor_job(
                    _ssl_context, self.ca_file, self.skip_hostname
                )
            except (OSError, ssl.SSLError) as err:
                raise NextcloudError("ca_file", str(err)) from err
        return aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=connector_ssl),
            auth=aiohttp.BasicAuth(self.user, self.password),
            timeout=TIMEOUT,
        )

    async def _request(self, session: aiohttp.ClientSession, method: str, url: str, **kw) -> int:
        try:
            async with session.request(method, url, **kw) as resp:
                await resp.read()
                return resp.status
        except aiohttp.ClientConnectorCertificateError as err:
            code = getattr(err.certificate_error, "verify_code", None)
            # 62 = hostname mismatch, 64 = IP address mismatch
            reason = "ssl_hostname" if code in (62, 64) else "ssl_error"
            raise NextcloudError(reason, str(err.certificate_error)) from err
        except aiohttp.ClientSSLError as err:
            raise NextcloudError("ssl_error", str(err)) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise NextcloudError("cannot_connect", str(err)) from err

    @staticmethod
    def _check(status: int, what: str) -> None:
        if status in (401, 403):
            raise NextcloudError("invalid_auth", f"{what}: HTTP {status}")
        if status >= 400:
            raise NextcloudError("cannot_connect", f"{what}: HTTP {status}")

    async def async_test(self) -> None:
        """Check address, certificate and login; create the folder."""
        async with await self._session() as s:
            status = await self._request(s, "PROPFIND", self._dav(), headers={"Depth": "0"})
            self._check(status, "login")
            await self._ensure_folder(s)

    async def _ensure_folder(self, s: aiohttp.ClientSession) -> None:
        built = ""
        for part in self.folder.split("/"):
            if not part:
                continue
            built = f"{built}/{part}" if built else part
            status = await self._request(s, "MKCOL", self._dav(built))
            if status not in (201, 405):  # 405: already exists
                self._check(status, f"create folder {built}")

    async def async_upload(self, files: dict[str, tuple[bytes, str]]) -> None:
        """Upload {filename: (content, content_type)} into the folder."""
        async with await self._session() as s:
            await self._ensure_folder(s)
            for name, (content, ctype) in files.items():
                status = await self._request(
                    s, "PUT", self._dav(self.folder, name), data=content, headers={"Content-Type": ctype}
                )
                self._check(status, f"upload {name}")
