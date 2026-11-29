"""Cloud layer: Tapo account login, device discovery, relay media streams.

Built on top of the (MIT-licensed, unofficial) ``ontapo`` library, which was
reverse-engineered from the Tapo Android app. This module adds what a desktop
viewer needs on top of it:

* region awareness (ontapo defaults to the Asia-Pacific servers; Dutch accounts
  live on ``euw1``),
* a device list that includes non-camera devices (plugs, bulbs, hubs),
* *continuous* live / playback streams as async iterators of MPEG-TS chunks
  (ontapo only records N seconds to a file),
* transparent token refresh.

Everything here is async and runs on the background asyncio loop
(see :mod:`tapodesk.asyncrunner`).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypeVar

import httpx
from ontapo import Clip, Device, OnTapo, SDCard, StreamType
from ontapo import _crypto
from ontapo import stream as _stream
from ontapo._http import new_client
from ontapo.errors import (
    AuthError,
    CloudError,
    MFARequired,
    OnTapoError,
    RelayError,
    Unauthorized,
)
from ontapo.relay import RelayParams

from .tsaudio import TapoTsFixer

log = logging.getLogger(__name__)

T = TypeVar("T")

#: Regions the Tapo cloud is known to run in, with a Dutch label.
REGIONS: dict[str, str] = {
    "euw1": "Europa",
    "use1": "Noord-Amerika",
    "aps1": "Azië / Pacific",
}
DEFAULT_REGION = "euw1"

_REGION_RE = re.compile(r"^(?:https?://)?(?:n-)?([a-z]{2,4}\d)-", re.IGNORECASE)

TERMINAL_NAME = "TapoDesk (Windows)"

# Friendly Dutch names for the device types the app shows.
DEVICE_TYPE_LABELS = {
    "SMART.IPCAMERA": "Camera",
    "SMART.TAPOPLUG": "Slimme stekker",
    "SMART.TAPOBULB": "Lamp",
    "SMART.TAPOHUB": "Hub",
    "SMART.TAPOSWITCH": "Schakelaar",
    "SMART.TAPOSENSOR": "Sensor",
    "SMART.TAPODOORBELL": "Deurbel",
    "SMART.KASAPLUG": "Stekker (Kasa)",
    "SMART.TAPOROBOVAC": "Robotstofzuiger",
}


def detect_region(*urls: str | None) -> str | None:
    """Pull a region code like ``euw1`` out of any Tapo cloud URL."""
    for url in urls:
        if not url:
            continue
        m = _REGION_RE.match(url.strip())
        if m:
            return m.group(1).lower()
    return None


def _decode_b64_name(raw: str, fallback: str) -> str:
    if not raw:
        return fallback
    try:
        dec = base64.b64decode(raw, validate=True)
        text = dec.decode("utf-8")
        if text and text.isprintable():
            return text
    except Exception:
        pass
    return raw or fallback


@dataclass(slots=True)
class Thing:
    """One device on the account (camera or otherwise)."""

    device_id: str
    name: str
    model: str
    device_type: str
    online: bool | None = None
    firmware: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_camera(self) -> bool:
        return self.device_type in ("SMART.IPCAMERA", "SMART.TAPODOORBELL")

    @property
    def type_label(self) -> str:
        return DEVICE_TYPE_LABELS.get(self.device_type, self.device_type.split(".")[-1].title())

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Thing:
        online: bool | None = None
        for key in ("isOnline", "online"):
            if isinstance(d.get(key), bool):
                online = d[key]
        status = d.get("status")
        if online is None and isinstance(status, (int, str)) and str(status) in ("0", "1"):
            online = str(status) == "1"
        state = d.get("connectionStatus") or d.get("onlineStatus")
        if online is None and isinstance(state, str):
            online = state.lower() in ("online", "connected")
        device_id = str(d.get("thingName") or d.get("deviceId") or "")
        fallback = str(d.get("deviceName") or d.get("model") or device_id)
        return cls(
            device_id=device_id,
            name=_decode_b64_name(str(d.get("nickname") or d.get("alias") or ""), fallback),
            model=str(d.get("model") or d.get("deviceModel") or ""),
            device_type=str(d.get("deviceType") or ""),
            online=online,
            firmware=str(d.get("fwVer") or d.get("firmwareVersion") or ""),
            raw=d,
        )


@dataclass(slots=True)
class CameraInfo:
    """What the UI needs to know about one camera, fetched once."""

    features: frozenset[str]
    has_ptz: bool
    sd_card: SDCard
    firmware: str = ""
    model: str = ""
    presets: list[tuple[str, str]] = field(default_factory=list)
    timezone_offset_minutes: int = 0
    privacy: bool | None = None  # lens mask on/off, None = unknown


# Tapo's playback event codes (the app's PlayBackEventType; ``alarm_type`` is an
# event's main code and ``events_1`` has one bit per code: bit n = code n+1).
# Source: the code table documented by tapo-monitoring (docs/events1-bitmask.md),
# taken from the Tapo Android app and checked against real cameras.
EVENT_LABELS: dict[int, str] = {
    1: "Doorlopend", 2: "Beweging", 3: "Sabotage", 4: "Lijnoverschrijding",
    5: "Gebiedsdetectie", 6: "Persoon", 7: "Huilende baby", 8: "Voertuig", 9: "Huisdier",
    10: "Aanbellen", 14: "Rookmelder", 15: "Pakket", 16: "Pakket", 17: "Gemiste bel",
    18: "Beantwoorde bel", 19: "Diefstalalarm", 20: "Gezicht", 21: "Onbekend gezicht",
    22: "Onbekende persoon", 31: "Panorama", 32: "Rondhangen", 33: "Dier", 36: "CO-alarm",
}
# The app's AlarmTypePriority (most important first) for clips with several events.
EVENT_PRIORITY: list[int] = [19, 10, 18, 17, 14, 36, 15, 16, 5, 4, 6, 8, 9, 33, 3, 7, 32, 2, 31, 20, 21, 22]


def event_label(code: int) -> str:
    return EVENT_LABELS.get(code, f"Gebeurtenis ({code})")


@dataclass(slots=True)
class Detection:
    start: int
    end: int
    alarm_type: int
    codes: frozenset[int]

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Detection | None:
        def num(v: Any) -> int | None:
            try:
                return int(v)
            except (TypeError, ValueError):
                return None

        start = num(d.get("start_time", d.get("startTime")))
        end = num(d.get("end_time", d.get("endTime"))) or start
        if start is None:
            chn = d.get("chn_events")
            if isinstance(chn, dict):
                starts = [num(v.get("event_start_time")) for v in chn.values() if isinstance(v, dict)]
                starts = [s for s in starts if s is not None]
                start = min(starts) if starts else None
        if start is None:
            return None
        mask = num(d.get("events_1")) or 0
        chn = d.get("chn_events")
        if isinstance(chn, dict):
            for v in chn.values():
                if isinstance(v, dict):
                    mask |= num(v.get("events_1")) or 0
        codes = {bit + 1 for bit in range(64) if mask >> bit & 1}
        alarm = num(d.get("alarm_type"))
        if alarm is None:
            alarm = num(d.get("event_type")) or 2  # the app reads a missing alarm_type as motion
        codes.add(alarm)
        return cls(start, max(end or start, start), alarm, frozenset(codes))


@dataclass(slots=True)
class Recording:
    clip: Clip
    label: str
    code: int  # main event code (1 = continuous)
    codes: frozenset[int] = frozenset()


def _rank(code: int) -> int:
    return EVENT_PRIORITY.index(code) if code in EVENT_PRIORITY else len(EVENT_PRIORITY)


def label_recordings(clips: list[Clip], detections: list[Detection]) -> list[Recording]:
    """Give each event clip the label of the most important detection inside it."""
    out: list[Recording] = []
    for c in clips:
        if c.video_type != 2:
            out.append(Recording(c, "Doorlopend", 1))
            continue
        s, e = int(c.start.timestamp()), int(c.end.timestamp())
        hits = [d for d in detections if d.start <= e + 2 and d.end >= s - 2]
        if not hits:
            out.append(Recording(c, "Beweging", 2))
            continue
        main = min((d.alarm_type for d in hits), key=_rank)
        codes = frozenset().union(*(d.codes for d in hits))
        out.append(Recording(c, event_label(main), main, codes))
    return out


MFA_APP = 1  # code pushed to the Tapo app on a phone that is logged in
MFA_EMAIL = 2  # code e-mailed to the account address


class MfaPending(Exception):
    """Login needs a verification code (sent via the Tapo app or e-mail)."""

    def __init__(self, cloud: TapoCloud, supported_types: list[int], method: int):
        super().__init__("verificatiecode nodig")
        self.cloud = cloud
        self.supported_types = supported_types
        self.method = method


class TapoSession(OnTapo):
    """ontapo session that remembers the raw login answer and names itself."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.login_result: dict[str, Any] = {}

    async def _post_signed(self, path: str, body_obj: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(body_obj).encode()
        resp = await self._client.post(
            self.account_base + path, content=body, headers=self._signed_headers(path, body)
        )
        try:
            data = resp.json()
        except ValueError:
            data = {}
        code = data.get("error_code", data.get("errorCode", 0)) if isinstance(data, dict) else 0
        try:
            code = int(code)
        except (TypeError, ValueError):
            code = -1
        log.info("%s -> http %s, error_code %s", path.rsplit("/", 1)[-1], resp.status_code, code)
        if resp.status_code != 200 or code != 0:
            msg = (data.get("msg") or data.get("message") or "") if isinstance(data, dict) else ""
            raise AuthError(f"{path.rsplit('/', 1)[-1]} mislukt (http {resp.status_code}, code {code}) {msg}".strip())
        return data if isinstance(data, dict) else {}

    async def request_mfa_code(self, method: int, password: str = "") -> None:
        """Ask TP-Link to send a code: ``MFA_APP`` (Tapo app) or ``MFA_EMAIL``."""
        if method == MFA_EMAIL:
            await self._post_signed(
                "/api/v2/account/getEmailVC4TerminalMFA",
                {
                    "appType": _crypto.APP_TYPE,
                    "cloudUserName": self.email,
                    "cloudPassword": password,
                    "locale": "nl_NL",
                    "terminalUUID": self.terminal_uuid,
                },
            )
        else:
            await self._post_signed(
                "/api/v2/account/getPushVC4TerminalMFA",
                {
                    "appType": _crypto.APP_TYPE,
                    "cloudUserName": self.email,
                    "MFAProcessId": self._mfa_process_id,
                    "MFAType": MFA_APP,
                    "terminalUUID": self.terminal_uuid,
                },
            )

    async def check_mfa_code(self, code: str, method: int) -> None:
        data = await self._post_signed(
            "/api/v2/account/checkMFACodeAndLogin",
            {
                "appType": _crypto.APP_TYPE,
                "cloudUserName": self.email,
                "code": code,
                "MFAProcessId": self._mfa_process_id,
                "MFAType": method,
                "terminalUUID": self.terminal_uuid,
                "terminalName": TERMINAL_NAME,
                "terminalBindEnabled": True,
                "refreshTokenNeeded": True,
            },
        )
        result = data.get("result") or {}
        if not result.get("token"):
            raise AuthError("checkMFACodeAndLogin gaf geen token terug")
        self.token = result["token"]
        self.refresh_token = result.get("refreshToken", "")
        self.login_result.update({k: v for k, v in result.items() if k.endswith("Url") or k.endswith("UrlV2")})

    async def _post_login(self, body_obj: dict[str, Any]) -> dict[str, Any]:
        if "terminalName" in body_obj:
            body_obj = {**body_obj, "terminalName": TERMINAL_NAME, "terminalMeta": "tapodesk"}
        data = await super()._post_login(body_obj)
        result = data.get("result") if isinstance(data, dict) else None
        if isinstance(result, dict):
            self.login_result.update(result)
        return data


class TapoCloud:
    """High-level, region-aware access to one Tapo account."""

    def __init__(self, session: TapoSession, region: str | None = None) -> None:
        self.session = session
        self._refresh_lock = asyncio.Lock()
        self._user_ids: dict[str, int] = {}
        self._devices: dict[str, Device] = {}
        self._cipc_ok: str | None = None  # relay host that answered last time
        self._logged_detection = False
        #: Human-readable progress per device for the UI ("Relay aanvragen…").
        self.stage: dict[str, str] = {}
        self.region = region or self._guess_region() or DEFAULT_REGION
        self._region_confirmed = region is not None
        self._apply_region(self.region)

    # -- region ------------------------------------------------------------

    def _guess_region(self) -> str | None:
        lr = self.session.login_result
        return detect_region(
            lr.get("appServerUrlV2"),
            lr.get("appServerUrl"),
            lr.get("accountApiUrl"),
            self.session.account_base,
        )

    def _apply_region(self, region: str) -> None:
        self.region = region
        self.session.app_server = f"{region}-app-server.iot.i.tplinkcloud.com"

    @property
    def cipc_host(self) -> str:
        return f"{self.region}-cipc-api.i.tplinkcloud.com"

    @property
    def care_base(self) -> str:
        return f"https://{self.region}-app-tapo-care.i.tplinknbu.com"

    # -- construction / persistence --------------------------------------

    @classmethod
    async def login(cls, email: str, password: str, region: str | None = None) -> TapoCloud:
        """Log in. Raises :class:`MfaPending` when a verification code was sent."""
        try:
            session = await TapoSession.login(email.strip(), password)
        except MFARequired as e:
            sess = e.session
            assert isinstance(sess, TapoSession)
            log.info("login needs MFA, supported types %s", e.supported_types)
            cloud = cls(sess, region)
            cloud._password = password  # only kept in memory until the code is verified
            # Like the Tapo app: a push to the app first if that's offered, else e-mail.
            method = MFA_APP if MFA_APP in e.supported_types else MFA_EMAIL
            try:
                await cloud.send_mfa(method)
            except AuthError:
                other = MFA_EMAIL if method == MFA_APP else MFA_APP
                if other not in e.supported_types and e.supported_types:
                    raise
                await cloud.send_mfa(other)
            raise MfaPending(cloud, e.supported_types, cloud._mfa_type) from None
        assert isinstance(session, TapoSession)
        return cls(session, region)

    _mfa_type: int = MFA_EMAIL
    _password: str = ""

    async def send_mfa(self, method: int) -> None:
        await self.session.request_mfa_code(method, self._password)
        self._mfa_type = method

    async def complete_mfa(self, code: str) -> None:
        await self.session.check_mfa_code(code.strip(), self._mfa_type)
        self._password = ""
        if not self._region_confirmed:
            guessed = self._guess_region()
            if guessed:
                self._apply_region(guessed)

    def to_dict(self) -> dict[str, str]:
        d = self.session.to_dict()
        d["region"] = self.region
        d["regionConfirmed"] = "1" if self._region_confirmed else ""
        legacy = self.session.login_result.get("appServerUrl")
        if legacy:
            d["legacyAppServer"] = str(legacy)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, str]) -> TapoCloud:
        sess = TapoSession(
            token=d.get("token", ""),
            refresh_token=d.get("refreshToken", ""),
            terminal_uuid=d.get("terminalUUID") or None,
            app_server=d.get("appServer", ""),
            account_base=d.get("accountBase", ""),
            email=d.get("email", ""),
        )
        cloud = cls(sess, d.get("region") or None)
        cloud._region_confirmed = bool(d.get("regionConfirmed"))
        if d.get("legacyAppServer"):
            sess.login_result["appServerUrl"] = d["legacyAppServer"]
        return cloud

    @property
    def email(self) -> str:
        return self.session.email

    async def aclose(self) -> None:
        await self.session.aclose()

    # -- auth helpers ------------------------------------------------------

    async def refresh(self) -> None:
        async with self._refresh_lock:
            await self.session.refresh()

    async def _authed(self, fn: Callable[[], Awaitable[T]]) -> T:
        try:
            return await fn()
        except Unauthorized:
            if not self.session.refresh_token:
                raise
            await self.refresh()
            return await fn()

    def _get_headers(self) -> dict[str, str]:
        h = self.session._cloud_headers()
        h.pop("Content-Type", None)
        return h

    # -- devices -----------------------------------------------------------

    async def _things_on(self, host: str) -> list[Thing]:
        url = f"https://{host}/v2/things"
        resp = await self.session._client.get(url, headers=self._get_headers())
        if resp.status_code == 401:
            raise Unauthorized("cloud token unauthorized")
        if resp.status_code >= 400:
            raise CloudError(resp.status_code, resp.text[:200])
        body = resp.json() if resp.content else {}
        if isinstance(body, dict) and body.get("code") == 401:
            raise Unauthorized("cloud token unauthorized")
        items = body.get("data") if isinstance(body, dict) else None
        return [Thing.from_api(d) for d in (items or []) if isinstance(d, dict)]

    async def things(self) -> list[Thing]:
        """All devices on the account, cameras first."""

        async def attempt() -> list[Thing]:
            if self._region_confirmed:
                return await self._things_on(self.session.app_server)
            # Region not pinned yet: try the likely one first, then the others,
            # and stick with the first that actually knows our devices.
            order = [self.region] + [r for r in REGIONS if r != self.region]
            last_exc: Exception | None = None
            first_ok: tuple[str, list[Thing]] | None = None
            for region in order:
                try:
                    found = await self._things_on(f"{region}-app-server.iot.i.tplinkcloud.com")
                except Unauthorized:
                    raise
                except (CloudError, httpx.HTTPError, ValueError) as exc:
                    last_exc = exc
                    continue
                if found:
                    self._apply_region(region)
                    self._region_confirmed = True
                    return found
                if first_ok is None:
                    first_ok = (region, found)
            if first_ok is not None:
                self._apply_region(first_ok[0])
                return first_ok[1]
            raise last_exc or CloudError(0, "geen server bereikbaar")

        found = await self._authed(attempt)
        found.sort(key=lambda t: (not t.is_camera, t.name.lower()))
        return found

    def device(self, device_id: str, name: str = "") -> Device:
        dev = self._devices.get(device_id)
        if dev is None:
            dev = self.session.device(device_id, name=name)
            self._devices[device_id] = dev
        return dev

    async def call(self, device_id: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._authed(lambda: self.session.request(device_id, method, params))

    async def camera_info(self, device_id: str) -> CameraInfo:
        dev = self.device(device_id)

        async def fetch() -> CameraInfo:
            features = await dev.capabilities()
            info = await dev.device_info()
            basic = info.get("device_info", {}).get("basic_info", {})
            sd = SDCard("offline")
            if "sdCard" in features:
                try:
                    sd = await dev.sd_card_status()
                except OnTapoError as exc:
                    log.info("sd status failed: %s", exc)
            presets: list[tuple[str, str]] = []
            has_ptz = "ptz" in features
            if has_ptz:
                try:
                    presets = [(p.id, p.name) for p in await dev.presets()]
                except OnTapoError:
                    pass
            privacy: bool | None = None
            if "lensMask" in features:
                try:
                    privacy = await dev.get_privacy_mode()
                except OnTapoError:
                    pass
            tz_min = 0
            try:
                tz = await dev.timezone()
                off = tz.utcoffset(None)
                tz_min = int(off.total_seconds() // 60) if off else 0
            except OnTapoError:
                pass
            return CameraInfo(
                features=features,
                has_ptz=has_ptz,
                sd_card=sd,
                firmware=str(basic.get("sw_version", "")),
                model=str(basic.get("device_model", "")),
                presets=presets,
                timezone_offset_minutes=tz_min,
                privacy=privacy,
            )

        return await self._authed(fetch)

    async def move(self, device_id: str, x: int, y: int) -> None:
        await self._authed(lambda: self.device(device_id).move_motor(x, y))

    async def goto_preset(self, device_id: str, preset_id: str) -> None:
        await self._authed(lambda: self.device(device_id).move_to_preset(preset_id))

    # -- SD card recordings -----------------------------------------------

    async def recording_dates(self, device_id: str, start: str, end: str) -> list[str]:
        return await self._authed(lambda: self.device(device_id).recording_dates(start, end))

    async def clips_of_day(self, device_id: str, day: str) -> list[Clip]:
        clips = await self._authed(lambda: self.device(device_id).search_day(day))
        return sorted(clips, key=lambda c: c.start)

    async def detections(self, device_id: str, start: int, end: int) -> list[Detection]:
        """AI/motion detections between two unix times (``searchDetectionList``)."""
        found: list[Detection] = []
        index = 0
        while True:
            result = await self.call(
                device_id,
                "searchDetectionList",
                {
                    "playback": {
                        "search_detection_list": {
                            "channel": 0,
                            "start_index": index,
                            "end_index": index + 999,
                            "start_time": start,
                            "end_time": end,
                        }
                    }
                },
            )
            items = (result.get("playback") or {}).get("search_detection_list") or []
            if not self._logged_detection and items:
                self._logged_detection = True
                sample = {k: v for k, v in items[0].items() if k not in ("face_id",)}
                log.info("detection sample: %s", sample)
            for it in items:
                d = Detection.from_api(it)
                if d is not None:
                    found.append(d)
            if len(items) < 1000 or index > 20000:
                return found
            index += 1000

    async def recordings_of_day(self, device_id: str, day: str) -> list[Recording]:
        """SD clips of a day, each labelled like the Tapo app (Persoon, Huisdier, …)."""
        clips = await self.clips_of_day(device_id, day)
        if not clips:
            return []
        start = int(min(c.start for c in clips).timestamp()) - 60
        end = int(max(c.end for c in clips).timestamp()) + 60
        try:
            dets = await self.detections(device_id, start, end)
        except (OnTapoError, httpx.HTTPError) as exc:
            log.info("searchDetectionList failed: %s", exc)
            dets = []
        return label_recordings(clips, dets)

    async def _user_id(self, device_id: str) -> int:
        if device_id not in self._user_ids:
            self._user_ids[device_id] = await self._authed(
                lambda: self.device(device_id)._user_id()
            )
        return self._user_ids[device_id]

    # -- relay media ------------------------------------------------------

    async def request_relay(self, device_id: str, stream_type: int, track_id: str) -> RelayParams:
        body = json.dumps(
            {
                "cloudType": 2,
                "customParams": '{"audio_config":{"encode_type":"G711ulaw","sample_rate":"16"}}',
                "dataTimeoutCount": 0,
                "deviceId": device_id,
                "deviceType": "SMART.IPCAMERA",
                "playerId": self.session.terminal_uuid,
                "preConnection": 0,
                "resolution": "HD",
                "rootCaVer": "1",
                "streamType": int(stream_type),
                "trackId": track_id,
            }
        ).encode()

        async def once(host: str) -> RelayParams:
            headers = {
                "Authorization": self.session.token,
                "X-Client-Id": self.session.terminal_uuid,
                "X-Source": "tapo-app",
                "X-Brand": "TPLINK",
                "X-Ca-Type": "cloud-self",
                "X-Request-Signature": "TapoDesk",
                "Content-Type": "application/json; charset=UTF-8",
                "User-Agent": f"Tapo_APP/tapodesk/{_crypto.APP_VERSION}_Android/Android 15",
            }
            async with new_client() as client:
                resp = await client.post(f"https://{host}/v2/relay/request", content=body, headers=headers)
            if resp.status_code == 401:
                raise Unauthorized("relay request unauthorized")
            data = resp.json() if resp.content else {}
            if resp.status_code != 200 or data.get("errorCode", 0) != 0:
                raise RelayError(
                    f"relay-aanvraag mislukt (http {resp.status_code}, code {data.get('errorCode')})"
                )
            r = data.get("result") or {}
            if not r.get("relayUrl"):
                raise RelayError("relay-aanvraag gaf geen relayUrl terug")
            return RelayParams(
                relay_ip=r.get("relayIp", ""),
                relay_token=r.get("relayToken", ""),
                relay_url=r.get("relayUrl", ""),
                relay_business_url=r.get("relayBusinessUrl", ""),
                elb_cookie=r.get("elbCookie", ""),
                cdn_url=r.get("cdnUrl", ""),
            )

        async def attempt() -> RelayParams:
            hosts = [self.cipc_host] + [
                f"{r}-cipc-api.i.tplinkcloud.com" for r in REGIONS if r != self.region
            ]
            if self._cipc_ok in hosts:
                hosts.remove(self._cipc_ok)
                hosts.insert(0, self._cipc_ok)
            last: Exception | None = None
            for host in hosts:
                t0 = time.monotonic()
                try:
                    params = await once(host)
                except Unauthorized:
                    raise
                except (RelayError, httpx.HTTPError, ValueError) as exc:
                    log.info("relay request via %s failed after %.1fs: %s", host, time.monotonic() - t0, exc)
                    last = exc
                    continue
                log.info("relay request via %s ok in %.1fs", host, time.monotonic() - t0)
                self._cipc_ok = host
                return params
            raise last or RelayError("relay niet bereikbaar")

        return await self._authed(attempt)

    async def live_chunks(self, device_id: str, resolution: str = "HD") -> AsyncIterator[bytes]:
        """Endless live view as MPEG-TS chunks (until the relay closes)."""
        track_id = f"preview-{device_id}-{uuid.uuid4().hex[:8]}"
        t0 = time.monotonic()
        self.stage[device_id] = "Videoverbinding aanvragen bij TP-Link…"
        relay = await self.request_relay(device_id, StreamType.PREVIEW, track_id)
        self.stage[device_id] = "Verbinden met de relay-server…"
        reader, writer, host, req_path = await _stream._open_relay(
            relay, self.session.terminal_uuid, track_id
        )
        self.stage[device_id] = "Wachten op beeld van de camera…"
        try:
            writer.write(
                _stream._relay_head(relay, self.session.terminal_uuid, track_id, req_path, host).encode()
            )
            preview_req = (
                '{"type":"request","seq":1,"params":{"preview":'
                f'{{"audio":["default"],"channels":[0],"resolutions":["{resolution}"]}},'
                '"method":"get"}}'
            )
            writer.write(_stream._control_frame(preview_req))
            await writer.drain()
            status = await _stream._read_status(reader)
            hdr = await _stream._read_headers(reader)
            if status != 200:
                raise RelayError(f"live view HTTP {status} ({hdr.get('x-request-type')})")
            got_any = False
            fixer = TapoTsFixer()
            seen_other: set[str] = set()
            while True:
                try:
                    ct, payload = await asyncio.wait_for(
                        _stream._read_part(reader), timeout=_stream._IDLE_GAP
                    )
                except (TimeoutError, asyncio.IncompleteReadError) as exc:
                    if got_any:
                        return
                    raise RelayError("de camera stuurde geen beeld (offline of in privacymodus?)") from exc
                if "video/mp2t" in ct:
                    if not got_any:
                        log.info("live %s (%s): first video after %.1fs", device_id[-6:], resolution,
                                 time.monotonic() - t0)
                        self.stage[device_id] = "Beeld ontvangen, afspelen…"
                    got_any = True
                    out = fixer.feed(payload)
                    if out:
                        yield out
                elif "application/json" in ct:
                    code = _stream._control_error(payload)
                    if code:
                        raise _stream._stream_refused(code)
                elif ct not in seen_other:
                    seen_other.add(ct)
                    log.info("live: unhandled part type %r (%d bytes)", ct, len(payload))
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def playback_chunks(self, device_id: str, start: int, end: int) -> AsyncIterator[bytes]:
        """SD-card playback from ``start`` to ``end`` (unix seconds) as MPEG-TS chunks."""
        self.stage[device_id] = "Opname opzoeken op de SD-kaart…"
        client_id = await self._user_id(device_id)
        track_id = f"playback-{device_id}-{start}-{uuid.uuid4().hex[:6]}"
        last: RelayError | None = None
        for attempt in range(3):
            relay = await self.request_relay(device_id, StreamType.PLAYBACK, track_id)
            fixer = TapoTsFixer()
            try:
                async for chunk in self._playback_once(relay, track_id, client_id, start, end):
                    out = fixer.feed(chunk)
                    if out:
                        yield out
                return
            except RelayError as exc:
                last = exc
                if "-52405" not in str(exc) or attempt == 2:
                    raise
                await asyncio.sleep(3 * (attempt + 1))
        if last:
            raise last

    async def _playback_once(
        self, relay: RelayParams, track_id: str, client_id: int, start: int, end: int
    ) -> AsyncIterator[bytes]:
        uuid_ = self.session.terminal_uuid
        t0 = time.monotonic()
        self.stage[relay_device(track_id)] = "Verbinden met de relay-server…"
        reader, writer, host, req_path = await _stream._open_relay(relay, uuid_, track_id)
        self.stage[relay_device(track_id)] = "Wachten tot de camera de opname stuurt…"
        seq = 1000 + (start % 20000)
        sent_any = False
        try:
            writer.write(_stream._relay_head(relay, uuid_, track_id, req_path, host).encode())
            play_req = (
                f'{{"type":"request","seq":{seq},"params":{{"playback":'
                f'{{"client_id":{client_id},"channels":[0,1],"scale":"1/1",'
                f'"start_time":"{start}","end_time":"{end}","event_type":[1,2]}},'
                f'"method":"get"}}}}'
            )
            writer.write(_stream._control_frame(play_req))
            await writer.drain()
            status = await _stream._read_status(reader)
            hdr = await _stream._read_headers(reader)
            if status != 200:
                raise RelayError(f"afspelen HTTP {status} ({hdr.get('x-request-type')})")
            span = max(end - start, 1)
            want = span + 2
            hard_cap = time.monotonic() + span * 4 + 240
            pts = _stream.PTSTracker()
            while time.monotonic() < hard_cap:
                try:
                    ct, payload = await asyncio.wait_for(
                        _stream._read_part(reader), timeout=_stream._IDLE_GAP
                    )
                except (TimeoutError, asyncio.IncompleteReadError) as exc:
                    if sent_any:
                        return
                    raise RelayError("de camera stuurde geen opname") from exc
                if "video/mp2t" in ct:
                    if not sent_any:
                        log.info("playback: first video after %.1fs", time.monotonic() - t0)
                        self.stage[relay_device(track_id)] = "Opname ontvangen, afspelen…"
                    sent_any = True
                    pts.update(payload)
                    yield payload
                    if pts.seconds() >= want:
                        return
                elif "application/json" in ct:
                    code = _stream._control_error(payload)
                    if code:
                        raise _stream._stream_refused(code)
                    if _stream._is_end_notification(payload.decode("latin-1", "replace")):
                        return
        finally:
            try:
                writer.write(_stream._stop_frame(seq + 1, client_id))
                await writer.drain()
            except Exception:
                pass
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


def relay_device(track_id: str) -> str:
    """Device id from our own track ids ("playback-<device>-<start>-<rnd>")."""
    parts = track_id.split("-")
    return parts[1] if len(parts) > 1 else track_id


class PrivacyNotSupported(OnTapoError):
    """The cloud refused to change privacy mode for this camera."""


async def _privacy_get(cloud: TapoCloud, device_id: str) -> bool:
    return await cloud._authed(lambda: cloud.device(device_id).get_privacy_mode())


async def _legacy_passthrough(cloud: TapoCloud, device_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """The older ``/api/v2/common/passthrough`` route on the account's app server.

    The newer services-sync gateway rejects every ``set*`` method; this route is
    what older Tapo/Kasa clients use and still accepts them for some models.
    """
    s = cloud.session
    base = str(s.login_result.get("appServerUrl") or f"https://n-{cloud.region}-wap-gw.tplinkcloud.com").rstrip("/")
    path = "/api/v2/common/passthrough"
    body = json.dumps(
        {
            "deviceId": device_id,
            "requestData": {"method": "multipleRequest", "params": {"requests": [{"method": method, "params": params}]}},
        }
    ).encode()
    headers = s._signed_headers(path, body)
    headers["User-Agent"] = "Tapo CameraClient Android"
    resp = await s._client.post(f"{base}{path}", params={"token": s.token}, content=body, headers=headers)
    data = resp.json() if resp.content else {}
    code = data.get("error_code", data.get("errorCode", 0)) if isinstance(data, dict) else -1
    if code in (-20651, -20655) or resp.status_code == 401:
        raise Unauthorized("token expired")
    if resp.status_code != 200 or code:
        raise PrivacyNotSupported(f"passthrough http {resp.status_code} code {code}")
    rd = (data.get("result") or {}).get("responseData") or {}
    responses = (rd.get("result") or {}).get("responses") or []
    if responses and responses[0].get("error_code", 0):
        raise PrivacyNotSupported(f"camera antwoordde error_code {responses[0].get('error_code')}")
    return rd


async def set_privacy(cloud: TapoCloud, device_id: str, enabled: bool) -> bool:
    """Turn privacy mode (lens mask) on/off. Returns the state read back."""
    params = {"lens_mask": {"lens_mask_info": {"enabled": "on" if enabled else "off"}}}
    errors: list[str] = []
    try:
        await cloud._authed(lambda: _legacy_passthrough(cloud, device_id, "setLensMaskConfig", params))
        log.info("privacy set via legacy passthrough")
    except (PrivacyNotSupported, httpx.HTTPError, ValueError) as exc:
        errors.append(f"oude route: {exc}")
        try:
            await cloud.call(device_id, "setLensMaskConfig", params)
            log.info("privacy set via services-sync")
        except (CloudError, OnTapoError) as exc2:
            errors.append(f"nieuwe route: {exc2}")
            log.info("privacy set failed: %s", errors)
            raise PrivacyNotSupported("; ".join(errors)) from exc2
    await asyncio.sleep(1.0)
    return await _privacy_get(cloud, device_id)


def friendly_error(exc: BaseException) -> str:
    """A short Dutch explanation for an exception, for the UI."""
    if isinstance(exc, MfaPending):
        return "Er is een verificatiecode verstuurd."
    if isinstance(exc, AuthError):
        text = str(exc)
        if "-20601" in text or "-20600" in text or "password" in text.lower():
            return "E-mailadres of wachtwoord klopt niet."
        if "checkMFACode" in text:
            return f"De code werd niet geaccepteerd (onjuist of verlopen). ({text[:120]})"
        if "VC4TerminalMFA" in text:
            return f"TP-Link kon de code niet versturen via deze methode. Probeer de andere. ({text[:120]})"
        if "-20675" in text or "-20661" in text:
            return "Ongeldige of verlopen verificatiecode."
        return f"Inloggen mislukt: {text[:200]}"
    if isinstance(exc, Unauthorized):
        return "Je sessie is verlopen. Log opnieuw in."
    if isinstance(exc, RelayError):
        text = str(exc)
        if "-52405" in text:
            return (
                "De camera is al bezig met een opname afspelen/downloaden voor een andere app "
                "(bijv. de Tapo-app). Probeer het zo opnieuw."
            )
        return f"Videoverbinding mislukt: {text[:200]}"
    if isinstance(exc, CloudError):
        return f"De Tapo-cloud weigerde het verzoek (HTTP {exc.status_code})."
    if isinstance(exc, PrivacyNotSupported):
        return (
            "TP-Link staat het omzetten van de privacymodus via de cloud niet toe voor "
            f"deze camera. Gebruik hiervoor de Tapo-app. ({str(exc)[:160]})"
        )
    if isinstance(exc, OnTapoError):
        text = str(exc)
        if "-71114" in text:
            return "Geen bruikbare SD-kaart in deze camera."
        return text[:250]
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        return "Geen verbinding met de Tapo-cloud. Controleer je internet."
    if isinstance(exc, httpx.HTTPError):
        return f"Netwerkfout: {exc.__class__.__name__}"
    if isinstance(exc, asyncio.TimeoutError | TimeoutError):
        return "Time-out: de cloud of camera reageert niet."
    return f"{exc.__class__.__name__}: {str(exc)[:200]}"


def day_bounds_local(day: datetime) -> tuple[datetime, datetime]:
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = day.replace(hour=23, minute=59, second=59, microsecond=0)
    return start, end
