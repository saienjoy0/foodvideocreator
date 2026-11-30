"""Preserve AAC priming edit when adding a leading empty MP4 edit.

Only ordinary, nonfragmented MP4 with a single original audio edit is
supported. Unknown layouts are blocked rather than altering audio samples.
"""
import struct


def boxes(f, start, end):
    while start + 8 <= end:
        f.seek(start)
        size, typ = struct.unpack(">I4s", f.read(8))
        header = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            header = 16
        elif size == 0:
            size = end - start
        if size < header or start + size > end:
            raise ValueError("invalid MP4 box")
        yield typ, start + header, start + size
        start += size
    if start != end:
        raise ValueError("trailing MP4 box bytes")


def one(f, region, typ):
    matches = [(a, b) for t, a, b in boxes(f, *region) if t == typ]
    if len(matches) != 1:
        raise ValueError("missing/ambiguous MP4 box: " + str(typ))
    return matches[0]


def read(f, start, length):
    f.seek(start)
    data = f.read(length)
    if len(data) != length:
        raise ValueError("short MP4 box")
    return data


def timescale(f, region):
    start, end = region
    version = read(f, start, 1)[0]
    offset = {0: 12, 1: 20}[version]
    if start + offset + 4 > end:
        raise ValueError("short timescale")
    scale = struct.unpack(">I", read(f, start + offset, 4))[0]
    if scale <= 0:
        raise ValueError("invalid timescale")
    return scale


def audio_edit(f):
    f.seek(0, 2)
    moov = one(f, (0, f.tell()), b"moov")
    movie_scale = timescale(f, one(f, moov, b"mvhd"))
    matches = []
    for typ, a, b in boxes(f, *moov):
        if typ != b"trak":
            continue
        mdia = one(f, (a, b), b"mdia")
        handler = one(f, mdia, b"hdlr")
        if read(f, handler[0] + 8, 4) != b"soun":
            continue
        scale = timescale(f, one(f, mdia, b"mdhd"))
        edit = one(f, one(f, (a, b), b"edts"), b"elst")
        start, end = edit
        version, count = struct.unpack(">II", read(f, start, 8))
        fmt = {0: ">IiHH", 0x01000000: ">QqHH"}[version]
        size = struct.calcsize(fmt)
        if count not in (1, 2) or start + 8 + size * count != end:
            raise ValueError("unsupported MP4 edit list")
        entries = [struct.unpack(fmt, read(f, start+8+i*size, size)) for i in range(count)]
        matches.append((movie_scale, scale, start+8, fmt, entries))
    if len(matches) != 1:
        raise ValueError("expected exactly one audio track")
    return matches[0]


def preserve_aac_edit(source, output, delay_seconds):
    with open(source, "rb") as f:
        src_movie, src_scale, _, _, src = audio_edit(f)
    with open(output, "r+b") as f:
        dst_movie, dst_scale, pos, fmt, dst = audio_edit(f)
        if src_scale != dst_scale or len(src) != 1 or len(dst) != 2:
            raise ValueError("unsupported audio edit geometry")
        duration, media_start, rate, fraction = src[0]
        if media_start < 0 or (rate, fraction) != (1, 0):
            raise ValueError("unsupported source audio edit")
        if dst[0][1:] != (-1, 1, 0) or dst[1][1:] != (0, 1, 0):
            raise ValueError("unexpected output edit")
        lead = round(delay_seconds * dst_movie)
        body = round(duration * dst_movie / src_movie)
        if abs(lead+body-sum(x[0] for x in dst)) > 2:
            raise ValueError("audio edit duration mismatch")
        f.seek(pos)
        f.write(struct.pack(fmt, lead, -1, 1, 0))
        f.write(struct.pack(fmt, body, media_start, 1, 0))
