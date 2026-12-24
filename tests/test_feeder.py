"""Tests for card/feeder.py. Run: python -m pytest tests/test_feeder.py
Only network use: a loopback stub that imitates the stack's /<token>/status and /<token>/snap."""
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "card")
sys.path.insert(0, HERE)          # the feeder is a standalone script, imported here by file name
import feeder as bc               # noqa: E402

SCRIPT = os.path.join(HERE, "feeder.py")
JPEG_A = b"\xff\xd8\xff\xe0" + b"A" * 400 + b"\xff\xd9"
JPEG_B = b"\xff\xd8\xff\xe0" + b"B" * 400 + b"\xff\xd9"


class Stub:
    """Switchable imitation of the stack's agent API."""

    def __init__(self):
        self.token = secrets.token_hex(18)
        self.state = "locked"      # locked | unlocked
        self.agent = "locked"      # locked | open
        self.host = ""
        self.done = 0
        self.snap_mode = "ok"      # ok | 403 | 500
        self.frame = JPEG_A
        self.status_hits = 0
        self.down = False          # True: drop every connection without an answer (stack gone, but fast)
        self.extra = {}            # new-stack keys: tier, control, phase, needsUnlock, paired (merged into /status)
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                self.send_response(code)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if stub.down:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.close_connection = True
                    return
                parts = self.path.split("/")
                if len(parts) != 3 or parts[1] != stub.token:
                    return self._send(404, b"not found", "text/plain")
                if parts[2] == "status":
                    stub.status_hits += 1
                    d = {"host": stub.host, "title": "t", "state": stub.state, "loggedIn": stub.agent == "open",
                         "doneCount": stub.done, "agent": stub.agent, "expiresAt": None, "sites": ["x"]}
                    d.update(stub.extra)
                    return self._send(200, json.dumps(d).encode())
                if parts[2] == "snap":
                    live = stub.state == "unlocked" or stub.extra.get("tier") in ("guest", "secure")
                    if not (live and stub.agent == "open") or stub.snap_mode == "403":     # the stub serves a picture even in `you`:
                        # whether it reaches the card is the feeder's decision, not the stub's
                        return self._send(403, b'{"error":"locked"}')
                    if stub.snap_mode == "500":
                        return self._send(500, b"boom", "text/plain")
                    return self._send(200, stub.frame, "image/jpeg")
                self._send(404, b'{"error":"route"}')

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def write_text(path, text):
    with open(path, "w") as fh:
        fh.write(text)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bctest-")
        self.out = os.path.join(self.tmp, "out")
        self.static = os.path.join(self.tmp, "static")
        os.mkdir(self.out)
        os.mkdir(self.static)
        self.stub = Stub()
        with open(os.path.join(self.out, "agent.token"), "w") as f:
            f.write(self.stub.token)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.stub.stop()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def feeder(self, **kw):
        name = "bc-" + secrets.token_hex(16)
        folder = os.path.join(self.static, name)
        os.mkdir(folder)
        self.folder = folder
        return bc.Feeder(self.out, folder, port=self.stub.port, grace=kw.pop("grace", 0.0), **kw)

    def state(self):
        with open(os.path.join(self.folder, "state.json"), "rb") as f:
            return json.loads(f.read())

    def frame_exists(self):
        return os.path.exists(os.path.join(self.folder, "frame.jpg"))


class PhaseTests(Base):
    def test_transitions_waiting_working_needs_you(self):
        f = self.feeder()
        self.assertTrue(f.tick())
        s = self.state()
        self.assertEqual((s["v"], s["phase"], s["saved"], s["frame"], s["site"]), (1, "waiting", False, False, None))
        self.assertEqual(s["step"], "Starting the browser")
        self.assertFalse(self.frame_exists())
        # unlocked with a saved session already: agent open -> working
        self.stub.state, self.stub.agent, self.stub.host = "unlocked", "open", "www.shop.example.com"
        f.tick()
        s = self.state()
        self.assertEqual((s["phase"], s["frame"], s["site"], s["step"]), ("working", True, "shop.example.com", "Working in the browser"))
        self.assertEqual(read_bytes(os.path.join(self.folder, "frame.jpg")), JPEG_A)
        # manual login: unlocked but agent locked -> needs_you
        self.stub.agent = "locked"
        f.tick()
        s = self.state()
        self.assertEqual((s["phase"], s["frame"], s["step"]), ("needs_you", False, "Your turn in the browser"))
        self.assertFalse(self.frame_exists())

    def test_state_file_shape_and_updated_changes(self):
        f = self.feeder()
        seen = set()
        for _ in range(4):
            f.tick()
            s = self.state()
            self.assertEqual(set(s), {"v", "phase", "saved", "step", "site", "updated", "frame", "mode", "tier", "paired"})
            self.assertEqual((s["v"], s["mode"], s["tier"], s["paired"]), (1, s["phase"], None, False))   # old stack: mode == phase
            self.assertRegex(s["updated"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertNotIn(s["updated"], seen)
            seen.add(s["updated"])

    def test_frame_only_while_agent_open_and_deleted_same_tick(self):
        f = self.feeder()
        self.stub.state, self.stub.agent = "unlocked", "open"
        f.tick()
        self.assertTrue(self.frame_exists())
        self.assertTrue(self.state()["frame"])
        self.stub.agent = "locked"
        f.tick()
        self.assertFalse(self.frame_exists())
        self.assertFalse(self.state()["frame"])
        # unlocked-but-no-session-yet at start never shows a frame either
        self.stub.agent = "open"
        f.tick()
        self.assertTrue(self.frame_exists())
        self.stub.state = "locked"
        f.tick()
        self.assertFalse(self.frame_exists())
        self.assertEqual(self.state()["phase"], "waiting")

    def test_frame_replaced_with_fresh_picture(self):
        f = self.feeder()
        self.stub.state, self.stub.agent = "unlocked", "open"
        f.tick()
        self.stub.frame = JPEG_B
        f.tick()
        self.assertEqual(read_bytes(os.path.join(self.folder, "frame.jpg")), JPEG_B)

    def test_saved_is_sticky(self):
        f = self.feeder()
        self.stub.state, self.stub.agent = "unlocked", "locked"
        f.tick()
        self.assertFalse(self.state()["saved"])
        self.stub.done = 1
        self.stub.agent = "open"
        f.tick()
        self.assertTrue(self.state()["saved"])
        self.stub.done = 0           # even if the counter were to drop, "saved" stays
        self.stub.agent = "locked"
        f.tick()
        self.assertTrue(self.state()["saved"])
        self.stub.state = "locked"
        f.tick()
        self.assertTrue(self.state()["saved"])

    def test_three_unreachable_ticks_close(self):
        f = self.feeder()
        self.stub.state, self.stub.agent = "unlocked", "open"
        f.tick()
        self.assertTrue(self.frame_exists())
        self.stub.down = True
        self.assertTrue(f.tick())
        self.assertFalse(self.frame_exists(), "frame must go as soon as the stack cannot be asked")
        self.assertTrue(f.tick())
        self.assertNotEqual(self.state()["phase"], "closed")
        self.assertFalse(f.tick())    # third miss
        s = self.state()
        self.assertEqual((s["phase"], s["frame"], s["step"]), ("closed", False, "Session ended"))
        self.assertFalse(self.frame_exists())
        self.assertFalse(f.tick())    # stays finished

    def test_grace_period_keeps_waiting_before_first_answer(self):
        self.stub.down = True
        f = self.feeder(grace=3600.0)
        for _ in range(6):
            self.assertTrue(f.tick())
        self.assertEqual(self.state()["phase"], "waiting")

    def test_missing_token_file_counts_as_unreachable(self):
        os.remove(os.path.join(self.out, "agent.token"))
        f = self.feeder()
        f.tick()
        f.tick()
        self.assertFalse(f.tick())
        self.assertEqual(self.state()["phase"], "closed")

    def test_stale_frame_kept_three_ticks_then_dropped(self):
        f = self.feeder()
        self.stub.state, self.stub.agent = "unlocked", "open"
        f.tick()
        self.assertTrue(self.frame_exists())
        for mode in ("403", "500", "403"):
            self.stub.snap_mode = mode
            f.tick()
            self.assertTrue(self.frame_exists(), "kept during the first 3 failed ticks")
            self.assertTrue(self.state()["frame"])
            self.assertEqual(self.state()["phase"], "working")
        self.stub.snap_mode = "500"
        f.tick()                      # 4th failed tick
        self.assertFalse(self.frame_exists())
        self.assertFalse(self.state()["frame"])
        self.stub.snap_mode = "ok"    # recovers
        f.tick()
        self.assertTrue(self.frame_exists())
        self.assertTrue(self.state()["frame"])

    def test_snap_failure_without_any_frame_stays_frameless(self):
        f = self.feeder()
        self.stub.state, self.stub.agent, self.stub.snap_mode = "unlocked", "open", "403"
        f.tick()
        self.assertFalse(self.frame_exists())
        self.assertFalse(self.state()["frame"])

    def test_garbage_snap_is_not_published(self):
        f = self.feeder()
        self.stub.state, self.stub.agent = "unlocked", "open"
        self.stub.frame = b"<html>not a jpeg</html>" * 20
        f.tick()
        self.assertFalse(self.frame_exists())

    def test_close_deletes_frame_and_publishes_closed(self):
        f = self.feeder()
        self.stub.state, self.stub.agent = "unlocked", "open"
        f.tick()
        f.close()
        s = self.state()
        self.assertEqual((s["phase"], s["frame"]), ("closed", False))
        self.assertFalse(self.frame_exists())


class StepTests(Base):
    def test_step_file_picked_up_and_cut_at_80(self):
        f = self.feeder()
        r = subprocess.run([sys.executable, "-I", "-u", SCRIPT, "step", "--out", self.out, "x" * 200 + "\nsecond"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.out, "card_step.txt"), encoding="utf-8") as fh:
            self.assertEqual(len(fh.read()), 80)
        self.stub.state, self.stub.agent = "unlocked", "open"
        f.tick()
        self.assertEqual(self.state()["step"], "x" * 80)

    def test_step_newlines_controls_and_query_stripped(self):
        s = bc.clean_step("Opening\r\nsecond\torder \x00\x07 at https://shop.example.com/a/b?token=SECRET#frag now")
        self.assertNotIn("\n", s)
        self.assertNotIn("\x00", s)
        self.assertNotIn("SECRET", s)
        self.assertNotIn("?", s)
        self.assertLessEqual(len(s), 80)
        self.assertEqual(bc.clean_step("a" * 100), "a" * 80)

    def test_step_file_written_by_hand_is_sanitised_on_read(self):
        with open(os.path.join(self.out, "card_step.txt"), "wb") as fh:
            fh.write(("line1\nline2\x1b[31m " + "y" * 200).encode())
        f = self.feeder()
        f.tick()
        st = self.state()["step"]
        self.assertNotIn("\n", st)
        self.assertNotIn("\x1b", st)
        self.assertEqual(len(st), 80)

    def test_step_clear_and_default_comes_back(self):
        f = self.feeder()
        bc.main(["step", "--out", self.out, "Doing a thing"])
        f.tick()
        self.assertEqual(self.state()["step"], "Doing a thing")
        bc.main(["step", "--out", self.out, "--clear"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "card_step.txt")))
        f.tick()
        self.assertEqual(self.state()["step"], "Starting the browser")

    def test_closed_ignores_step_file(self):
        f = self.feeder()
        bc.main(["step", "--out", self.out, "still going"])
        f.close()
        self.assertEqual(self.state()["step"], "Session ended")


class AtomicTests(Base):
    def test_reader_never_sees_partial_state_or_frame(self):
        f = self.feeder()
        self.stub.state, self.stub.agent = "unlocked", "open"
        self.stub.frame = b"\xff\xd8\xff\xe0" + b"Z" * 200000 + b"\xff\xd9"
        f.tick()
        stop = threading.Event()
        bad = []
        reads = [0]

        def reader():
            sp = os.path.join(self.folder, "state.json")
            fp = os.path.join(self.folder, "frame.jpg")
            while not stop.is_set():
                try:
                    with open(sp, "rb") as fh:
                        raw = fh.read()
                    json.loads(raw)
                    reads[0] += 1
                except FileNotFoundError:
                    bad.append("state missing")
                except ValueError:
                    bad.append("partial state")
                except PermissionError:
                    pass          # Windows: writer holds it for an instant; not a partial read
                try:
                    with open(fp, "rb") as fh:
                        raw = fh.read()
                    if len(raw) != len(self.stub.frame):
                        bad.append("partial frame %d" % len(raw))
                except (FileNotFoundError, PermissionError):
                    pass

        ts = [threading.Thread(target=reader) for _ in range(3)]
        for t in ts:
            t.start()
        try:
            for _ in range(60):
                f.tick()
        finally:
            stop.set()
            for t in ts:
                t.join()
        self.assertEqual(bad, [])
        self.assertGreater(reads[0], 30)

    def test_atomic_write_leaves_no_temp_files(self):
        f = self.feeder()
        for _ in range(5):
            f.tick()
        self.assertEqual(sorted(os.listdir(self.folder)), ["state.json"])


class CleanupTests(Base):
    def _mk(self, name, age_h, kind="dir"):
        p = os.path.join(self.static, name)
        os.mkdir(p)
        write_text(os.path.join(p, "state.json"), "{}")
        old = time.time() - age_h * 3600
        os.utime(os.path.join(p, "state.json"), (old, old))
        os.utime(p, (old, old))
        return p

    def test_only_matching_old_names_removed(self):
        old = "bc-" + "a" * 32
        new = "bc-" + "b" * 32
        short = "bc-" + "c" * 31
        upper = "bc-" + "D" * 32
        other = "keepme-" + "a" * 32
        extra = "bc-" + "e" * 32 + "-x"
        paths = {n: self._mk(n, h) for n, h in [(old, 30), (new, 1), (short, 99), (upper, 99), (other, 99), (extra, 99)]}
        plain = os.path.join(self.static, "bc-" + "f" * 32)     # a FILE with a matching name
        write_text(plain, "x")
        os.utime(plain, (time.time() - 99 * 3600,) * 2)
        removed = bc.cleanup_old(self.static)
        self.assertEqual(removed, [old])
        self.assertFalse(os.path.exists(paths[old]))
        for n in (new, short, upper, other, extra):
            self.assertTrue(os.path.exists(paths[n]), n)
        self.assertTrue(os.path.exists(plain))

    def test_symlink_and_its_target_untouched(self):
        target = os.path.join(self.tmp, "precious")
        os.mkdir(target)
        write_text(os.path.join(target, "keep.txt"), "keep")
        link = os.path.join(self.static, "bc-" + "9" * 32)
        made = None
        try:
            os.symlink(target, link, target_is_directory=True)
            made = "symlink"
        except (OSError, NotImplementedError):
            r = subprocess.run(["cmd", "/c", "mklink", "/J", link, target], capture_output=True)
            if r.returncode == 0:
                made = "junction"
        if made is None:
            self.skipTest("neither symlink nor junction could be created here")
        old = time.time() - 99 * 3600
        os.utime(target, (old, old))
        os.utime(os.path.join(target, "keep.txt"), (old, old))
        removed = bc.cleanup_old(self.static)
        self.assertEqual(removed, [])
        self.assertTrue(os.path.exists(os.path.join(target, "keep.txt")))

    def test_live_folder_with_fresh_state_json_is_kept(self):
        p = self._mk("bc-" + "1" * 32, 48)
        os.utime(os.path.join(p, "state.json"))      # feeder just wrote it
        self.assertEqual(bc.cleanup_old(self.static), [])

    def test_stop_command_publishes_closed_and_deletes_frame(self):
        f = self.feeder()
        self.stub.state, self.stub.agent, self.stub.done = "unlocked", "open", 1
        f.tick()
        self.assertTrue(self.frame_exists())
        name = os.path.basename(self.folder)
        r = subprocess.run([sys.executable, "-I", "-u", SCRIPT, "stop", "--name", name, "--static-root", self.static],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        s = self.state()
        self.assertEqual((s["phase"], s["frame"], s["saved"]), ("closed", False, True))
        self.assertFalse(self.frame_exists())
        bad = subprocess.run([sys.executable, "-I", "-u", SCRIPT, "stop", "--name", "..", "--static-root", self.static],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)


class CliRunTests(Base):
    HOST = "desktop-test.example.ts.net"

    def start(self, interval="0.3", extra=()):
        env = dict(os.environ)
        env.pop("CARD_HOST", None)
        p = subprocess.Popen([sys.executable, "-I", "-u", SCRIPT, "run", "--out", self.out, "--title", "Shop", "--port",
                              str(self.stub.port), "--interval", interval, "--host", self.HOST, "--static-root", self.static,
                              "--grace", "0", *extra], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.addCleanup(self.reap, p)
        line = p.stdout.readline()
        return p, line

    @staticmethod
    def reap(p):
        if p.poll() is None:
            p.kill()
        p.wait()
        for st in (p.stdout, p.stderr):
            if st:
                st.close()

    def wait_for(self, folder, pred, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            try:
                with open(os.path.join(folder, "state.json"), "rb") as fh:
                    s = json.loads(fh.read())
                if pred(s):
                    return s
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        self.fail("state never reached the expected value")

    def test_run_end_to_end_prints_one_line_and_exits_0_when_stack_gone(self):
        old = os.path.join(self.static, "bc-" + "a" * 32)
        os.mkdir(old)
        os.utime(old, (time.time() - 30 * 3600,) * 2)
        p, line = self.start()
        info = json.loads(line)
        self.assertEqual(set(info), {"name", "dir", "state", "frame", "block", "open"})
        self.assertRegex(info["name"], r"^bc-[0-9a-f]{32}$")
        self.assertFalse(os.path.exists(old), "old folder cleaned on start")
        folder = os.path.join(self.static, info["name"])
        self.assertEqual(os.path.normcase(os.path.abspath(info["dir"])), os.path.normcase(os.path.abspath(folder)))
        self.assertTrue(os.path.exists(os.path.join(folder, "state.json")), "first state.json written before the line is printed")
        self.assertEqual(info["state"], "https://%s:8446/static/%s/state.json" % (self.HOST, info["name"]))
        self.assertEqual(info["frame"], "https://%s:8446/static/%s/frame.jpg" % (self.HOST, info["name"]))
        self.assertEqual(info["open"], "https://%s:8445/#agentry-guest" % self.HOST)
        self.stub.state, self.stub.agent, self.stub.done = "unlocked", "open", 1
        self.wait_for(folder, lambda s: s["phase"] == "working" and s["frame"] and s["saved"])
        self.assertTrue(os.path.exists(os.path.join(folder, "frame.jpg")))
        self.stub.agent = "locked"
        s = self.wait_for(folder, lambda s: s["phase"] == "needs_you")
        self.assertFalse(s["frame"])
        self.assertFalse(os.path.exists(os.path.join(folder, "frame.jpg")))
        self.stub.stop()      # real shutdown of the listener: the feeder must see it as gone
        self.assertEqual(p.wait(timeout=30), 0)
        s = self.wait_for(folder, lambda s: s["phase"] == "closed")
        self.assertFalse(s["frame"])
        self.assertFalse(os.path.exists(os.path.join(folder, "frame.jpg")))
        out, err = p.communicate()
        self.assertEqual(out, "", "exactly one line on stdout")
        self.assertEqual(err, "")

    def test_block_json_passes_app_trust_rules(self):
        p, line = self.start()
        self.addCleanup(self.reap, p)
        info = json.loads(line)
        block = json.loads(info["block"])
        self.assertLessEqual(len(info["block"]), 2000)
        self.assertNotIn("\n", info["block"])
        self.assertEqual(block["v"], 1)
        self.assertTrue(1 <= len(block["title"]) <= 40)
        self.assertEqual(block["title"], "Shop")
        sre = re.compile(r"^https://%s:8446/static/(bc-[0-9a-f]{32})/state\.json$" % re.escape(self.HOST))
        fre = re.compile(r"^https://%s:8446/static/(bc-[0-9a-f]{32})/frame\.jpg$" % re.escape(self.HOST))
        ms, mf = sre.match(block["state"]), fre.match(block["frame"])
        self.assertTrue(ms and mf)
        self.assertEqual(ms.group(1), mf.group(1))
        for u in (block["state"], block["frame"]):
            self.assertNotRegex(u, r"[?#@]")
            self.assertRegex(u, r"^https://[^/:]+(:8446)?/")      # the app accepts port 443 (left out) or 8446 only
        self.assertRegex(block["open"], r"^https://%s:8445/#agentry-guest$" % re.escape(self.HOST))

    def test_token_never_in_stdout_stderr_or_published_files(self):
        p, line = self.start()
        info = json.loads(line)
        folder = os.path.join(self.static, info["name"])
        self.stub.state, self.stub.agent = "unlocked", "open"
        self.wait_for(folder, lambda s: s["frame"])
        self.stub.agent = "locked"
        self.wait_for(folder, lambda s: s["phase"] == "needs_you")
        self.stub.down = True
        p.wait(timeout=30)
        out, err = p.communicate()
        blob = (line + out + err).encode()
        for root, _d, files in os.walk(self.static):
            for fn in files:
                with open(os.path.join(root, fn), "rb") as fh:
                    blob += fh.read()
        self.assertNotIn(self.stub.token.encode(), blob)
        self.assertNotIn(b"agent.token", blob)

    def test_host_missing_exits_2(self):
        env = dict(os.environ)
        env.pop("CARD_HOST", None)
        env["PATH"] = self.tmp          # no tailscale on PATH
        r = subprocess.run([sys.executable, "-I", "-u", SCRIPT, "run", "--out", self.out, "--title", "t", "--static-root", self.static],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("host", r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(os.listdir(self.static), [])

    def test_card_host_env_is_used(self):
        env = dict(os.environ)
        env["CARD_HOST"] = "Env-Host.example.ts.net."
        env["PATH"] = self.tmp
        p = subprocess.Popen([sys.executable, "-I", "-u", SCRIPT, "run", "--out", self.out, "--title", "t", "--port", str(self.stub.port),
                              "--static-root", self.static, "--interval", "0.3", "--grace", "0"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.addCleanup(self.reap, p)
        info = json.loads(p.stdout.readline())
        self.assertTrue(info["state"].startswith("https://env-host.example.ts.net:8446/static/bc-"))

    def test_waiting_when_stack_not_up_during_first_seconds(self):
        self.stub.down = True
        env = dict(os.environ)
        p = subprocess.Popen([sys.executable, "-I", "-u", SCRIPT, "run", "--out", self.out, "--title", "t", "--port", str(self.stub.port),
                              "--host", self.HOST, "--static-root", self.static, "--interval", "0.2"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.addCleanup(self.reap, p)
        info = json.loads(p.stdout.readline())
        s = self.wait_for(os.path.join(self.static, info["name"]), lambda s: s["phase"] == "waiting")
        time.sleep(1.0)
        self.assertIsNone(p.poll(), "still running inside the 10 s grace")


KEY = "0123456789abcdef" * 2 + "0123"        # 36 lowercase hex, shaped like a pair key (a made-up one)
assert len(KEY) == 36


class PhaseOfTests(unittest.TestCase):
    NEW = [   # (RL phase, legacy phase, mode)
        ("working", "working", "working"),
        ("you", "needs_you", "you"),
        ("needs_unlock", "needs_you", "needs_unlock"),
        ("needs_you", "needs_you", "needs_you"),
        ("waiting", "waiting", "waiting"),
        ("escalating", "needs_you", "escalating"),
    ]

    def test_every_new_stack_phase(self):
        for phase, legacy, mode in self.NEW:
            # whatever else /status says, the phase decides
            for extra in ({}, {"state": "unlocked", "agent": "open"}, {"state": "locked", "agent": "locked", "tier": "guest"},
                          {"tier": "secure", "control": "user", "agent": "open"}):
                st = dict(extra, phase=phase)
                self.assertEqual(bc.phase_of(st), (legacy, mode), (phase, extra))

    def test_every_old_stack_combination_uses_the_three_way_rule(self):
        for state in ("locked", "unlocked", None, 7):
            for agent in ("locked", "open", None):
                st = {} if state is None else {"state": state}
                if agent is not None:
                    st["agent"] = agent
                if state == "unlocked":
                    want = "working" if agent == "open" else "needs_you"
                else:
                    want = "waiting"
                self.assertEqual(bc.phase_of(st), (want, want), st)

    def test_unknown_or_garbage_phase_falls_back_to_the_old_rule(self):
        for bad in (None, "", "closed", "WORKING", "working ", 5, ["working"], {"a": 1}, True):
            st = {"phase": bad, "state": "unlocked", "agent": "open"}
            self.assertEqual(bc.phase_of(st), ("working", "working"), bad)
            self.assertEqual(bc.phase_of({"phase": bad, "state": "locked", "agent": "open"}), ("waiting", "waiting"), bad)

    def test_tier_without_phase_counts_as_a_live_window(self):
        self.assertEqual(bc.phase_of({"tier": "guest", "state": "locked", "agent": "open"}), ("working", "working"))
        self.assertEqual(bc.phase_of({"tier": "secure", "agent": "locked"}), ("needs_you", "needs_you"))
        self.assertEqual(bc.phase_of({"tier": "locked", "state": "unlocked", "agent": "open"}), ("waiting", "waiting"))

    def test_legacy_vocabulary_is_closed(self):
        for phase, legacy, mode in self.NEW:
            self.assertIn(bc.phase_of({"phase": phase})[0], ("waiting", "working", "needs_you"))

    def test_phase_of_does_not_mutate_or_need_anything(self):
        st = {"phase": "you", "tier": "secure", "control": "user"}
        before = dict(st)
        bc.phase_of(st)
        self.assertEqual(st, before)


class FrameAllowedTests(unittest.TestCase):
    def test_table(self):
        T = [   # (status, mode, allowed)
            ({"state": "unlocked", "agent": "open"}, "working", True),                           # old stack
            ({"state": "unlocked", "agent": "locked"}, "needs_you", False),
            ({"state": "locked", "agent": "open"}, "waiting", False),
            ({"state": "locked", "agent": "open"}, "working", False),                            # old stack, not live
            ({"tier": "guest", "state": "locked", "agent": "open", "control": "agent"}, "working", True),
            ({"tier": "secure", "state": "unlocked", "agent": "open", "control": "agent"}, "working", True),
            ({"tier": "guest", "agent": "open", "control": "agent"}, "needs_unlock", True),      # kept while the notice is shown
            ({"tier": "secure", "agent": "open", "control": "agent"}, "needs_you", True),        # the agent asked for a human, still open
            ({"tier": "secure", "state": "unlocked", "agent": "open", "control": "user"}, "you", False),
            ({"tier": "secure", "state": "unlocked", "agent": "open", "control": "user"}, "working", False),
            ({"tier": "guest", "agent": "open", "control": "agent"}, "you", False),
            ({"tier": "guest", "agent": "open", "control": "agent"}, "escalating", False),
            ({"tier": "guest", "agent": "open", "control": "agent"}, "waiting", False),
            ({"tier": "guest", "agent": "locked", "control": "agent"}, "working", False),
            ({"tier": "locked", "state": "unlocked", "agent": "open", "control": "agent"}, "working", False),
            ({"tier": "banana", "state": "unlocked", "agent": "open"}, "working", False),
            ({"tier": 5, "state": "unlocked", "agent": "open"}, "working", False),
            ({"tier": "guest", "agent": "open", "control": None}, "working", False),             # present but not "agent"
            ({"tier": "guest", "agent": "open", "control": "AGENT"}, "working", False),
            ({"tier": "guest", "agent": "open", "control": ""}, "working", False),
            ({"tier": "guest", "agent": "open", "control": ["agent"]}, "working", False),
            ({"tier": "guest", "agent": True, "control": "agent"}, "working", False),
            ({"tier": "guest", "agent": "OPEN", "control": "agent"}, "working", False),
            ({}, "working", False),
        ]
        for st, mode, want in T:
            self.assertEqual(bc.frame_allowed(st, mode), want, (st, mode))


class NewStackFeederTests(Base):
    def go(self, **kw):
        self.stub.state = kw.pop("state", "locked")
        self.stub.agent = kw.pop("agent", "open")
        self.stub.extra = kw
        f = self.feeder()
        f.tick()
        return f

    def test_you_drops_the_frame_even_when_agent_is_open(self):
        f = self.go(tier="secure", state="unlocked", control="agent", phase="working")
        self.assertTrue(self.frame_exists())
        self.assertTrue(self.state()["frame"])
        self.stub.extra = {"tier": "secure", "control": "user", "phase": "you"}      # agent still "open" in /status
        self.assertEqual(self.stub.agent, "open")
        f.tick()
        s = self.state()
        self.assertFalse(self.frame_exists(), "frame file deleted in the same tick")
        self.assertEqual((s["frame"], s["phase"], s["mode"], s["step"]), (False, "needs_you", "you", "You're in control"))
        f.tick()
        f.tick()
        self.assertFalse(self.frame_exists())
        self.stub.extra = {"tier": "secure", "control": "agent", "phase": "working"}  # Hand back
        f.tick()
        self.assertTrue(self.frame_exists())
        self.assertEqual((self.state()["mode"], self.state()["frame"]), ("working", True))

    def test_you_drops_the_frame_even_if_the_stack_forgot_the_phase(self):
        self.go(tier="guest", control="user")             # no phase: old rule would say working, but control says the user
        self.assertFalse(self.frame_exists())
        self.assertFalse(self.state()["frame"])

    def test_control_user_wins_over_a_stale_working_phase(self):
        self.go(tier="guest", control="user", phase="working")
        self.assertFalse(self.frame_exists())

    def test_guest_window_publishes_a_frame(self):
        self.go(tier="guest", control="agent", phase="working", paired=True)
        s = self.state()
        self.assertTrue(self.frame_exists())
        self.assertEqual((s["phase"], s["mode"], s["tier"], s["paired"], s["frame"], s["step"]),
                         ("working", "working", "guest", True, True, "Working in the browser"))

    def test_old_stack_without_control_counts_as_agent(self):
        self.go(state="unlocked")
        s = self.state()
        self.assertTrue(self.frame_exists())
        self.assertEqual((s["mode"], s["tier"], s["paired"], "site_key" in s), ("working", None, False, False))

    def test_garbage_control_never_publishes(self):
        for c in (None, "user", "", 0, "Agent"):
            self.go(tier="guest", control=c, phase="working")
            self.assertFalse(self.frame_exists(), c)

    def test_escalating_and_waiting_drop_the_frame(self):
        f = self.go(tier="guest", control="agent", phase="working")
        self.assertTrue(self.frame_exists())
        self.stub.extra = {"tier": "guest", "control": "agent", "phase": "escalating"}
        f.tick()
        s = self.state()
        self.assertFalse(self.frame_exists())
        self.assertEqual((s["phase"], s["mode"], s["step"]), ("needs_you", "escalating", "Please wait"))
        self.stub.extra = {"tier": "locked", "phase": "waiting"}
        f.tick()
        s = self.state()
        self.assertEqual((s["phase"], s["mode"], s["tier"], s["step"], s["frame"]), ("waiting", "waiting", None, "Starting the browser", False))

    def test_needs_unlock_keeps_the_frame_while_agent_is_open(self):
        self.go(tier="guest", control="agent", phase="needs_unlock", needsUnlock="reddit")
        s = self.state()
        self.assertTrue(self.frame_exists())
        self.assertEqual((s["phase"], s["mode"], s["frame"]), ("needs_you", "needs_unlock", True))

    def test_needs_you_after_agent_ask(self):
        self.go(tier="secure", state="unlocked", control="agent", phase="needs_you")
        s = self.state()
        self.assertEqual((s["phase"], s["mode"], s["step"]), ("needs_you", "needs_you", "Your turn in the browser"))

    def test_tier_and_paired_published_strictly(self):
        for tier, want in (("guest", "guest"), ("secure", "secure"), ("locked", None), ("GUEST", None), ("x", None), (5, None), (None, None)):
            self.go(tier=tier, phase="needs_you", state="unlocked")
            self.assertEqual(self.state()["tier"], want, tier)
        for val, want in ((True, True), (False, False), ("true", False), (1, False), (None, False), ("yes", False)):
            self.go(tier="guest", phase="working", paired=val)
            self.assertIs(self.state()["paired"], want, val)

    def test_closed_publishes_mode_closed_and_drops_site_key(self):
        f = self.go(tier="guest", control="agent", phase="needs_unlock", needsUnlock="reddit")
        self.assertEqual(self.state().get("site_key"), "reddit")
        f.close()
        s = self.state()
        self.assertEqual((s["phase"], s["mode"], s["frame"], s["step"], "site_key" in s), ("closed", "closed", False, "Session ended", False))
        self.assertFalse(self.frame_exists())

    def test_state_keys_are_exactly_the_documented_ones(self):
        self.go(tier="guest", control="agent", phase="needs_unlock", needsUnlock="reddit")
        self.assertEqual(set(self.state()), {"v", "phase", "saved", "step", "site", "updated", "frame", "mode", "tier", "paired", "site_key"})
        self.go(tier="guest", control="agent", phase="working")
        self.assertEqual(set(self.state()), {"v", "phase", "saved", "step", "site", "updated", "frame", "mode", "tier", "paired"})


class SiteKeyTests(Base):
    def test_clean_site_key_table(self):
        good = ["reddit", "a", "z" * 24, "appstoreconnect", "x"]
        bad = ["red.dit", "Reddit", "REDDIT", "z" * 25, "", " reddit", "reddit ", "reddit\n", "\nreddit", "red-dit", "red_dit", "r3ddit",
               "reddit.com", "../x", "r\u00e9ddit", "reddit\x00", None, 5, True, 1.5, ["reddit"], {"k": "reddit"}, b"reddit"]
        for g in good:
            self.assertEqual(bc.clean_site_key(g), g)
        for b in bad:
            self.assertIsNone(bc.clean_site_key(b), repr(b))

    def test_site_key_only_in_needs_unlock_and_only_when_valid(self):
        def run(**kw):
            self.stub.state, self.stub.agent = "unlocked", "open"
            self.stub.extra = dict(tier="guest", control="agent", **kw)
            f = self.feeder()
            f.tick()
            return self.state()
        s = run(phase="needs_unlock", needsUnlock="reddit")
        self.assertEqual(s["site_key"], "reddit")
        for bad in ("red.dit", "Reddit", "z" * 25, 5, None, ["reddit"], "", "reddit\n"):
            s = run(phase="needs_unlock", needsUnlock=bad)
            self.assertNotIn("site_key", s, repr(bad))
            self.assertEqual(s["mode"], "needs_unlock")
        for ph in ("working", "you", "needs_you", "escalating", "waiting"):
            s = run(phase=ph, needsUnlock="reddit")
            self.assertNotIn("site_key", s, ph)
        s = run(needsUnlock="reddit")                      # no phase at all: old rule, never needs_unlock
        self.assertNotIn("site_key", s)

    def test_site_key_does_not_stick_after_the_ask_is_dismissed(self):
        self.stub.state, self.stub.agent = "unlocked", "open"
        self.stub.extra = {"tier": "guest", "phase": "needs_unlock", "needsUnlock": "ebay"}
        f = self.feeder()
        f.tick()
        self.assertEqual(self.state()["site_key"], "ebay")
        self.stub.extra = {"tier": "guest", "phase": "working", "needsUnlock": None}
        f.tick()
        self.assertNotIn("site_key", self.state())


class StepOverrideTests(Base):
    def tick_with(self, extra, state="unlocked", agent="open"):
        self.stub.state, self.stub.agent, self.stub.extra = state, agent, extra
        f = self.feeder()
        f.tick()
        return self.state()

    def test_default_texts(self):
        self.assertEqual(bc.DEFAULT_STEP["you"], "You're in control")
        self.assertEqual(bc.DEFAULT_STEP["needs_unlock"], "Not available in this window")
        self.assertEqual(bc.DEFAULT_STEP["escalating"], "Please wait")
        self.assertEqual(bc.DEFAULT_STEP["waiting"], "Starting the browser")
        self.assertEqual(bc.DEFAULT_STEP["working"], "Working in the browser")
        self.assertEqual(bc.DEFAULT_STEP["needs_you"], "Your turn in the browser")
        self.assertEqual(bc.DEFAULT_STEP["closed"], "Session ended")

    def test_override_ignored_in_you_and_needs_unlock(self):
        bc.main(["step", "--out", self.out, "Tap Sign in below"])
        s = self.tick_with({"tier": "secure", "control": "user", "phase": "you"})
        self.assertEqual(s["step"], "You're in control")
        s = self.tick_with({"tier": "guest", "control": "agent", "phase": "needs_unlock", "needsUnlock": "reddit"})
        self.assertEqual(s["step"], "Not available in this window")

    def test_override_still_applies_elsewhere(self):
        bc.main(["step", "--out", self.out, "Reading the page"])
        for extra, state, agent in (({"tier": "guest", "control": "agent", "phase": "working"}, "unlocked", "open"),
                                    ({"tier": "secure", "control": "agent", "phase": "needs_you"}, "unlocked", "open"),
                                    ({}, "unlocked", "open"),                      # old stack
                                    ({}, "unlocked", "locked"),                    # old stack, needs_you
                                    ({}, "locked", "locked")):                     # old stack, waiting
            s = self.tick_with(extra, state, agent)
            self.assertEqual(s["step"], "Reading the page", (extra, state, agent))

    def test_override_comes_back_after_you(self):
        self.stub.state, self.stub.agent = "unlocked", "open"
        self.stub.extra = {"tier": "guest", "control": "user", "phase": "you"}
        f = self.feeder()
        bc.main(["step", "--out", self.out, "Booking it"])
        f.tick()
        self.assertEqual(self.state()["step"], "You're in control")
        self.stub.extra = {"tier": "guest", "control": "agent", "phase": "working"}
        f.tick()
        self.assertEqual(self.state()["step"], "Booking it")

    def test_closed_ignores_override_in_every_mode(self):
        bc.main(["step", "--out", self.out, "still going"])
        f = self.feeder()
        self.stub.state, self.stub.agent, self.stub.extra = "unlocked", "open", {"tier": "guest", "phase": "needs_unlock", "needsUnlock": "x"}
        f.tick()
        f.close()
        self.assertEqual(self.state()["step"], "Session ended")


class CardBaseTests(unittest.TestCase):
    def test_port_443_is_left_out_and_others_are_kept(self):
        name = "bc-" + "0" * 32
        self.assertEqual(bc.card_base("h.example.ts.net", name, 443), "https://h.example.ts.net/static/" + name)
        self.assertEqual(bc.card_base("h.example.ts.net", name, 8446), "https://h.example.ts.net:8446/static/" + name)
        block = json.loads(bc.build_block("t", "h.example.ts.net", name, 8445, card_port=8446))
        self.assertEqual(block["state"], "https://h.example.ts.net:8446/static/%s/state.json" % name)
        self.assertEqual(block["frame"], "https://h.example.ts.net:8446/static/%s/frame.jpg" % name)


class PairLinkShapeTests(unittest.TestCase):
    HOST = "desktop-test.example.ts.net"

    def link(self, host=None, port=8445, key=KEY, frag="agentry-guest", scheme="https", path="/", query=None):
        q = ("?k=" + key) if query is None else query
        return "%s://%s:%d%s%s#%s" % (scheme, host or self.HOST, port, path, q, frag)

    def read(self, content, host=None, port=8445):
        d = tempfile.mkdtemp(prefix="bcpair-")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "pair.txt")
        with open(p, "wb") as fh:
            fh.write(content if isinstance(content, bytes) else content.encode("utf-8"))
        return bc.read_pair_link(p, host or self.HOST, port)

    def test_valid_shapes(self):
        for frag in ("agentry-guest", "agentry-browser"):
            l = self.link(frag=frag)
            self.assertEqual(self.read(l), l)
            self.assertEqual(self.read(l + "\n"), l)
            self.assertEqual(self.read(l + "\r\n"), l)
            self.assertEqual(self.read("  " + l + " \n"), l)
        self.assertEqual(self.read(self.link(port=9000), port=9000), self.link(port=9000))

    def test_rejected_shapes(self):
        L = self.link()
        bad = {
            "wrong host": self.link(host="evil.example.ts.net"),
            "host suffix": self.link(host=self.HOST + ".evil.io"),
            "host prefix": self.link(host="x." + self.HOST),
            "host uppercase": self.link(host=self.HOST.upper()),
            "wrong port": self.link(port=8446),
            "no port": L.replace(":8445", ""),
            "missing key": self.link(query=""),
            "empty key": self.link(query="?k="),
            "short key": self.link(key=KEY[:-1]),
            "long key": self.link(key=KEY + "0"),
            "uppercase hex": self.link(key=KEY.upper()),
            "mixed hex": self.link(key=KEY[:-1] + "A"),
            "non hex": self.link(key=KEY[:-1] + "g"),
            "http": self.link(scheme="http"),
            "extra query after": L.replace("#", "&x=1#"),
            "extra query before": self.link(query="?x=1&k=" + KEY),
            "wrong query name": self.link(query="?key=" + KEY),
            "userinfo": L.replace("https://", "https://user:pw@"),
            "userinfo at host": L.replace("https://", "https://" + self.HOST + "@"),
            "extra path": self.link(path="/a/"),
            "path after": self.link(path="/unlock"),
            "unlock query": self.link(query="?u=" + KEY),
            "no fragment": L.split("#")[0],
            "wrong fragment": self.link(frag="agentry-other"),
            "fragment suffix": self.link(frag="agentry-guest2"),
            "fragment extra": L + "#x",
            "empty fragment": L.split("#")[0] + "#",
            "trailing junk": L + " x",
            "two lines": L + "\n" + L,
            "leading junk": "x" + L,
            "empty": "",
            "whitespace": " \n ",
            "non ascii": L + "\u00e9",
            "nul": L + "\x00",
            "oversize": L + " " * 600,
        }
        for why, content in bad.items():
            self.assertIsNone(self.read(content), why)

    def test_unreadable_inputs(self):
        self.assertIsNone(bc.read_pair_link(os.path.join(tempfile.gettempdir(), "bc-no-such-file-" + secrets.token_hex(8)), self.HOST, 8445))
        self.assertIsNone(self.read(b"\xff\xfe" + self.link().encode()))
        d = tempfile.mkdtemp(prefix="bcpair-")
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(bc.read_pair_link(d, self.HOST, 8445))        # a directory

    def test_keyless_open(self):
        self.assertEqual(bc.keyless_open(self.link(frag="agentry-guest"), self.HOST, 8445), "https://%s:8445/#agentry-guest" % self.HOST)
        self.assertEqual(bc.keyless_open(self.link(frag="agentry-browser"), self.HOST, 8445), "https://%s:8445/#agentry-browser" % self.HOST)


class PairFileCliTests(Base):
    """Borrows CliRunTests' helpers (no inheritance: its tests would run twice)."""
    HOST = CliRunTests.HOST
    start = CliRunTests.start
    reap = staticmethod(CliRunTests.reap)
    wait_for = CliRunTests.wait_for

    def pair_file(self, content):
        p = os.path.join(self.tmp, "pair.txt")
        with open(p, "w", newline="") as fh:
            fh.write(content)
        return p

    def good(self, frag="agentry-guest"):
        return "https://%s:8445/?k=%s#%s" % (self.HOST, KEY, frag)

    def test_bad_pair_file_exits_2_prints_nothing_and_creates_no_folder(self):
        cases = ["https://other.example.ts.net:8445/?k=%s#agentry-guest" % KEY,
                 "https://%s:8446/?k=%s#agentry-guest" % (self.HOST, KEY),
                 "https://%s:8445/#agentry-guest" % self.HOST,
                 "https://%s:8445/?k=%s#agentry-guest" % (self.HOST, KEY.upper()),
                 "http://%s:8445/?k=%s#agentry-guest" % (self.HOST, KEY),
                 "https://%s:8445/?k=%s&x=1#agentry-guest" % (self.HOST, KEY),
                 "https://u@%s:8445/?k=%s#agentry-guest" % (self.HOST, KEY)]
        for c in cases:
            r = subprocess.run([sys.executable, "-I", "-u", SCRIPT, "run", "--out", self.out, "--title", "t", "--host", self.HOST,
                                "--static-root", self.static, "--port", str(self.stub.port), "--pair-file", self.pair_file(c)],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 2, c)
            self.assertEqual(r.stdout, "")
            self.assertIn("pair-file", r.stderr)
            self.assertNotIn(KEY, r.stderr + r.stdout)
            self.assertNotIn(KEY.upper(), r.stderr + r.stdout)
            self.assertEqual(os.listdir(self.static), [], "validated before any folder is made")

    def test_missing_pair_file_exits_2(self):
        r = subprocess.run([sys.executable, "-I", "-u", SCRIPT, "run", "--out", self.out, "--title", "t", "--host", self.HOST,
                            "--static-root", self.static, "--pair-file", os.path.join(self.tmp, "nope.txt")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertEqual(os.listdir(self.static), [])

    def test_good_pair_file_key_only_inside_the_block_line(self):
        for frag in ("agentry-guest", "agentry-browser"):
            link = self.good(frag)
            p, line = self.start(extra=("--pair-file", self.pair_file(link + "\n")))
            info = json.loads(line)
            block = json.loads(info["block"])
            folder = os.path.join(self.static, info["name"])
            self.assertEqual(block["open"], link)
            self.assertEqual(info["open"], "https://%s:8445/#%s" % (self.HOST, frag), "top-level open stays keyless")
            self.assertEqual(set(info), {"name", "dir", "state", "frame", "block", "open"})
            self.assertEqual(line.count(KEY), 1, "the key appears once on the whole stdout line, inside block")
            self.assertEqual(info["block"].count(KEY), 1)
            self.assertLessEqual(len(info["block"]), 2000)
            self.assertNotIn("\n", info["block"])
            self.assertRegex(block["open"], r"^https://%s:8445/\?k=[0-9a-f]{36}#agentry-(guest|browser)$" % re.escape(self.HOST))
            self.assertEqual(block["state"], info["state"])
            # drive it through several phases, then end it
            self.stub.state, self.stub.agent = "unlocked", "open"
            self.stub.extra = {"tier": "guest", "control": "agent", "phase": "needs_unlock", "needsUnlock": "reddit", "paired": True}
            self.wait_for(folder, lambda s: s.get("site_key") == "reddit" and s["frame"])
            self.stub.extra = {"tier": "guest", "control": "user", "phase": "you", "paired": True}
            s = self.wait_for(folder, lambda s: s["mode"] == "you")
            self.assertEqual((s["frame"], s["step"], s["phase"]), (False, "You're in control", "needs_you"))
            self.assertFalse(os.path.exists(os.path.join(folder, "frame.jpg")))
            self.stub.down = True
            self.assertEqual(p.wait(timeout=30), 0)
            self.stub.down = False
            out, err = p.communicate()
            self.assertEqual(out, "", "exactly one line on stdout")
            self.assertEqual(err, "")
            blob = (out + err).encode()
            for root, _d, files in os.walk(self.static):
                for fn in files:
                    with open(os.path.join(root, fn), "rb") as fh:
                        blob += fh.read()
            self.assertNotIn(KEY.encode(), blob, "key in a log, stderr or a published file")
            self.assertNotIn(self.stub.token.encode(), blob + line.encode())
            self.assertEqual(self.wait_for(folder, lambda s: s["phase"] == "closed")["mode"], "closed")

    def test_pair_file_is_read_once_and_left_alone(self):
        pf = self.pair_file(self.good())
        p, line = self.start(extra=("--pair-file", pf))
        os.remove(pf)                       # gone after the first read: the feeder must not need it again
        folder = os.path.join(self.static, json.loads(line)["name"])
        self.stub.state, self.stub.agent = "unlocked", "open"
        self.wait_for(folder, lambda s: s["mode"] == "working")
        self.assertIsNone(p.poll())

    def test_without_pair_file_open_has_no_key(self):
        p, line = self.start()
        info = json.loads(line)
        self.assertNotIn("k=", line)
        self.assertEqual(json.loads(info["block"])["open"], "https://%s:8445/#agentry-guest" % self.HOST)

    def test_cmd_run_closes_card_on_unexpected_tick_exception(self):
        import argparse
        import io
        from contextlib import redirect_stdout
        self.stub.state, self.stub.agent = "unlocked", "open"
        orig_tick = bc.Feeder.tick
        calls = [0]

        def boom_on_second(feeder_self):
            calls[0] += 1
            if calls[0] == 1:
                return orig_tick(feeder_self)
            raise RuntimeError("unexpected tick failure")

        buf = io.StringIO()
        args = argparse.Namespace(out=self.out, title="t", port=self.stub.port, interval=0.05,
                                  host=self.HOST, static_root=self.static, open_port=8445, card_port=8446,
                                  pair_file=None, grace=0.0)
        bc.Feeder.tick = boom_on_second
        try:
            with redirect_stdout(buf):
                with self.assertRaises(RuntimeError):
                    bc.cmd_run(args)
        finally:
            bc.Feeder.tick = orig_tick
        info = json.loads(buf.getvalue().strip())
        folder = os.path.join(self.static, info["name"])
        with open(os.path.join(folder, "state.json"), "rb") as fh:
            st = json.loads(fh.read())
        self.assertEqual((st["phase"], st["mode"], st["frame"]), ("closed", "closed", False))
        self.assertFalse(os.path.exists(os.path.join(folder, "frame.jpg")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
