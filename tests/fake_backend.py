"""A fake Tapo account for UI tests and screenshots (no network)."""
from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ontapo import Clip, SDCard

from tapodesk.cloud import CameraInfo, Detection, TapoCloud, TapoSession, Thing
from tapodesk.tapocare import CareEvent, CarePage, MediaRef, TapoCare

HERE = Path(__file__).parent
TS = (HERE / "sample.ts").read_bytes()
TZ = timezone(timedelta(hours=1))


class FakeCloud(TapoCloud):
    def __init__(self) -> None:
        super().__init__(TapoSession(token="x", email="karim@voorbeeld.nl"), "euw1")
        self.playback_calls: list[tuple[str, int, int]] = []
        self.privacy: dict[str, bool] = {"CAM2": True}

    async def things(self) -> list[Thing]:
        await asyncio.sleep(0.1)
        return [
            Thing("CAM1", "Voordeur", "C320WS", "SMART.IPCAMERA", True),
            Thing("CAM2", "Woonkamer", "C210", "SMART.IPCAMERA", True),
            Thing("CAM3", "Schuur", "C110", "SMART.IPCAMERA", False),
            Thing("PLUG1", "Kerstboom", "P110", "SMART.TAPOPLUG", True, raw={"fwVer": "1.3.1", "role": 0}),
        ]

    async def camera_info(self, device_id: str) -> CameraInfo:
        await asyncio.sleep(0.05)
        return CameraInfo(
            features=frozenset({"ptz", "sdCard", "detection", "personDetection", "lensMask"}),
            has_ptz=device_id == "CAM2",
            sd_card=SDCard("normal", "119.1GB", "12.3GB", 119_100_000_000, 12_300_000_000, loop_recording=True),
            firmware="1.4.2 Build 240816",
            model="C210",
            presets=[("1", "Bank"), ("2", "Deur")],
            timezone_offset_minutes=60,
            privacy=self.privacy.get(device_id, False),
        )

    async def move(self, device_id: str, x: int, y: int) -> None:
        await asyncio.sleep(0.05)

    async def recording_dates(self, device_id: str, start: str, end: str) -> list[str]:
        today = datetime.now(TZ)
        return [(today - timedelta(days=d)).strftime("%Y%m%d") for d in (0, 1, 2, 5)]

    async def clips_of_day(self, device_id: str, day: str) -> list[Clip]:
        base = datetime.strptime(day, "%Y%m%d").replace(tzinfo=TZ)
        out = []
        for h, m, dur, kind in [(0, 0, 6 * 3600, 1), (7, 12, 95, 2), (8, 30, 40, 2), (12, 0, 4 * 3600, 1), (17, 45, 300, 2)]:
            s = base + timedelta(hours=h, minutes=m)
            out.append(Clip(s, s + timedelta(seconds=dur), kind))
        return out

    async def detections(self, device_id: str, start: int, end: int) -> list[Detection]:
        # 07:12 clip: a person; 17:45 clip: a pet (+ motion bit). 08:30 clip: nothing -> "Beweging".
        out = []
        for c in await self.clips_of_day(device_id, datetime.fromtimestamp(start + 120, TZ).strftime("%Y%m%d")):
            if c.start.hour == 7:
                out.append(Detection(int(c.start.timestamp()) + 5, int(c.start.timestamp()) + 30, 6, frozenset({2, 6})))
            if c.start.hour == 17:
                out.append(Detection(int(c.start.timestamp()) + 1, int(c.start.timestamp()) + 9, 9, frozenset({2, 9})))
        # cloud clip ev1 (no own tag): a vehicle at that moment
        when = (datetime.now().replace(microsecond=0) - timedelta(hours=4)).replace(tzinfo=TZ)
        out.append(Detection(int(when.timestamp()) + 2, int(when.timestamp()) + 8, 8, frozenset({8})))
        return out

    async def _chunks(self):
        for i in range(0, len(TS), 188 * 100):
            yield TS[i : i + 188 * 100]
            await asyncio.sleep(0.03)

    async def live_chunks(self, device_id: str, resolution: str = "HD"):
        if device_id == "CAM3":
            from ontapo.errors import RelayError

            raise RelayError("de camera stuurde geen beeld (offline of in privacymodus?)")
            yield b""  # pragma: no cover
        async for c in self._chunks():
            yield c

    async def playback_chunks(self, device_id: str, start: int, end: int):
        self.playback_calls.append((device_id, start, end))
        async for c in self._chunks():
            yield c


class FakeCare(TapoCare):
    async def list_events(self, device_id, start, end, *, page=0, page_size=100) -> CarePage:
        await asyncio.sleep(0.05)
        now = datetime.now().replace(microsecond=0)
        raws = [{"eventType": "PersonDetected"}, {}, {"detectTypes": ["pet"]}, {"eventType": "Motion"}, {}, {}]
        evs = [
            CareEvent(
                uuid=f"ev{i}",
                when=now - timedelta(hours=3 * i + 1),
                video=MediaRef(f"https://cdn/{i}.mp4", duration=12 + i),
                image=MediaRef(f"https://cdn/{i}.jpg"),
                raw=raws[i],
            )
            for i in range(6)
        ]
        return CarePage(total=len(evs), events=evs)

    async def fetch(self, ref, target, progress=None):
        target.parent.mkdir(parents=True, exist_ok=True)
        src = HERE / ("thumb.jpg" if ref.uri.endswith(".jpg") else "sample.mp4")
        shutil.copyfile(src, target)
        if progress:
            progress(100, 100)
        return target
