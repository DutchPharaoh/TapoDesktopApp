"""End-to-end UI test against the fake backend (offscreen Qt)."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The CI sandbox has no sound server and its PipeWire plugin crashes; Windows uses WASAPI.
os.environ.setdefault("QT_AUDIO_BACKEND", "null")

from PySide6.QtWidgets import QApplication  # noqa: E402

from tapodesk.asyncrunner import AsyncRunner  # noqa: E402
from tapodesk.context import AppContext  # noqa: E402
from tapodesk.ui import theme  # noqa: E402
from tapodesk.ui.device_page import CameraPage, OtherDevicePage  # noqa: E402
from tapodesk.ui.main_window import MainWindow  # noqa: E402

from .fake_backend import FakeCare, FakeCloud  # noqa: E402

SHOTS = Path(os.environ.get("TAPODESK_SHOTS", "")) if os.environ.get("TAPODESK_SHOTS") else None


def wait(app: QApplication, cond, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def shot(win, name: str) -> None:
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        win.grab().save(str(SHOTS / f"{name}.png"))


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    os.environ["APPDATA"] = str(tmp_path_factory.mktemp("appdata"))
    os.environ["LOCALAPPDATA"] = str(tmp_path_factory.mktemp("local"))
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    runner = AsyncRunner()
    ctx = AppContext(runner)
    cloud = FakeCloud()
    ctx.set_cloud(cloud)
    ctx.care = FakeCare(cloud)
    win = MainWindow(ctx)
    win.resize(1360, 840)
    win.show()
    yield app, ctx, cloud, win
    win.close()
    runner.run_sync(ctx.bridge.stop())
    runner.shutdown()


def test_device_list_and_live(env):
    app, ctx, cloud, win = env
    win.load_devices()
    assert wait(app, lambda: win.list.count() == 4)
    assert "3 camera's" in win.list_status.text()
    # first camera opens automatically and starts live view
    assert wait(app, lambda: isinstance(win.page, CameraPage))
    page: CameraPage = win.page
    assert page.thing.name == "Voordeur"
    assert wait(app, lambda: not page.live.player.grab_image().isNull(), 15), "no live frame"
    assert wait(app, lambda: page.info is not None)
    shot(win, "1_live")


def test_ptz_visible_for_ptz_camera(env):
    app, ctx, cloud, win = env
    win.list.setCurrentRow(1)
    assert wait(app, lambda: isinstance(win.page, CameraPage) and win.page.thing.name == "Woonkamer")
    page = win.page
    assert wait(app, lambda: page.info is not None)
    assert page.live.ptz.isVisibleTo(page)
    assert page.live.presets.count() == 2
    shot(win, "2_live_ptz")


def test_offline_camera_shows_reason(env):
    app, ctx, cloud, win = env
    win.list.setCurrentRow(2)
    assert wait(app, lambda: isinstance(win.page, CameraPage) and win.page.thing.name == "Schuur")
    page = win.page
    assert wait(app, lambda: "niet beschikbaar" in page.live.player.message.text(), 15)
    assert "offline" in page.live.player.message.text()
    shot(win, "3_offline")


def test_sd_playback(env):
    app, ctx, cloud, win = env
    win.list.setCurrentRow(0)
    assert wait(app, lambda: win.page.thing.name == "Voordeur")
    page: CameraPage = win.page
    assert wait(app, lambda: page.info is not None)
    page.tabs.setCurrentIndex(1)
    sd = page.sd
    assert wait(app, lambda: sd.clip_list.count() == 5)
    assert "in orde" in sd.sd_label.text() and "vrij" in sd.sd_label.text()
    assert len(sd.timeline.segments) == 5
    # click on the timeline inside the 12:00 continuous segment
    sd._on_time(13 * 3600 + 15 * 60)
    assert wait(app, lambda: len(cloud.playback_calls) >= 1)
    dev, start, end = cloud.playback_calls[-1]
    clip = sd.clips[3]
    assert dev == "CAM1" and start == int(clip.start.timestamp()) + 75 * 60 and end == int(clip.end.timestamp())
    assert wait(app, lambda: not sd.player.grab_image().isNull(), 15)
    assert not page.live.active  # live stopped while on another tab
    shot(win, "4_sd")


def test_cloud_tab(env):
    app, ctx, cloud, win = env
    page: CameraPage = win.page
    page.tabs.setCurrentIndex(2)
    tab = page.cloud
    assert wait(app, lambda: tab.list.count() == 6)
    assert wait(app, lambda: not tab.list.item(0).icon().isNull())
    tab._on_item(tab.list.item(0))
    assert wait(app, lambda: tab.btn_save.isEnabled())
    assert wait(app, lambda: not tab.player.grab_image().isNull(), 15)
    shot(win, "5_cloud")


def test_details_and_other_device(env):
    app, ctx, cloud, win = env
    page: CameraPage = win.page
    page.tabs.setCurrentIndex(3)
    app.processEvents()
    shot(win, "6_info")
    win.list.setCurrentRow(3)
    assert wait(app, lambda: isinstance(win.page, OtherDevicePage))
    shot(win, "7_plug")


def test_privacy_camera_shows_message(env):
    app, ctx, cloud, win = env
    win.list.setCurrentRow(1)  # Woonkamer, privacy on in the fake
    assert wait(app, lambda: isinstance(win.page, CameraPage) and win.page.thing.name == "Woonkamer")
    page = win.page
    page.tabs.setCurrentIndex(0)
    assert wait(app, lambda: page.live.privacy_on is True)
    assert "Privacymodus staat aan" in page.live.player.message.text()
    assert page.live.btn_privacy.isVisibleTo(page) and "aan" in page.live.btn_privacy.text()
    shot(win, "8_privacy")


def test_fullscreen_hides_everything_and_restores(env):
    app, ctx, cloud, win = env
    win.list.setCurrentRow(0)
    assert wait(app, lambda: isinstance(win.page, CameraPage) and win.page.thing.name == "Voordeur")
    page = win.page
    page.tabs.setCurrentIndex(0)
    player = page.live.player
    sidebar = win.list.parentWidget()
    assert sidebar.isVisible() and page.tabs.tabBar().isVisible() and player.btn_mute.isVisible()
    player.toggle_fullscreen()
    app.processEvents()
    assert player.is_fullscreen() and win.isFullScreen()
    assert not sidebar.isVisible() and not page.tabs.tabBar().isVisible() and not player.btn_mute.isVisible()
    assert player.stack.isVisible()
    player.toggle_fullscreen()
    app.processEvents()
    assert not player.is_fullscreen() and not win.isFullScreen()
    assert sidebar.isVisible() and page.tabs.tabBar().isVisible() and player.btn_mute.isVisible()


def test_mute_button_remembers_choice(env):
    app, ctx, cloud, win = env
    player = win.page.live.player
    assert "Geluid aan" in player.btn_mute.text()  # sound on by default
    player.toggle_mute()
    from tapodesk import storage
    from tapodesk.ui.player import VideoPlayer

    assert storage.load_settings()["muted"] is True
    other = VideoPlayer()
    assert "Geluid uit" in other.btn_mute.text()
    other.player.setVideoOutput(None)
    other.deleteLater()
    app.processEvents()
    player.toggle_mute()
    assert storage.load_settings()["muted"] is False


def test_stream_diagnosis_runs_audio_checks(env, monkeypatch):
    """Diagnose button: capture -> rewrite -> play the fragment and the live stream."""
    app, ctx, cloud, win = env
    import tapodesk.diagnose as diag

    c520 = (Path(__file__).parent / "c520_afstuff.ts").read_bytes()  # padded like the real C520WS

    async def fake_diag(cloud_, device_id, seconds=8.0, resolution="HD"):
        return "fake capture", c520

    monkeypatch.setattr(diag, "diagnose_live", fake_diag)
    win.list.setCurrentRow(0)
    assert wait(app, lambda: isinstance(win.page, CameraPage) and win.page.thing.name == "Voordeur")
    page: CameraPage = win.page
    page.tabs.setCurrentIndex(3)
    page._diagnose()
    assert wait(app, lambda: page.btn_copy.isEnabled() and "test 2" in page.diag_text.toPlainText(), 40)
    text = page.diag_text.toPlainText()
    assert "rate=16000" in text and "stream_type=0x80" in text
    line = next(ln for ln in text.splitlines() if ln.startswith("test 1"))
    assert "hasAudio=True" in line
    secs = float(line.split("gedecodeerde audio ")[1].split("s")[0])
    assert secs > 2.5, line
