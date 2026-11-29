"""Read a bounded page of complete LF-delimited records from one configured log."""
import hashlib
import os
import re

SCAN_BYTES = 256 * 1024
LINE_BYTES = 16 * 1024
ANCHOR_BYTES = 64
TOKEN = re.compile(r"v1\.([0-9a-f]{1,16}\.[0-9a-f]{1,16})\.([0-9a-f]{1,16})\.([nls])\.([0-9a-f]{24})\.([0-9a-f]{24})")


def digest(value):
    return hashlib.blake2s(value, digest_size=12).hexdigest()


def preceding(fd, position):
    length = min(ANCHOR_BYTES, position)
    return os.pread(fd, length, position - length)


def checkpoint(fd, position, tail):
    return digest(os.pread(fd, min(ANCHOR_BYTES, position), 0) + tail)


def reset(source_id, reason):
    return {"status": "reset_required", "source_id": source_id, "reason": reason,
            "records": [], "next_cursor": None}


def poll(stream, path, info, args):
    fd = stream.fileno()
    source = f"{info.st_dev:x}.{info.st_ino:x}"
    scope = digest(os.fsencode(os.path.abspath(path)) + b"\0" + args["contains"].encode("utf-8", "surrogatepass"))
    token, size = args["cursor"], info.st_size
    mode = "n"  # n: normal, l: skip an oversized record, s: skip a pre-existing partial record
    position = 0
    expected = None
    if token == "end":
        position = size
    elif token != "begin":
        match = TOKEN.fullmatch(token)
        if not match:
            raise ValueError("游标格式无效，请传回上次的 next_cursor")
        previous_source, offset, mode, previous_scope, expected = match.groups()
        if previous_scope != scope:
            raise ValueError("游标与当前日志路径或 contains 条件不匹配")
        if previous_source != source:
            return reset(source, "replaced")
        position = int(offset, 16)
        if position > size:
            return reset(source, "truncated")

    start = position
    tail = preceding(fd, start)
    if len(tail) != min(ANCHOR_BYTES, start):
        return reset(source, "truncated")
    if token == "end" and start and not tail.endswith(b"\n"):
        mode = "s"
    initial_anchor = checkpoint(fd, start, tail)
    if expected is not None and initial_anchor != expected:
        return reset(source, "rewritten")
    stop = min(size, start + SCAN_BYTES)
    stream.seek(start)
    records = []
    oversized = 0
    waiting = False
    while position < stop and len(records) < args["lines"]:
        raw = stream.readline(min(LINE_BYTES + 1, stop - position))
        if not raw:
            return reset(source, "truncated")
        complete = raw.endswith(b"\n")
        if mode != "n":
            if complete:
                oversized += int(mode == "l")
                mode = "n"
        elif complete:
            text = raw[:-1].removesuffix(b"\r").decode("utf-8", "replace")
            if args["contains"] in text:
                records.append({"start": position, "end": position + len(raw), "text": text})
        elif len(raw) > LINE_BYTES:
            mode = "l"
        else:
            # Retry from the beginning of this short record when its newline is available.
            waiting = stop == size
            break
        tail = (tail + raw)[-ANCHOR_BYTES:]
        position += len(raw)

    after = os.fstat(fd)
    if after.st_size < size:
        return reset(source, "truncated")
    if after.st_size == size and after.st_mtime_ns != info.st_mtime_ns:
        return reset(source, "rewritten")
    anchor = initial_anchor
    if position != start:
        if checkpoint(fd, start, preceding(fd, start)) != initial_anchor or preceding(fd, position) != tail:
            return reset(source, "rewritten")
        anchor = checkpoint(fd, position, tail)
    cursor = f"v1.{source}.{position:x}.{mode}.{scope}.{anchor}"
    waiting = waiting or (mode != "n" and position == size)
    return {"status": "ok", "source_id": source, "start_offset": start, "next_offset": position,
            "snapshot_bytes": size, "has_more": position < size and not waiting,
            "waiting_for_newline": waiting, "skipped_oversize": oversized, "records": records, "next_cursor": cursor}
