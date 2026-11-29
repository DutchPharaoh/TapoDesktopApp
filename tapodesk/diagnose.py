"""Stream diagnostics: describe *how* a camera sends its live stream.

Produces a short technical text (no video, no tokens) that shows which multipart
content types the relay sends, which elementary streams are in the MPEG-TS
(stream types, PIDs, descriptors) and what the audio packets look like. Used to
support camera models whose audio isn't recognised yet.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import Counter, defaultdict

from ontapo import StreamType
from ontapo import stream as _stream

from .cloud import TapoCloud

STREAM_TYPE_NAMES = {
    0x02: "MPEG-2 video", 0x03: "MPEG-1 audio", 0x04: "MPEG-2 audio", 0x06: "private (PES)",
    0x0F: "AAC (ADTS)", 0x11: "AAC (LATM)", 0x1B: "H.264", 0x24: "H.265", 0x80: "LPCM (Blu-ray)",
    0x81: "AC-3", 0x90: "Tapo PCMA?", 0x91: "Tapo PCMU?",
}


async def _read_part_full(reader: asyncio.StreamReader) -> tuple[dict[str, str], bytes]:
    while True:
        line = await _stream._read_line(reader)
        if _stream._DEVICE_BOUNDARY in line:
            break
    hdr = await _stream._read_headers(reader)
    clen = int(hdr.get("content-length", "0") or 0)
    payload = await reader.readexactly(clen) if clen > 0 else b""
    return hdr, payload


def analyse_ts(data: bytes) -> list[str]:
    lines: list[str] = []
    start = data.find(b"\x47")
    if start < 0:
        return ["geen MPEG-TS-sync gevonden; eerste bytes: " + data[:32].hex()]
    if start:
        lines.append(f"TS begint op offset {start}")
    pids: Counter[int] = Counter()
    pes_ids: dict[int, Counter[int]] = defaultdict(Counter)
    first_payload: dict[int, bytes] = {}
    pes_sizes: dict[int, list[int]] = defaultdict(list)
    pmt_pid = None
    pmt_lines: list[str] = []
    cur: dict[int, bytearray] = {}
    for i in range(start, len(data) - 187, 188):
        p = data[i : i + 188]
        if p[0] != 0x47:
            lines.append(f"sync verloren op {i}")
            break
        pid = ((p[1] & 0x1F) << 8) | p[2]
        pusi = bool(p[1] & 0x40)
        pids[pid] += 1
        afc = (p[3] >> 4) & 3
        off = 4 + (1 + p[4] if afc == 3 else 0)
        if afc == 2 or off >= 188:
            continue
        pay = p[off:]
        if pid == 0 and pusi:
            sec = pay[1 + pay[0] :]
            if len(sec) >= 16:
                pmt_pid = ((sec[10] & 0x1F) << 8) | sec[11]
            continue
        if pid == pmt_pid and pusi and not pmt_lines:
            sec = pay[1 + pay[0] :]
            length = ((sec[1] & 0x0F) << 8) | sec[2]
            pil = ((sec[10] & 0x0F) << 8) | sec[11]
            pmt_lines.append(f"PMT pid=0x{pid:x} program_info={sec[12:12 + pil].hex() or '-'}")
            j = 12 + pil
            end = min(3 + length - 4, len(sec))
            while j + 5 <= end:
                st = sec[j]
                epid = ((sec[j + 1] & 0x1F) << 8) | sec[j + 2]
                esl = ((sec[j + 3] & 0x0F) << 8) | sec[j + 4]
                desc = sec[j + 5 : j + 5 + esl].hex() or "-"
                pmt_lines.append(
                    f"  stream_type=0x{st:02x} ({STREAM_TYPE_NAMES.get(st, 'onbekend')}) pid=0x{epid:x} descriptors={desc}"
                )
                j += 5 + esl
            continue
        if pusi:
            if pid in cur and cur[pid]:
                pes_sizes[pid].append(len(cur[pid]))
            cur[pid] = bytearray(pay)
            if pay[:3] == b"\x00\x00\x01":
                pes_ids[pid][pay[3]] += 1
                if pid not in first_payload and len(pay) > 9:
                    hl = pay[8]
                    first_payload[pid] = bytes(pay[: 9 + hl + 24])
        elif pid in cur:
            cur[pid] += pay
    lines += pmt_lines or ["geen PMT gevonden"]
    for pid, n in sorted(pids.items()):
        ids = ", ".join(f"0x{k:02x}×{v}" for k, v in pes_ids[pid].items()) or "-"
        sizes = pes_sizes[pid]
        avg = f", gem. PES {sum(sizes) // len(sizes)} B" if sizes else ""
        lines.append(f"pid=0x{pid:x}: {n} pakketten, PES stream_id {ids}{avg}")
        if pid in first_payload and pid not in (0,):
            lines.append(f"    eerste PES: {first_payload[pid].hex()}")
    return lines


async def diagnose_live(
    cloud: TapoCloud, device_id: str, seconds: float = 8.0, resolution: str = "HD"
) -> tuple[str, bytes]:
    track_id = f"preview-{device_id}-{uuid.uuid4().hex[:8]}"
    relay = await cloud.request_relay(device_id, StreamType.PREVIEW, track_id)
    reader, writer, host, req_path = await _stream._open_relay(relay, cloud.session.terminal_uuid, track_id)
    report: list[str] = [f"TapoDesk stream-diagnose · resolutie {resolution} · {seconds:.0f}s"]
    cts: Counter[str] = Counter()
    ct_bytes: Counter[str] = Counter()
    hdr_examples: dict[str, str] = {}
    json_msgs: list[str] = []
    ts = bytearray()
    try:
        writer.write(_stream._relay_head(relay, cloud.session.terminal_uuid, track_id, req_path, host).encode())
        writer.write(
            _stream._control_frame(
                '{"type":"request","seq":1,"params":{"preview":'
                f'{{"audio":["default"],"channels":[0],"resolutions":["{resolution}"]}},'
                '"method":"get"}}'
            )
        )
        await writer.drain()
        status = await _stream._read_status(reader)
        await _stream._read_headers(reader)
        report.append(f"relay HTTP {status}")
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                hdr, payload = await asyncio.wait_for(_read_part_full(reader), timeout=_stream._IDLE_GAP)
            except (TimeoutError, asyncio.IncompleteReadError):
                report.append("stream gestopt / time-out")
                break
            ct = hdr.get("content-type", "?")
            cts[ct] += 1
            ct_bytes[ct] += len(payload)
            if ct not in hdr_examples:
                safe = {k: v for k, v in hdr.items() if "token" not in k.lower() and "key" not in k.lower()}
                hdr_examples[ct] = ", ".join(f"{k}={v}" for k, v in safe.items())
            if "mp2t" in ct:
                if len(ts) < 6_000_000:
                    ts += payload
            elif "json" in ct and len(json_msgs) < 5:
                json_msgs.append(payload[:200].decode("latin-1", "replace"))
            elif len(payload) and ct not in ("?",):
                hdr_examples[ct] += f" | eerste bytes {payload[:16].hex()}"
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
    report.append("multipart-delen:")
    for ct, n in cts.most_common():
        report.append(f"  {ct}: {n}× ({ct_bytes[ct] // 1024} KB)  [{hdr_examples.get(ct, '')}]")
    for m in json_msgs:
        report.append(f"  json: {m}")
    report.append("MPEG-TS:")
    report += ["  " + line for line in analyse_ts(bytes(ts))]
    return "\n".join(report), bytes(ts)


def fix_report(raw: bytes) -> tuple[str, bytes]:
    """Run the audio rewrite over a captured stream and describe the result."""
    from .tsaudio import TapoTsFixer

    f = TapoTsFixer()
    out = bytearray()
    for i in range(0, len(raw), 64 * 1024):
        out += f.feed(raw[i : i + 64 * 1024])
    out += f.flush()
    lines = [
        f"omzetting: audio_found={f.audio_found}, rate={f._rate}, primer={f._primed}, "
        f"in {len(raw) // 1024} KB -> uit {len(out) // 1024} KB"
    ]
    lines += ["  na omzetting: " + line for line in analyse_ts(bytes(out)) if "PMT" in line or "stream_type" in line]
    return "\n".join(lines), bytes(out)
