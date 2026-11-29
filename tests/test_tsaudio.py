"""The Tapo PCMA (stream type 0x90) -> Blu-ray LPCM rewrite."""
from __future__ import annotations

import array
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from tapodesk.tsaudio import ALAW, ULAW, TapoTsFixer

HERE = Path(__file__).parent
SRC = (HERE / "tapo_pcma.ts").read_bytes()  # 4 s, h264 + 440 Hz sine as PCMA, PMT type 0x90


# Like a real C520WS (from a user's stream diagnosis): PMT type 0x91, audio PES
# stream_id 0xC0, µ-law at 16 kHz.
C520 = (HERE / "c520_pcmu16.ts").read_bytes()


def _fixed(chunk: int = 5000, src: bytes = SRC) -> bytes:
    f = TapoTsFixer()
    out = bytearray()
    for i in range(0, len(src), chunk):
        out += f.feed(src[i : i + chunk])
    out += f.flush()
    assert f.audio_found
    return bytes(out)


def test_g711_tables():
    assert ALAW[0xD5] in (8, -8) and abs(ALAW[0x2A]) > 30000
    assert ULAW[0xFF] == 0 and abs(ULAW[0x00]) > 30000


def test_packets_stay_aligned_and_video_untouched():
    out = _fixed(chunk=777)  # chunk size not a multiple of 188
    assert len(out) % 188 == 0
    assert all(out[i] == 0x47 for i in range(0, len(out), 188))
    vid_in = b"".join(SRC[i : i + 188] for i in range(0, len(SRC), 188) if ((SRC[i + 1] & 0x1F) << 8 | SRC[i + 2]) == 0x100)
    vid_out = b"".join(out[i : i + 188] for i in range(0, len(out), 188) if ((out[i + 1] & 0x1F) << 8 | out[i + 2]) == 0x100)
    assert vid_in == vid_out


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("name", ["tapo_pcma.ts", "c520_pcmu16.ts", "c520_afstuff.ts"])
def test_ffmpeg_decodes_audio_at_right_pitch(tmp_path, name):
    SRC = (HERE / name).read_bytes()  # noqa: N806
    src = tmp_path / "in.ts"
    src.write_bytes(SRC)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv", str(src)],
                           capture_output=True, text=True).stdout
    assert "pcm_bluray" not in probe and "pcm_alaw" not in probe  # FFmpeg can't play the original audio
    fixed = tmp_path / "fixed.ts"
    fixed.write_bytes(_fixed(src=SRC))
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels",
                            "-of", "csv", str(fixed)], capture_output=True, text=True).stdout
    assert "pcm_bluray,48000,2" in probe
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(fixed), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    a = array.array("h", raw)
    assert 3.5 < len(a) / 8000 < 4.5
    seg = a[4000:12000]
    crossings = sum(1 for i in range(1, len(seg)) if (seg[i - 1] < 0) != (seg[i] < 0))
    assert abs(crossings / 2 - 440) < 10
    assert math.sqrt(sum(x * x for x in seg) / len(seg)) > 1000


def test_stream_without_tapo_audio_passes_through():
    plain = (HERE / "sample.ts").read_bytes()  # AAC audio: nothing to fix
    f = TapoTsFixer()
    assert f.feed(plain) == plain[: len(plain) // 188 * 188]
    assert not f.audio_found


def test_diagnose_analysis_describes_streams():
    from tapodesk.diagnose import analyse_ts

    text = "\n".join(analyse_ts(SRC))
    assert "stream_type=0x1b (H.264) pid=0x100" in text
    assert "stream_type=0x90" in text and "pid=0x101" in text


def test_sample_rate_detected():
    for src, rate in ((SRC, 8000), (C520, 16000)):
        f = TapoTsFixer()
        f.feed(src)
        assert f._rate == rate


def test_audio_format_known_within_first_kilobytes():
    """A silent primer packet must come right after the PMT, so a short player
    probe window always sees the audio format (otherwise: silent playback)."""
    out = _fixed(src=C520)
    first_audio = next(i for i in range(0, len(out), 188)
                       if ((out[i + 1] & 0x1F) << 8 | out[i + 2]) == 0x101 and out[i + 1] & 0x40)
    assert first_audio < 8 * 1024


def test_pmt_rewritten_when_camera_pads_in_adaptation_field():
    """The C520WS pads PAT/PMT packets in the adaptation field (payload ~27 bytes).
    v0.3.2 couldn't fit the 6 extra PMT bytes there and silently kept type 0x91."""
    from tapodesk.diagnose import analyse_ts

    raw = (HERE / "c520_afstuff.ts").read_bytes()
    out = _fixed(src=raw)
    text = "\n".join(analyse_ts(out))
    assert "stream_type=0x80" in text and "0x91" not in text
    assert "program_info=050448444d56" in text  # HDMV registration
    assert all(out[i] == 0x47 for i in range(0, len(out), 188))
