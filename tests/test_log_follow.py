import fcntl
import json
import os
import random
import subprocess
import sys
import unittest
from pathlib import Path

from harness import CLI, ROOT, Sandbox

sys.path.insert(0, str(CLI.parent))
import log_follow


class LogPages(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)
        self.path = Path(self.box.env["OTB_LOG_FILE"])

    def page(self, cursor="begin", **args):
        rc, reply = self.box.call("log-follow", cursor=cursor, **args)
        self.assertEqual(rc, 0, reply)
        return reply["result"]

    def test_cli_invoke_retry_and_resume_after_split_utf8(self):
        raw = "已完成\r\n下一条".encode()
        self.path.write_bytes(raw[:-1])
        first = self.page()
        self.assertEqual(first["records"], [{"text":"已完成","start":0,"end":11}])
        self.assertEqual((first["next_offset"], first["waiting_for_newline"], first["has_more"]), (11, True, False))
        cursor = first["next_cursor"]
        idle = self.box.run("log-follow", "--cursor", cursor)[1]["result"]
        self.assertEqual(idle["records"], [])
        self.assertEqual(idle["next_cursor"], cursor)
        with self.path.open("ab") as f:
            f.write(raw[-1:] + b"\n\n")
        second = self.page(cursor, lines=1)
        self.assertEqual(second["records"][0], {"start":11, "end":len(raw)+1, "text":"下一条"})
        self.assertTrue(second["has_more"])
        self.assertEqual(second, self.page(cursor, lines=1))
        last = self.page(second["next_cursor"])
        self.assertEqual([r["text"] for r in last["records"]], [""])
        self.assertFalse(last["has_more"])

    def test_end_inside_line_excludes_preexisting_record_even_across_pages(self):
        self.path.write_bytes(b"partial")
        first = self.page("end")
        self.assertEqual(first["records"], [])
        self.assertTrue(first["waiting_for_newline"])
        with self.path.open("ab") as f:
            f.write(b"x" * (log_follow.SCAN_BYTES+1) + b"\nnext\n")
        one = self.page(first["next_cursor"])
        self.assertTrue(one["has_more"])
        two = self.page(one["next_cursor"])
        self.assertEqual([r["text"] for r in two["records"]], ["next"])
        self.assertEqual(one["skipped_oversize"] + two["skipped_oversize"], 0)

    def test_oversized_exact_limit_and_filter_across_scan_boundary(self):
        limit = log_follow.LINE_BYTES
        self.path.write_bytes(b"!" * limit + b"\n" + b"!" * (log_follow.SCAN_BYTES*2) + b"\nabc!\n")
        pages = [self.page(contains="!")]
        while pages[-1]["has_more"]:
            pages.append(self.page(pages[-1]["next_cursor"], contains="!"))
        self.assertEqual(sum(p["skipped_oversize"] for p in pages), 1)
        self.assertEqual([r["text"] for p in pages for r in p["records"]], ["!" * limit, "abc!"])
        self.assertTrue(all(p["next_offset"]-p["start_offset"] <= log_follow.SCAN_BYTES for p in pages))

    def test_renamed_truncated_and_regrown_files_require_explicit_reset(self):
        self.path.write_bytes(b"old\n"*120)
        cursor = self.page("end")["next_cursor"]
        self.path.rename(self.path.with_suffix(".old"))
        self.path.write_bytes(b"new\n"*120)
        self.assertEqual(self.page(cursor)["reason"], "replaced")
        cursor = self.page("end")["next_cursor"]
        self.path.write_bytes(b"x\n")
        self.assertEqual(self.page(cursor)["reason"], "truncated")
        self.path.write_bytes(b"x\n"*300)
        reset = self.page(cursor)
        self.assertEqual((reset["status"],reset["reason"],reset["records"],reset["next_cursor"]),
                         ("reset_required","rewritten",[],None))

    def test_cursor_scope_bad_input_and_nonregular_source(self):
        cursor = self.page(contains="warning")["next_cursor"]
        code, reply = self.box.call("log-follow", cursor=cursor, contains="WARNING")
        self.assertEqual((code,reply["error"]["code"]), (2,"input"))
        other = self.path.with_name("same-file")
        os.link(self.path, other)
        self.box.env["OTB_LOG_FILE"] = str(other)
        for token in [cursor, "not-a-cursor"]:
            self.assertEqual(self.box.call("log-follow", cursor=token, contains="warning")[0], 2)
        fifo = self.path.with_suffix(".pipe")
        os.mkfifo(fifo)
        self.box.env["OTB_LOG_FILE"] = str(fifo)
        self.assertEqual(self.box.call("log-follow")[1]["error"]["code"], "config")

    def test_randomized_append_schedule_matches_independent_byte_oracle(self):
        rng = random.Random(2051)
        limit = log_follow.LINE_BYTES
        raw = b"\n".join(rng.choice(["命中🔎".encode(), b"", b"no", "命中".encode()+b"\xff",
                                     b"q"*(limit+3), "命中\r".encode()]) for _ in range(160)) + b"\n"
        self.path.write_bytes(b"")
        cursor = "begin"
        records, lost = [], 0
        pos = 0
        with self.path.open("ab", buffering=0) as writer, self.path.open("rb") as reader:
            while pos < len(raw):
                size = rng.randrange(1, 30000)
                writer.write(raw[pos:pos+size])
                pos += size
                for _ in range(100):
                    result = log_follow.poll(reader, self.path, os.fstat(reader.fileno()),
                                             dict(cursor=cursor, contains="命中", lines=rng.randint(1, 12)))
                    self.assertEqual(result["status"], "ok")
                    lost += result["skipped_oversize"]
                    records.extend(result["records"])
                    cursor = result["next_cursor"]
                    if not result["has_more"]:
                        break
                    self.assertGreater(result["next_offset"], result["start_offset"])
                else:
                    self.fail("读取游标没有收敛")
        expected, start, oversized = [], 0, 0
        for body in raw.split(b"\n")[:-1]:
            end = start+len(body)+1
            text = body.removesuffix(b"\r").decode("utf-8","replace")
            if len(body)>limit:
                oversized += 1
            elif "命中" in text:
                expected.append(dict(start=start,end=end,text=text))
            start = end
        self.assertEqual((records, lost), (expected, oversized))

    def test_mid_read_rewrite_discards_the_entire_page(self):
        self.path.write_bytes(b"old line\n"*5)
        with self.path.open("rb") as stream:
            class ChangingFile:
                fileno, seek = stream.fileno, stream.seek
                def readline(inner, limit):
                    chunk = stream.readline(limit)
                    self.path.write_bytes(b"new line\n"*5)
                    return chunk
            page = log_follow.poll(ChangingFile(), self.path, os.fstat(stream.fileno()),
                                   dict(cursor="begin", lines=1, contains=""))
        self.assertEqual((page["reason"],page["records"]), ("rewritten",[]))

    def test_checkpoint_consumer_restart_busy_and_rotation(self):
        self.path.write_bytes(b"one\ntwo\n")
        state = self.box.path / "progress.json"
        def run(*extra):
            return subprocess.run([sys.executable,str(ROOT/"demo/follow_logs.py"),"--checkpoint",str(state),
                                   "--max-pages","1","--lines","1",*extra],env=self.box.env,capture_output=True,text=True)
        def texts(proc):
            return [r["text"] for l in proc.stdout.splitlines() for r in json.loads(l).get("result",{}).get("records",[])]
        self.assertEqual(texts(run()), ["one"])
        saved = state.read_bytes()
        with state.with_name(state.name+".lock").open("ab") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            self.assertEqual(run().returncode,3)
        self.assertEqual(saved,state.read_bytes())
        self.assertEqual(texts(run()), ["two"])
        saved = state.read_bytes()
        self.path.rename(self.path.with_suffix(".1"))
        self.path.write_bytes(b"three\n")
        self.assertEqual(run().returncode,4)
        self.assertEqual(state.read_bytes(),saved)
        self.assertEqual(texts(run("--on-reset","begin")), ["three"])
        self.assertEqual(texts(run()), [])

    def test_invalid_cursor_fails_before_configuration_and_valid_cursor_can_retry_missing_file(self):
        del self.box.env["OTB_LOG_FILE"]
        self.assertEqual(self.box.call("log-follow", cursor="invalid")[0],2)
        self.box.env["OTB_LOG_FILE"] = str(self.path)
        cursor = self.page("end")["next_cursor"]
        old = self.path.with_suffix(".saved")
        self.path.rename(old)
        self.assertEqual(self.box.call("log-follow", cursor=cursor)[1]["error"]["code"],"config")
        with old.open("ab") as f:
            f.write(b"resumed\n")
        old.rename(self.path)
        self.assertEqual([r["text"] for r in self.page(cursor)["records"]],["resumed"])

    def test_flush_and_checkpoint_failure_replays_the_same_page(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from types import SimpleNamespace
        from unittest.mock import patch
        sys.path.insert(0,str(ROOT/"demo"))
        import follow_logs
        self.path.write_bytes(b"one\ntwo\n")
        args = SimpleNamespace(checkpoint=self.box.path/"ack", initial="begin", on_reset="stop",
                               contains="", lines=1, max_pages=1)
        with patch.dict(os.environ,self.box.env), redirect_stdout(StringIO()) as done:
            self.assertEqual(follow_logs.run(args),0)
        self.assertEqual(json.loads(done.getvalue())["result"]["records"][0]["text"],"one")
        saved = args.checkpoint.read_bytes()
        with patch.dict(os.environ,self.box.env), redirect_stdout(StringIO()) as interrupted:
            with patch.object(follow_logs, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
                follow_logs.run(args)
        self.assertEqual(args.checkpoint.read_bytes(),saved)
        with patch.dict(os.environ,self.box.env), redirect_stdout(StringIO()) as retry:
            self.assertEqual(follow_logs.run(args),0)
        self.assertEqual(retry.getvalue(),interrupted.getvalue())

    def test_end_poll_inspects_only_bounded_anchor_bytes_of_old_history(self):
        from unittest.mock import patch
        limit = log_follow.SCAN_BYTES
        self.path.write_bytes(b"x" * (limit * 8) + b"\n")
        reads = []
        native_pread = os.pread
        def counted(fd, size, start):
            reads.append((size,start))
            return native_pread(fd,size,start)
        with patch.object(log_follow.os,"pread",side_effect=counted), self.path.open("rb") as f:
            first = log_follow.poll(f,self.path,os.fstat(f.fileno()),dict(cursor="end",contains="hit",lines=1))
            with self.path.open("ab") as writer:
                writer.write(b"hit\n")
            next_page = log_follow.poll(f,self.path,os.fstat(f.fileno()),
                                        dict(cursor=first["next_cursor"],contains="hit",lines=1))
        self.assertEqual(next_page["next_offset"]-next_page["start_offset"],4)
        self.assertEqual(next_page["records"][0]["text"],"hit")
        self.assertTrue(all(size<=log_follow.ANCHOR_BYTES for size,_ in reads))
        self.assertLess(sum(n for n,_ in reads),1024)

    def test_rotation_during_read_returns_one_open_file_generation(self):
        self.path.write_bytes(b"old one\nold two\n")
        with self.path.open("rb") as stream:
            class RotatingFile:
                seek, fileno = stream.seek, stream.fileno
                changed = False
                def readline(inner, limit):
                    chunk = stream.readline(limit)
                    if not inner.changed:
                        inner.changed = True
                        self.path.rename(self.path.with_suffix(".1"))
                        self.path.write_bytes(b"new entry\n")
                    return chunk
            old = log_follow.poll(RotatingFile(),self.path,os.fstat(stream.fileno()),
                                  dict(cursor="begin",contains="",lines=20))
        self.assertEqual([r["text"] for r in old["records"]],["old one","old two"])
        self.assertEqual(self.page(old["next_cursor"])["reason"],"replaced")
        self.assertEqual([r["text"] for r in self.page()["records"]],["new entry"])
