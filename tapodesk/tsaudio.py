"""Make Tapo's MPEG-TS audio playable.

Tapo cameras put G.711 audio in their MPEG-TS with private stream types
(0x90 = PCMA/A-law, 0x91 = PCMU/µ-law, the same values go2rtc uses). FFmpeg, and
therefore Qt's media player, does not recognise those, so the video plays
silently. FFmpeg can't even read back PCMA that it muxed into TS itself.

:class:`TapoTsFixer` rewrites the stream on the fly:

* the PMT gets stream type 0x80 (Blu-ray LPCM) plus an ``HDMV`` registration
  descriptor, which FFmpeg's demuxer understands;
* every audio PES is decoded from G.711, resampled 8/16 kHz → 48 kHz (linear
  interpolation; Blu-ray LPCM has no lower rate), written as 16-bit big-endian
  stereo (mono duplicated; Blu-ray LPCM pads mono anyway) with the 4-byte LPCM header, and re-packetised into TS packets.

Video packets pass through untouched; timestamps (PTS) are kept, so sound stays
in sync with the picture. Pure Python, roughly 1 ms of CPU per 100 ms of audio.
"""
from __future__ import annotations

import logging
import struct

log = logging.getLogger(__name__)

TS = 188
SYNC = 0x47
TAPO_PCMA = 0x90
TAPO_PCMU = 0x91
LPCM_BLURAY = 0x80
UPSAMPLE = 6  # 8 kHz -> 48 kHz
HDMV_DESC = b"\x05\x04HDMV"


def _alaw_to_linear(a: int) -> int:
    a ^= 0x55
    t = (a & 0x0F) << 4
    seg = (a & 0x70) >> 4
    if seg == 0:
        t += 8
    elif seg == 1:
        t += 0x108
    else:
        t = (t + 0x108) << (seg - 1)
    return t if a & 0x80 else -t


def _ulaw_to_linear(u: int) -> int:
    u = ~u & 0xFF
    t = ((u & 0x0F) << 3) + 0x84
    t <<= (u & 0x70) >> 4
    return (0x84 - t) if u & 0x80 else (t - 0x84)


ALAW = [_alaw_to_linear(i) for i in range(256)]
ULAW = [_ulaw_to_linear(i) for i in range(256)]


def _crc32_mpeg(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) if crc & 0x80000000 else (crc << 1)
            crc &= 0xFFFFFFFF
    return crc


class TapoTsFixer:
    """Feed raw relay chunks in, get playable MPEG-TS out."""

    def __init__(self) -> None:
        self._buf = b""
        self._pmt_pid: int | None = None
        self._audio_pid: int | None = None
        self._table: list[int] = ALAW
        self._pes: bytearray | None = None
        self._cc = 0
        self._last = 0  # last decoded sample, for interpolation across PES packets
        self._pmt_cache: tuple[bytes, bytes] | None = None  # (original packet, rewritten)
        self._rate: int | None = None
        self._primed = False
        self._held: tuple[int, int | None, bytes] | None = None
        self.audio_found = False

    # -- public ---------------------------------------------------------------

    def feed(self, data: bytes) -> bytes:
        buf = self._buf + data
        # resync if the chunk doesn't start on a packet boundary
        start = 0
        while start < len(buf) and buf[start] != SYNC:
            start += 1
        out = bytearray()
        n = (len(buf) - start) // TS
        for i in range(n):
            pkt = buf[start + i * TS : start + (i + 1) * TS]
            if pkt[0] != SYNC:  # lost sync: pass through, try to recover next time
                out += pkt
                continue
            out += self._packet(pkt)
        self._buf = buf[start + n * TS :]
        return bytes(out)

    # -- packets --------------------------------------------------------------

    def _packet(self, pkt: bytes) -> bytes:
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        pusi = bool(pkt[1] & 0x40)
        if pid == 0:
            self._parse_pat(pkt)
            return pkt
        if pid == self._pmt_pid and pusi:
            return self._rewrite_pmt(pkt)
        if self._audio_pid is not None and pid == self._audio_pid:
            return self._audio_packet(pkt, pusi)
        if self._audio_pid is not None and not self._primed and pusi:
            prime = self._prime(pkt)
            if prime:
                return prime + pkt
        return pkt

    def _prime(self, pkt: bytes) -> bytes:
        """20 ms of silence stamped with the first video PTS.

        Lets FFmpeg learn the audio format from the very first kilobytes instead
        of waiting for the camera's first audio packet (which can be past the
        player's short probe window, leaving the stream silent).
        """
        pay = self._payload(pkt)
        if len(pay) < 14 or pay[:3] != b"\x00\x00\x01" or not (pay[7] >> 6) & 0x2:
            return b""
        self._primed = True
        pts = self._read_pts(pay)
        silence = b"\x00" * (48000 * self.SLICE_MS // 1000 * 4)
        audio = struct.pack(">HBB", len(silence), 0x31, 0x40) + silence
        opt = b"\x80\x80\x05" + self._pts_bytes(pts)
        return self._packetize(b"\x00\x00\x01\xc0" + struct.pack(">H", len(opt) + len(audio)) + opt + audio)

    @staticmethod
    def _payload(pkt: bytes) -> bytes:
        afc = (pkt[3] >> 4) & 0x3
        if afc == 2:
            return b""
        off = 4
        if afc == 3:
            off += 1 + pkt[4]
        return pkt[off:]

    def _parse_pat(self, pkt: bytes) -> None:
        if not pkt[1] & 0x40:
            return
        p = self._payload(pkt)
        if not p:
            return
        sec = p[1 + p[0] :]
        if len(sec) < 12 or sec[0] != 0x00:
            return
        length = ((sec[1] & 0x0F) << 8) | sec[2]
        body = sec[8 : 3 + length - 4]
        for j in range(0, len(body) - 3, 4):
            prog = (body[j] << 8) | body[j + 1]
            pid = ((body[j + 2] & 0x1F) << 8) | body[j + 3]
            if prog != 0:
                self._pmt_pid = pid
                return

    def _rewrite_pmt(self, pkt: bytes) -> bytes:
        if self._pmt_cache and self._pmt_cache[0] == pkt:
            return self._pmt_cache[1]
        afc = (pkt[3] >> 4) & 0x3
        off = 4 + (1 + pkt[4] if afc == 3 else 0)
        pointer = pkt[off]
        sec_start = off + 1 + pointer
        sec = pkt[sec_start:]
        if len(sec) < 12 or sec[0] != 0x02:
            return pkt
        length = ((sec[1] & 0x0F) << 8) | sec[2]
        if 3 + length > len(sec):
            return pkt  # PMT spanning several packets: leave alone
        prog_info_len = ((sec[10] & 0x0F) << 8) | sec[11]
        prog_info = sec[12 : 12 + prog_info_len]
        es = sec[12 + prog_info_len : 3 + length - 4]
        new_es = bytearray()
        j = 0
        changed = False
        found: list[str] = []
        while j + 5 <= len(es):
            st = es[j]
            epid = ((es[j + 1] & 0x1F) << 8) | es[j + 2]
            esl = ((es[j + 3] & 0x0F) << 8) | es[j + 4]
            entry = bytearray(es[j : j + 5 + esl])
            found.append(f"0x{st:02x}@0x{epid:x}")
            if st in (TAPO_PCMA, TAPO_PCMU):
                self._audio_pid = epid
                self._table = ALAW if st == TAPO_PCMA else ULAW
                entry[0] = LPCM_BLURAY
                changed = True
                self.audio_found = True
            new_es += entry
            j += 5 + esl
        if self._pmt_cache is None:
            log.info("TS streams: %s%s", ", ".join(found), " (Tapo-audio omgezet)" if changed else "")
        if not changed:
            self._pmt_cache = (pkt, pkt)
            return pkt
        if HDMV_DESC not in prog_info:
            prog_info = prog_info + HDMV_DESC
        head = bytearray(sec[:12])
        new_len = 9 + len(prog_info) + len(new_es) + 4
        head[1] = (head[1] & 0xF0) | ((new_len >> 8) & 0x0F)
        head[2] = new_len & 0xFF
        head[10] = (head[10] & 0xF0) | ((len(prog_info) >> 8) & 0x0F)
        head[11] = len(prog_info) & 0xFF
        body = bytes(head) + prog_info + bytes(new_es)
        new_sec = body + struct.pack(">I", _crc32_mpeg(body))
        new_pkt = self._repack_section(pkt, off, sec_start, new_sec)
        if new_pkt is None:
            log.warning("PMT rewrite did not fit in one TS packet; audio stays unplayable")
            self._pmt_cache = (pkt, pkt)
            return pkt
        self._pmt_cache = (pkt, new_pkt)
        return new_pkt

    @staticmethod
    def _repack_section(pkt: bytes, off: int, sec_start: int, new_sec: bytes) -> bytes | None:
        """Rebuild a PSI packet around a (longer) section.

        Cameras differ in where they put the padding: FFmpeg pads with 0xFF after
        the section, Tapo cameras (e.g. C520WS) pad *before* it in the adaptation
        field. Shrink that adaptation-field stuffing to make room.
        """
        payload = pkt[off:sec_start] + new_sec  # pointer field (+ filler) + section
        if len(payload) > 184:
            return None
        afc = (pkt[3] >> 4) & 0x3
        af_body = b""
        if afc == 3 and pkt[4] > 0:
            af_body = pkt[5 : 5 + pkt[4]].rstrip(b"\xff") or b"\x00"  # keep flags + real fields
        room = 184 - len(payload)
        if room == 0:
            return bytes((pkt[0], pkt[1], pkt[2], (pkt[3] & 0xCF) | 0x10)) + payload
        if af_body and len(af_body) > room - 1:
            return None
        if not af_body:
            # pad after the section with 0xFF, as FFmpeg does
            return bytes((pkt[0], pkt[1], pkt[2], (pkt[3] & 0xCF) | 0x10)) + payload + b"\xff" * room
        af = bytes((room - 1,)) + af_body + b"\xff" * (room - 1 - len(af_body))
        return bytes((pkt[0], pkt[1], pkt[2], (pkt[3] & 0xCF) | 0x30)) + af + payload

    # -- audio ----------------------------------------------------------------

    def _audio_packet(self, pkt: bytes, pusi: bool) -> bytes:
        out = b""
        if pusi:
            if self._pes is not None:
                out = self._emit(bytes(self._pes))
            self._pes = bytearray()
        if self._pes is not None:
            self._pes += self._payload(pkt)
        return out

    # Tapo cameras send G.711 at 8 kHz or 16 kHz (the C520WS uses 16 kHz). The rate
    # isn't signalled, so it is measured from the PTS distance between the first two
    # audio packets. Output is cut into 20 ms PES packets: FFmpeg needs to see one
    # complete audio packet early to learn the format (with one 13 KB packet per
    # ~70 ms it gave up during probing and played the video silently).

    RATES = (8000, 16000, 24000, 48000)
    SLICE_MS = 20

    def _emit(self, pes: bytes) -> bytes:
        if len(pes) < 9 or pes[:3] != b"\x00\x00\x01":
            return b""
        stream_id = pes[3]
        hdr_len = pes[8]
        pts = self._read_pts(pes) if (pes[7] >> 6) & 0x2 else None
        samples = pes[9 + hdr_len :]
        if self._rate is None:
            if self._held is None:
                self._held = (stream_id, pts, samples)
                return b""
            self._rate = self._measure_rate(self._held[1], len(self._held[2]), pts)
            log.info("Tapo audio: %s, %d Hz", "PCMA" if self._table is ALAW else "PCMU", self._rate)
            held, self._held = self._held, None
            return self._emit_samples(*held) + self._emit_samples(stream_id, pts, samples)
        return self._emit_samples(stream_id, pts, samples)

    def flush(self) -> bytes:
        """Emit audio still held back (only matters for very short streams)."""
        if self._held is not None:
            self._rate = self._rate or 8000
            held, self._held = self._held, None
            return self._emit_samples(*held)
        return b""

    def _measure_rate(self, pts1: int | None, nbytes: int, pts2: int | None) -> int:
        if pts1 is None or pts2 is None:
            return 8000
        dt = ((pts2 - pts1) % (1 << 33)) / 90000
        if dt <= 0.001 or dt > 2:
            return 8000
        est = nbytes / dt
        return min(self.RATES, key=lambda r: abs(r - est))

    @staticmethod
    def _read_pts(pes: bytes) -> int:
        b = pes[9:14]
        return ((b[0] >> 1) & 0x07) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1

    @staticmethod
    def _pts_bytes(pts: int) -> bytes:
        pts &= (1 << 33) - 1
        return bytes((
            0x21 | ((pts >> 29) & 0x0E),
            (pts >> 22) & 0xFF,
            0x01 | ((pts >> 14) & 0xFE),
            (pts >> 7) & 0xFF,
            0x01 | ((pts << 1) & 0xFE),
        ))

    def _emit_samples(self, stream_id: int, pts: int | None, samples: bytes) -> bytes:
        rate = self._rate or 8000
        factor = max(1, 48000 // rate)
        step = max(1, rate * self.SLICE_MS // 1000)
        out = bytearray()
        for off in range(0, len(samples), step):
            pcm = self._decode(samples[off : off + step], factor)
            audio = struct.pack(">HBB", len(pcm), 0x31, 0x40) + pcm  # stereo, 48 kHz, 16 bit
            if pts is not None:
                opt = b"\x80\x80\x05" + self._pts_bytes(pts + off * 90000 // rate)
            else:
                opt = b"\x80\x00\x00"
            pes_len = len(opt) + len(audio)
            out += self._packetize(
                b"\x00\x00\x01" + bytes((stream_id,)) + struct.pack(">H", min(pes_len, 0xFFFF)) + opt + audio
            )
        return bytes(out)

    def _decode(self, g711: bytes, factor: int = UPSAMPLE) -> bytes:
        table = self._table
        prev = self._last
        out: list[int] = []
        extend = out.extend
        for b in g711:
            cur = table[b]
            d = cur - prev
            for k in range(1, factor + 1):
                v = prev + d * k // factor
                extend((v, v))  # same sample left and right
            prev = cur
        self._last = prev
        return struct.pack(f">{len(out)}h", *out)

    def _packetize(self, pes: bytes) -> bytes:
        pid = self._audio_pid or 0
        out = bytearray()
        first = True
        pos = 0
        while pos < len(pes):
            chunk = pes[pos : pos + 184]
            pos += len(chunk)
            b1 = (0x40 if first else 0x00) | ((pid >> 8) & 0x1F)
            b2 = pid & 0xFF
            cc = self._cc
            self._cc = (self._cc + 1) & 0x0F
            if len(chunk) == 184:
                out += bytes((SYNC, b1, b2, 0x10 | cc)) + chunk
            else:
                stuff = 184 - len(chunk)  # adaptation field incl. its length byte
                if stuff == 1:
                    af = b"\x00"
                else:
                    af = bytes((stuff - 1, 0x00)) + b"\xff" * (stuff - 2)
                out += bytes((SYNC, b1, b2, 0x30 | cc)) + af + chunk
            first = False
        return bytes(out)
