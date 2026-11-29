"""Tapo Care: the paid cloud clip storage.

Not part of ontapo. The endpoint shape follows two independent open-source
clients (dimme/tapo-cli and tp-link-tapo-connect): a regional
``<region>-app-tapo-care.i.tplinknbu.com`` host, ``GET /v2/videos/list`` (newer)
or ``/v1/videos`` (older), authorised with ``Authorization: ut|<token>``. Each
event carries a short-lived video URL; most clips are AES-128-CBC encrypted with
the 16-byte IV prepended and the key in ``decryptionInfo.key``.

This is experimental: it is untested against the reader's own account and TP-Link
may change it at any time.
"""
from __future__ import annotations

import base64
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from ontapo import _crypto
from ontapo._http import new_client
from ontapo.errors import CloudError, OnTapoError, Unauthorized

from .cloud import TapoCloud

log = logging.getLogger(__name__)

_LIST_PATHS = ("/v2/videos/list", "/v1/videos")
_TOKEN_EXPIRED = (-20651, -20655, -20675)


class TapoCareUnavailable(OnTapoError):
    """No Tapo Care for this account/camera (no subscription, or not reachable)."""


@dataclass(slots=True)
class MediaRef:
    uri: str
    encryption: str = "NONE"
    key_b64: str = ""
    duration: float = 0.0

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> MediaRef:
        info = d.get("decryptionInfo") or {}
        return cls(
            uri=str(d.get("uri") or d.get("url") or ""),
            encryption=str(d.get("encryptionMethod") or ("AES-128-CBC" if info.get("key") else "NONE")),
            key_b64=str(info.get("key") or ""),
            duration=float(d.get("duration") or 0),
        )


@dataclass(slots=True)
class CareEvent:
    uuid: str
    when: datetime
    video: MediaRef | None
    image: MediaRef | None
    tags: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return self.video.duration if self.video else 0.0

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> CareEvent:
        when: datetime | None = None
        local = d.get("eventLocalTime")
        if isinstance(local, str):
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
                try:
                    when = datetime.strptime(local, fmt)
                    break
                except ValueError:
                    pass
        if when is None:
            ms = d.get("createdTime") or d.get("eventTime") or 0
            try:
                when = datetime.fromtimestamp(float(ms) / (1000 if float(ms) > 1e11 else 1))
            except (TypeError, ValueError, OSError):
                when = datetime.now()
        videos = [v for v in (d.get("video") or []) if isinstance(v, dict)]
        images = [v for v in (d.get("image") or []) if isinstance(v, dict)]
        tags: list[str] = []
        for key in ("eventType", "eventTypes", "tags", "detectTypes"):
            val = d.get(key)
            if isinstance(val, str):
                tags.append(val)
            elif isinstance(val, list):
                tags.extend(str(x) for x in val)
        return cls(
            uuid=str(d.get("uuid") or d.get("id") or local or id(d)),
            when=when,
            video=MediaRef.from_api(videos[0]) if videos else None,
            image=MediaRef.from_api(images[0]) if images else None,
            tags=tags,
            raw=d,
        )


_CARE_WORDS: dict[str, int] = {
    "person": 6, "persondetected": 6, "personenhanced": 6, "human": 6, "people": 6, "body": 6,
    "pet": 9, "petdetected": 9, "dog": 9, "cat": 9, "animal": 33,
    "vehicle": 8, "vehicledetected": 8, "car": 8,
    "motion": 2, "motiondetected": 2, "move": 2,
    "linecrossing": 4, "linecrossingdetection": 4, "tapocameralinecrossingdetection": 4,
    "areaintrusion": 5, "areaintrusiondetection": 5, "intrusion": 5, "tapocameraareaintrusiondetection": 5,
    "tampering": 3, "cameratampering": 3, "tapocameracameratampering": 3,
    "babycry": 7, "package": 15, "deliverpackagedetected": 15, "pickuppackagedetected": 16,
    "ring": 10, "ringevent": 10, "missringevent": 17, "antitheft": 19,
}
_CARE_KEY_HINTS = ("event", "detect", "tag", "alarm", "label", "categor", "msgtype", "type")


def care_event_codes(raw: dict[str, Any]) -> set[int]:
    """Best effort: event codes (see cloud.EVENT_LABELS) named anywhere in a Tapo Care item."""
    found: set[int] = set()

    def visit(key: str, val: Any, depth: int = 0) -> None:
        if depth > 3:
            return
        k = key.lower()
        if isinstance(val, dict):
            for k2, v2 in val.items():
                visit(str(k2), v2, depth + 1)
            return
        if isinstance(val, list):
            for v2 in val:
                visit(key, v2, depth + 1)
            return
        if not any(h in k for h in _CARE_KEY_HINTS) or "uri" in k or "url" in k:
            return
        if isinstance(val, str):
            norm = "".join(ch for ch in val.lower() if ch.isalnum())
            if norm in _CARE_WORDS:
                found.add(_CARE_WORDS[norm])
            elif norm.isdigit() and ("alarm" in k or "event" in k):
                found.add(int(norm))
        elif isinstance(val, int) and not isinstance(val, bool) and ("alarm" in k or "event" in k):
            if 2 <= val <= 36:
                found.add(val)

    for key, val in raw.items():
        if key in ("video", "image"):
            continue
        visit(str(key), val)
    return found


@dataclass(slots=True)
class CarePage:
    total: int
    events: list[CareEvent]


def decrypt(data: bytes, key_b64: str) -> bytes:
    """AES-128-CBC with the IV in the first 16 bytes and PKCS#7 padding."""
    key = base64.b64decode(key_b64)
    if len(data) < 32:
        raise ValueError("versleuteld bestand is te kort")
    iv, body = data[:16], data[16:]
    body = body[: len(body) - len(body) % 16]
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = dec.update(body) + dec.finalize()
    try:
        unpad = padding.PKCS7(128).unpadder()
        return unpad.update(plain) + unpad.finalize()
    except ValueError:
        return plain  # some clips are not padded; keep the raw stream


class TapoCare:
    def __init__(self, cloud: TapoCloud) -> None:
        self.cloud = cloud
        self._path: str | None = None
        self._logged_sample = False

    def _headers(self) -> dict[str, str]:
        s = self.cloud.session
        return {
            "Authorization": "ut|" + s.token,
            "X-App-Name": _crypto.APP_TYPE,
            "X-App-Version": _crypto.APP_VERSION,
            "X-Term-Id": s.terminal_uuid,
            "X-Ospf": "Android 15",
            "X-Locale": "nl_NL",
            "User-Agent": f"TP-Link_Tapo_Android/{_crypto.APP_VERSION}(tapodesk;Android 15)",
        }

    async def list_events(
        self,
        device_id: str,
        start: datetime,
        end: datetime,
        *,
        page: int = 0,
        page_size: int = 100,
    ) -> CarePage:
        params = {
            "deviceId": device_id,
            "page": str(page),
            "pageSize": str(page_size),
            "order": "desc",
            "startTime": start.strftime("%Y-%m-%d %H:%M:%S"),
            "endTime": end.strftime("%Y-%m-%d %H:%M:%S"),
        }

        async def attempt() -> CarePage:
            client = self.cloud.session._client
            paths = [self._path] if self._path else list(_LIST_PATHS)
            last: Exception | None = None
            for path in paths:
                url = self.cloud.care_base + path
                try:
                    resp = await client.get(url, params=params, headers=self._headers())
                except httpx.HTTPError as exc:
                    last = exc
                    continue
                if resp.status_code == 401:
                    raise Unauthorized("tapo care unauthorized")
                if resp.status_code == 404:
                    last = CloudError(404, "endpoint niet gevonden")
                    continue
                try:
                    body = resp.json()
                except ValueError:
                    last = CloudError(resp.status_code, resp.text[:200])
                    continue
                code = body.get("errorCode", body.get("error_code", 0)) if isinstance(body, dict) else 0
                try:
                    code = int(code)
                except (TypeError, ValueError):
                    code = 0
                if code in _TOKEN_EXPIRED:
                    raise Unauthorized("tapo care token expired")
                if resp.status_code >= 400 or code != 0:
                    msg = (body.get("message") or body.get("msg") or "") if isinstance(body, dict) else ""
                    last = TapoCareUnavailable(
                        f"Tapo Care antwoordde met {resp.status_code}/{code} {msg}".strip()
                    )
                    continue
                self._path = path
                data = body.get("result", body) if isinstance(body, dict) else {}
                items = data.get("index") or data.get("list") or data.get("videos") or []
                events = [CareEvent.from_api(i) for i in items if isinstance(i, dict)]
                if items and not self._logged_sample and isinstance(items[0], dict):
                    self._logged_sample = True
                    sample = {
                        k: (v if not isinstance(v, (list, dict)) else f"<{type(v).__name__}>")
                        for k, v in items[0].items()
                        if "uri" not in k.lower() and "url" not in k.lower() and "key" not in k.lower()
                    }
                    log.info("tapo care item sample: %s", sample)
                total = int(data.get("total") or len(events))
                return CarePage(total=total, events=events)
            if isinstance(last, TapoCareUnavailable):
                raise last
            raise TapoCareUnavailable(
                "Tapo Care is niet bereikbaar voor dit account"
                + (f" ({last})" if last else "")
            )

        return await self.cloud._authed(attempt)

    async def fetch(
        self,
        ref: MediaRef,
        target: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> Path:
        """Download (and decrypt) one media file to ``target``."""
        if target.exists() and target.stat().st_size > 0:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        chunks: list[bytes] = []
        async with new_client() as client:
            async with client.stream("GET", ref.uri, timeout=120) as resp:
                if resp.status_code >= 400:
                    raise TapoCareUnavailable(
                        f"download mislukt (HTTP {resp.status_code}); de link is mogelijk verlopen"
                    )
                total = int(resp.headers.get("content-length") or 0)
                done = 0
                async for chunk in resp.aiter_bytes():
                    chunks.append(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
        data = b"".join(chunks)
        if ref.encryption.upper().startswith("AES") and ref.key_b64:
            data = decrypt(data, ref.key_b64)
        tmp = target.with_suffix(target.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(target)
        return target
