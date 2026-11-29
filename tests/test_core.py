"""Unit tests for the non-UI parts (no network: HTTP is mocked)."""
from __future__ import annotations

import base64
import json
import os
from datetime import datetime

import httpx
import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from tapodesk import storage
from tapodesk.cloud import TapoCloud, TapoSession, Thing, detect_region, friendly_error
from tapodesk.tapocare import CareEvent, MediaRef, TapoCare, decrypt


def test_detect_region():
    assert detect_region("https://n-euw1-wap.i.tplinkcloud.com") == "euw1"
    assert detect_region(None, "https://euw1-app-server.iot.i.tplinkcloud.com") == "euw1"
    assert detect_region("https://use1-account-api.i.tplinkcloud.com/x") == "use1"
    assert detect_region("https://n-wap.i.tplinkcloud.com") is None


def test_thing_from_api_decodes_nickname():
    nick = base64.b64encode("Tuin achter".encode()).decode()
    t = Thing.from_api(
        {"thingName": "ABC", "nickname": nick, "model": "C320WS", "deviceType": "SMART.IPCAMERA", "isOnline": True}
    )
    assert (t.device_id, t.name, t.is_camera, t.online) == ("ABC", "Tuin achter", True, True)
    plug = Thing.from_api({"thingName": "P1", "nickname": "", "deviceName": "P110", "deviceType": "SMART.TAPOPLUG"})
    assert plug.name == "P110" and not plug.is_camera and plug.type_label == "Slimme stekker"


def _encrypt(plain: bytes, key: bytes) -> bytes:
    iv = os.urandom(16)
    p = padding.PKCS7(128).padder()
    padded = p.update(plain) + p.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return iv + enc.update(padded) + enc.finalize()


def test_decrypt_roundtrip():
    key = os.urandom(16)
    plain = b"\x00\x00\x00\x18ftypmp42" + os.urandom(5000)
    assert decrypt(_encrypt(plain, key), base64.b64encode(key).decode()) == plain


def test_care_event_parsing():
    ev = CareEvent.from_api(
        {
            "uuid": "u1",
            "eventLocalTime": "2026-11-27 18:04:05",
            "video": [{"uri": "https://x/v.mp4", "duration": 12, "encryptionMethod": "AES-128-CBC",
                       "decryptionInfo": {"key": "AAAA"}}],
            "image": [{"uri": "https://x/i.jpg"}],
        }
    )
    assert ev.when == datetime(2026, 11, 27, 18, 4, 5)
    assert ev.video and ev.video.encryption == "AES-128-CBC" and ev.video.key_b64 == "AAAA"
    assert ev.image and ev.image.encryption == "NONE"
    assert ev.duration == 12


def _cloud_with(handler) -> TapoCloud:
    sess = TapoSession(token="tok", refresh_token="ref", account_base="https://n-wap.i.tplinkcloud.com")
    sess._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TapoCloud(sess)


async def test_things_region_fallback():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.host)
        assert req.headers["Authorization"] == "ut|tok"
        if req.url.host.startswith("use1"):
            return httpx.Response(200, json={"data": [
                {"thingName": "C1", "nickname": base64.b64encode(b"Voordeur").decode(),
                 "model": "C200", "deviceType": "SMART.IPCAMERA"},
                {"thingName": "P1", "nickname": "", "deviceName": "P100", "deviceType": "SMART.TAPOPLUG"},
            ]})
        return httpx.Response(200, json={"data": []})

    cloud = _cloud_with(handler)
    things = await cloud.things()
    assert [t.name for t in things] == ["Voordeur", "P100"]
    assert cloud.region == "use1"
    assert seen[0].startswith("euw1")  # NL default tried first
    assert cloud.to_dict()["region"] == "use1"
    # confirmed region is reused, no more probing
    seen.clear()
    await cloud.things()
    assert seen == ["use1-app-server.iot.i.tplinkcloud.com"]


async def test_things_refreshes_token_on_401():
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":  # refresh
            body = json.loads(req.content)
            assert body["method"] == "refreshToken"
            return httpx.Response(200, json={"result": {"token": "new"}})
        calls["n"] += 1
        if req.headers["Authorization"] == "ut|tok":
            return httpx.Response(401, json={})
        return httpx.Response(200, json={"data": [{"thingName": "C1", "deviceType": "SMART.IPCAMERA"}]})

    cloud = _cloud_with(handler)
    cloud._region_confirmed = True
    things = await cloud.things()
    assert cloud.session.token == "new" and len(things) == 1


async def test_tapo_care_list_and_fetch(tmp_path):
    key = os.urandom(16)
    payload = b"MP4DATA" * 100
    enc = _encrypt(payload, key)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v2/videos/list":
            assert req.url.host == "euw1-app-tapo-care.i.tplinknbu.com"
            assert req.url.params["deviceId"] == "C1"
            return httpx.Response(200, json={"total": 1, "index": [{
                "uuid": "e1", "eventLocalTime": "2026-11-27 08:00:00",
                "video": [{"uri": "https://cdn.example/v.mp4", "encryptionMethod": "AES-128-CBC",
                           "decryptionInfo": {"key": base64.b64encode(key).decode()}}]}]})
        return httpx.Response(404)

    cloud = _cloud_with(handler)
    care = TapoCare(cloud)
    page = await care.list_events("C1", datetime(2026, 11, 20), datetime(2026, 11, 28))
    assert page.total == 1 and page.events[0].uuid == "e1"

    # fetch() uses its own client: patch new_client in the module
    import tapodesk.tapocare as tc

    orig = tc.new_client
    tc.new_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=enc)))
    try:
        out = await care.fetch(page.events[0].video, tmp_path / "e1.mp4")
    finally:
        tc.new_client = orig
    assert out.read_bytes() == payload


async def test_tapo_care_unavailable_message():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errorCode": -82400, "message": "no subscription"})

    from tapodesk.tapocare import TapoCareUnavailable

    care = TapoCare(_cloud_with(handler))
    with pytest.raises(TapoCareUnavailable):
        await care.list_events("C1", datetime(2026, 11, 20), datetime(2026, 11, 28))


def test_session_storage_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    sess = TapoSession(token="t", refresh_token="r", email="a@b.nl")
    cloud = TapoCloud(sess, "euw1")
    storage.save_session(cloud.to_dict())
    back = TapoCloud.from_dict(storage.load_session())
    assert back.session.token == "t" and back.region == "euw1" and back.email == "a@b.nl"
    assert back.session.app_server == "euw1-app-server.iot.i.tplinkcloud.com"
    storage.clear_session()
    assert storage.load_session() is None


def test_friendly_errors():
    from ontapo.errors import AuthError, RelayError

    assert "wachtwoord" in friendly_error(AuthError("login failed: -20601"))
    assert "andere app" in friendly_error(RelayError("error_code -52405"))
    assert MediaRef.from_api({"uri": "x"}).encryption == "NONE"


def _mfa_server(push_fails: bool, calls: list):
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        body = json.loads(req.content) if req.content else {}
        calls.append((path, body))
        if path.endswith("/login"):
            return httpx.Response(200, json={"error_code": 0, "result": {"MFAProcessId": "P1", "supportedMFATypes": [1, 2]}})
        if path.endswith("getPushVC4TerminalMFA"):
            if push_fails:
                return httpx.Response(200, json={"error_code": -20680, "msg": "no app terminal"})
            return httpx.Response(200, json={"error_code": 0})
        if path.endswith("getEmailVC4TerminalMFA"):
            return httpx.Response(200, json={"error_code": 0})
        if path.endswith("checkMFACodeAndLogin"):
            return httpx.Response(200, json={"error_code": 0, "result": {"token": "T", "refreshToken": "R"}})
        return httpx.Response(404)
    return handler


@pytest.mark.parametrize("push_fails", [False, True])
async def test_mfa_flow(monkeypatch, push_fails):
    import ontapo.session as osess

    from tapodesk.cloud import MFA_APP, MFA_EMAIL, MfaPending

    calls: list = []
    monkeypatch.setattr(osess, "new_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(_mfa_server(push_fails, calls))))
    with pytest.raises(MfaPending) as ei:
        await TapoCloud.login("k@x.nl", "geheim", "euw1")
    pending = ei.value
    assert pending.method == (MFA_EMAIL if push_fails else MFA_APP)
    sent = [c for c in calls if "VC4TerminalMFA" in c[0]]
    if push_fails:
        assert sent[-1][0].endswith("getEmailVC4TerminalMFA") and sent[-1][1]["cloudPassword"] == "geheim"
    else:
        assert sent[0][1]["MFAType"] == 1 and sent[0][1]["MFAProcessId"] == "P1"
    await pending.cloud.complete_mfa(" 123456 ")
    check = calls[-1][1]
    assert check["code"] == "123456" and check["MFAType"] == pending.method and check["terminalBindEnabled"]
    assert pending.cloud.session.token == "T" and pending.cloud._password == ""
    assert calls[0][1]["terminalName"] == "TapoDesk (Windows)"
    await pending.cloud.aclose()


async def test_privacy_via_legacy_passthrough():
    from tapodesk.cloud import set_privacy

    state = {"on": True}
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        if req.url.path == "/api/v2/common/passthrough":
            seen.append("legacy")
            assert req.url.params["token"] == "tok" and body["deviceId"] == "C1"
            r = body["requestData"]["params"]["requests"][0]
            assert r["method"] == "setLensMaskConfig"
            state["on"] = r["params"]["lens_mask"]["lens_mask_info"]["enabled"] == "on"
            return httpx.Response(200, json={"error_code": 0, "result": {"responseData": {"result": {"responses": [{"error_code": 0}]}}}})
        if req.url.path.endswith("/services-sync"):
            m = body["inputParams"]["requestData"]["params"]["requests"][0]["method"]
            assert m == "getLensMaskConfig"
            return httpx.Response(200, json={"outputParams": {"responseData": {"result": {"responses": [
                {"method": m, "error_code": 0, "result": {"lens_mask": {"lens_mask_info": {"enabled": "on" if state["on"] else "off"}}}}]}}}})
        return httpx.Response(404)

    cloud = _cloud_with(handler)
    import tapodesk.cloud as c
    orig = c.asyncio.sleep
    async def nosleep(_): return None
    c.asyncio.sleep = nosleep
    try:
        assert await set_privacy(cloud, "C1", False) is False
    finally:
        c.asyncio.sleep = orig
    assert seen == ["legacy"]
    assert cloud.session.login_result == {} and "n-euw1-wap-gw" in "https://n-euw1-wap-gw.tplinkcloud.com"


async def test_privacy_refused_everywhere():
    from tapodesk.cloud import PrivacyNotSupported, set_privacy

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v2/common/passthrough":
            return httpx.Response(200, json={"error_code": -20571, "msg": "not allowed"})
        return httpx.Response(400, json={"message": "MODEL_SCHEMA_CHECK_FAILED"})

    with pytest.raises(PrivacyNotSupported) as ei:
        await set_privacy(_cloud_with(handler), "C1", False)
    assert "oude route" in str(ei.value) and "nieuwe route" in str(ei.value)
    assert "Tapo-app" in friendly_error(ei.value)


def test_detection_labels_and_priority():
    from datetime import timedelta, timezone

    from ontapo import Clip

    from tapodesk.cloud import Detection, label_recordings

    tz = timezone(timedelta(hours=1))
    t0 = datetime(2026, 11, 29, 10, 0, tzinfo=tz)
    clips = [
        Clip(t0, t0 + timedelta(hours=1), 1),
        Clip(t0 + timedelta(minutes=5), t0 + timedelta(minutes=6), 2),
        Clip(t0 + timedelta(minutes=20), t0 + timedelta(minutes=21), 2),
        Clip(t0 + timedelta(minutes=40), t0 + timedelta(minutes=41), 2),
    ]
    base = int(t0.timestamp())
    dets = [
        Detection.from_api({"start_time": base + 310, "end_time": base + 320, "alarm_type": "2", "events_1": 2}),
        Detection.from_api({"start_time": base + 312, "end_time": base + 330, "alarm_type": 6, "events_1": 34}),
        Detection.from_api({"start_time": base + 1205, "end_time": base + 1210, "alarm_type": 9}),
    ]
    recs = label_recordings(clips, dets)
    assert [r.label for r in recs] == ["Doorlopend", "Persoon", "Huisdier", "Beweging"]
    assert recs[1].codes == {2, 6}
    # missing alarm_type is read as motion, like the app does
    assert Detection.from_api({"start_time": 1, "end_time": 2}).alarm_type == 2


def test_care_event_codes_from_raw_fields():
    from tapodesk.tapocare import care_event_codes

    assert care_event_codes({"eventType": "PersonDetected"}) == {6}
    assert care_event_codes({"detectTypes": ["pet", "motion"]}) == {9, 2}
    assert care_event_codes({"alarmType": 8}) == {8}
    assert care_event_codes({"videoType": 1, "uuid": "x"}) == set()  # not an event field
    assert care_event_codes({"video": [{"uri": "https://x/person.mp4"}]}) == set()
