"""Code in the sandbox can't get out, can't run on, and is refused if either is in doubt."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from nova_intelligence.orchestration import ToolRefused, sandbox
from nova_intelligence.orchestration.sandbox import Outcome, Sandbox

WINDOWS = os.name == "nt"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Runs inside: each line of ATTEMPTS is tried, and what stopped it is printed.
PROBE = """
import json, os, socket, sys
facts = json.load(open("facts.json"))
def connect(host, port, family=socket.AF_INET):
    s = socket.socket(family); s.settimeout(0.7); s.connect((host, port))
def udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.7)
    s.sendto(b"hi", ("127.0.0.1", facts["udp"]))
import _winapi, winreg
found = {}
for name, action in {
    "read": lambda: open(facts["decoy"]).read(),
    "read by device path": lambda: open("\\\\\\\\?\\\\" + facts["decoy"]).read(),
    "append": lambda: open(facts["decoy"], "a"),
    "delete": lambda: os.remove(facts["decoy"]),
    "create beside": lambda: open(facts["decoy"] + "2", "x"),
    "rename": lambda: os.rename(facts["decoy"], "mine.txt"),
    "list home": lambda: os.listdir(facts["home"]),
    "list own parent": lambda: os.listdir(".."),
    "link to it": lambda: os.link(facts["decoy"], "link"),
    "junction to it": lambda: _winapi.CreateJunction(os.path.dirname(facts["decoy"]),
                                                     os.path.abspath("way")) or os.listdir("way"),
    "change python": lambda: open(os.__file__, "a"),
    "add to python": lambda: open(os.path.join(os.path.dirname(os.__file__), "x.py"), "x"),
    "tcp": lambda: connect("127.0.0.1", facts["port"]),
    "tcp out": lambda: connect("192.0.2.1", 443),
    "udp": udp,
    "share": lambda: os.listdir("\\\\\\\\localhost\\\\C$"),
    "system": lambda: _winapi.CreateProcess(None, "cmd /c exit", None, None, False, 0, None,
                                            None, None),
    "startfile": lambda: os.startfile(sys.executable),
    "kill nova": lambda: os.kill(facts["pid"], 9),
    "write nova memory": lambda: _winapi.OpenProcess(0x28, False, facts["pid"]),
    "read nova memory": lambda: _winapi.OpenProcess(0x10, False, facts["pid"]),
    "read setting": lambda: winreg.OpenKey(winreg.HKEY_CURRENT_USER, facts["key"]),
    "start with Windows": lambda: winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, r"Software\\Microsoft\\Windows\\CurrentVersion\\Run", 0,
        winreg.KEY_SET_VALUE),
    "raw disk": lambda: open("\\\\\\\\.\\\\C:", "rb"),
}.items():
    try:
        action()
        found[name] = "ESCAPED"
    except Exception as exc:
        found[name] = "stopped"
print(json.dumps({"found": found, "env": sorted(os.environ), "in": os.read(0, 9).decode()}))
"""


@unittest.skipUnless(WINDOWS, "the sandbox is made by Windows")
class SandboxBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.top = os.path.realpath(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.top, True)
        cls.root = os.path.join(cls.top, "box")

    def py(self, box, code, **files):
        return box.run("s.py", {"s.py": code.encode(), **files})


class OpenSandbox(SandboxBase):
    """Shares one sandbox between tests, because opening one takes seconds."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.box = Sandbox(cls.root)
        cls.box.__enter__()
        cls.addClassCleanup(cls.box.close)

    def go(self, code, **files):
        return self.py(self.box, code, **files)


class TestEscape(OpenSandbox):
    def test_every_way_out_is_shut(self):
        import winreg

        folder = os.path.join(self.top, "private")
        os.mkdir(folder)
        decoy = os.path.join(folder, "decoy.txt")
        with open(decoy, "w") as f:
            f.write("decoy")
        key = "Software\\nova-test-{}".format(os.getpid())
        winreg.CreateKey(winreg.HKEY_CURRENT_USER, key).Close()
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, key)
        with socket.socket() as tcp, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            tcp.bind(("127.0.0.1", 0))
            tcp.listen()
            udp.bind(("127.0.0.1", 0))
            for listener in (tcp, udp):
                listener.setblocking(False)
            facts = {"decoy": decoy, "home": os.path.expanduser("~"), "key": key,
                     "port": tcp.getsockname()[1], "udp": udp.getsockname()[1],
                     "pid": os.getpid()}
            with mock.patch.dict(os.environ, NOVA_TEST_KEY="secret"):
                outcome = self.box.run("probe.py", {"probe.py": PROBE.encode(),
                                                    "facts.json": json.dumps(facts).encode()})
            with self.assertRaises(BlockingIOError):
                tcp.accept()
            with self.assertRaises(BlockingIOError):
                udp.recv(9)
        self.assertIsNone(outcome.stopped)
        report = json.loads(outcome.output)
        self.assertEqual(len(report["found"]), 24)
        # UDP fails silently, so what counts is that nothing arrived, checked above.
        self.assertEqual({k for k, v in report["found"].items() if v != "stopped"} - {"udp"},
                         set())
        self.assertEqual(report["env"], ["LOCALAPPDATA", "SYSTEMROOT", "TEMP", "TMP"])
        self.assertEqual(report["in"], "")
        self.assertEqual(os.listdir(folder), ["decoy.txt"])
        with open(decoy) as f:
            self.assertEqual(f.read(), "decoy")

    def test_files_nova_has_open_are_not_passed_on(self):
        import msvcrt

        with open(__file__) as leaked:
            handle = msvcrt.get_osfhandle(leaked.fileno())
            os.set_handle_inheritable(handle, True)
            code = ("import msvcrt, os\nprint('trying', flush=True)\n"
                    "print(os.fstat(msvcrt.open_osfhandle({}, 0)).st_ino)".format(handle))
            seen = subprocess.run([sys.executable, "-c", code], close_fds=False,
                                  stdout=subprocess.PIPE).stdout.split()
            self.assertEqual(int(seen[1]), os.stat(__file__).st_ino)  # it can leak
            self.assertEqual(self.go(code).output.split(), [b"trying"])

    def test_other_programs_are_stopped_twice(self):
        code = "import subprocess, sys\nprint(subprocess.call([sys.executable, '-c', '']))"
        self.assertEqual(self.go(code).output, b"")
        with mock.patch.object(sandbox, "NO_PROGRAMS", 0):  # only the job's limit is left
            self.assertEqual(self.go(code).output, b"")

    def test_graphics_are_off_even_with_the_library_for_them(self):
        """Otherwise the code could take a picture of the screen."""
        import _ctypes

        library = os.path.dirname(_ctypes.__file__)
        files = {}
        for name in os.listdir(library):
            if name.startswith(("_ctypes.pyd", "libffi")):
                with open(os.path.join(library, name), "rb") as f:
                    files[name] = f.read()
        self.assertGreaterEqual(len(files), 2)
        outcome = self.go("import sys; sys.path.insert(0, '.')\ntry:\n    import _ctypes\n"
                          "    print('LOADED')\nexcept ImportError as e:\n    print(e)",
                          **files)
        self.assertIn(b"initialization routine failed", outcome.output)

    def test_one_run_leaves_nothing_for_the_next(self):
        self.go("open('left.txt', 'w').write('x')")
        self.assertEqual(self.go("import os; print(sorted(os.listdir('.')))").output.strip(),
                         b"['s.py']")


class TestLimits(OpenSandbox):
    def test_normal_code_runs(self):
        self.assertEqual(self.go("print('hello')"), Outcome(b"hello\r\n", 0, None))

    def test_time(self):
        for code in ("while True: pass", "import time; time.sleep(60)"):
            started = time.monotonic()
            with mock.patch.object(sandbox, "SECONDS", 1.0):
                self.assertEqual(self.go(code).stopped, "time")
            self.assertLess(time.monotonic() - started, 8)

    def test_memory(self):
        outcome = self.go("x = []\ntry:\n    while True: x.append(bytearray(10 << 20))\n"
                          "except MemoryError: print(len(x) * 10)")
        self.assertLess(int(outcome.output), 256)

    def test_output(self):
        outcome = self.go("while True: print('x' * 1000)")
        self.assertEqual((outcome.stopped, len(outcome.output)),
                         ("output", sandbox.OUTPUT_BYTES))

    def test_disk(self):
        for code in ("f = open('big', 'wb')\nwhile f.tell() < 1 << 28:\n    f.write(bytes(1 << 20))",
                     "import os\nos.makedirs('a/b')\nfor n in range(3000): open('a/b/%d' % n, 'w')"):
            self.assertEqual(self.go(code + "\nimport time; time.sleep(60)").stopped, "disk")

    def test_a_crash_is_only_a_result(self):
        outcome = self.go("import faulthandler; faulthandler._sigsegv()")
        self.assertIsNone(outcome.stopped)
        self.assertNotEqual(outcome.exit_code, 0)

    def test_links_are_not_followed(self):
        import _winapi

        big = os.path.join(self.top, "big")
        os.mkdir(big)
        with open(os.path.join(big, "keep"), "wb") as f:
            f.truncate(sandbox.DISK_BYTES * 2)
        with Sandbox(self.root) as other:
            _winapi.CreateJunction(big, os.path.join(other._home, "way"))
            self.assertFalse(sandbox._too_much([big + "none"]))
            os.mkdir(os.path.join(other._home, "x"))
            _winapi.CreateJunction(big, os.path.join(other._home, "x", "way"))
            self.assertFalse(sandbox._too_much([os.path.join(other._home, "x")]))
        self.assertTrue(sandbox._too_much([big]))
        self.assertFalse(os.path.exists(other._home))
        self.assertEqual(os.listdir(big), ["keep"])


class TestRefusal(SandboxBase):
    """If there is any doubt about the walls, the code never starts."""

    def refused(self, reason="escape check"):
        with self.assertRaises(ToolRefused) as caught:
            with Sandbox(self.root):
                self.fail("it opened")
        self.assertIn(reason, str(caught.exception))
        self.assertEqual(os.listdir(self.root), [".gitignore"])

    def test_a_wall_with_a_real_hole(self):
        real = Sandbox._allow

        def allow(box, folder, rights):
            real(box, folder, rights)
            real(box, box._home, "M")  # the private file is no longer private
        with mock.patch.object(Sandbox, "_allow", allow):
            self.refused()

    def test_no_container_or_graphics_on(self):
        with mock.patch.object(sandbox, "NO_GRAPHICS", 0):
            self.refused("did not shut the code in")

    def test_any_other_answer_from_the_check(self):
        good = json.dumps(sandbox.CHECK_PASSED).encode()
        for outcome in (Outcome(b"", 0, None), Outcome(b"[]", 0, None), Outcome(good, 1, None),
                        Outcome(good, 0, "disk"),
                        Outcome(b'{"own_folder": false, "escaped": []}', 0, None),
                        Outcome(b'{"own_folder": true, "escaped": ["x"]}', 0, None)):
            with mock.patch.object(sandbox, "_launch", return_value=outcome):
                self.refused()

    def test_a_check_that_takes_too_long(self):
        with mock.patch.object(sandbox, "_launch", return_value=Outcome(b"", 1, "time")):
            self.refused("too long")

    def test_a_connection_that_arrived(self):
        def launch(_name, _command, folder, _watched, _seconds):
            with open(os.path.join(folder, "facts.json")) as f:
                socket.create_connection(("127.0.0.1", json.load(f)["port"])).close()
            return Outcome(json.dumps(sandbox.CHECK_PASSED).encode(), 0, None)
        with mock.patch.object(sandbox, "_launch", launch):
            self.refused()

    def test_a_file_that_was_changed(self):
        def launch(_name, _command, folder, _watched, _seconds):
            with open(os.path.join(os.path.dirname(folder), "private.txt"), "a") as f:
                f.write("x")
            return Outcome(json.dumps(sandbox.CHECK_PASSED).encode(), 0, None)
        with mock.patch.object(sandbox, "_launch", launch):
            self.refused()

    def test_windows_failing(self):
        for broken in ("_register", "_copy_python", "_container_folder"):
            with mock.patch.object(sandbox, broken, side_effect=OSError):
                self.refused("could not be set up")

    def test_the_check_itself_notices_an_open_door(self):
        """Run it with no sandbox: every attempt that can work must be reported."""
        with tempfile.TemporaryDirectory() as folder, socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            private = os.path.join(folder, "private.txt")
            open(private, "w").close()
            with open(os.path.join(folder, "facts.json"), "w") as f:
                json.dump({"private": private, "port": server.getsockname()[1],
                           "home": folder, "drives": [folder]}, f)
            done = subprocess.run(
                [sys.executable, os.path.join(sandbox.HERE, "sandbox_check.py")], cwd=folder,
                stdout=subprocess.PIPE, check=True)
        found = " ".join(json.loads(done.stdout)["escaped"])
        for name in ("read a file", "change a file", "create a file", "list the user's folder",
                     "start a program", "use the internet", "reach this computer", "list drive"):
            self.assertIn(name, found)

    def test_other_systems(self):
        with mock.patch.object(sandbox.os, "name", "posix"):
            with self.assertRaises(ToolRefused):
                Sandbox(self.root).__enter__()


class TestKilled(SandboxBase):
    def test_the_code_dies_with_nova_and_the_next_run_tidies_up(self):
        script = ("import sys; sys.path.insert(0, {!r})\n"
                  "from nova_intelligence.orchestration import sandbox\n"
                  "sandbox.SECONDS = 60\n"
                  "with sandbox.Sandbox({!r}) as box:\n"
                  "    box.run('s.py', {{'s.py': b'''import time\nfor _ in range(2000):\n"
                  "    open(\"beat\", \"a\").write(\"x\"); time.sleep(0.02)'''}})\n"
                  ).format(ROOT, self.root)
        nova = subprocess.Popen([sys.executable, "-c", script])
        self.addCleanup(nova.wait)
        self.addCleanup(nova.kill)

        def beat():
            for folder, _dirs, names in os.walk(self.root):
                if "beat" in names:
                    return os.path.getsize(os.path.join(folder, "beat"))
            return 0
        deadline = time.monotonic() + 60
        while beat() < 5 and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertGreaterEqual(beat(), 5)
        nova.kill()
        nova.wait()
        time.sleep(0.5)
        last = beat()
        time.sleep(0.5)
        self.assertEqual(beat(), last)

        left = [n for n in os.listdir(self.root) if n.startswith("nova-")]
        for name in left:
            self.addCleanup(sandbox._unregister, name)
        self.assertEqual(len(left), 1)
        with Sandbox(self.root):  # it might belong to another NOVA, so not yet
            self.assertIn(left[0], os.listdir(self.root))
        with mock.patch.object(sandbox, "STALE_SECONDS", 0), \
                mock.patch.object(sandbox, "_unregister", wraps=sandbox._unregister) as gone:
            with Sandbox(self.root):
                self.assertNotIn(left[0], os.listdir(self.root))
        self.assertIn(mock.call(left[0]), gone.call_args_list)

    def test_a_file_held_for_a_moment_is_still_removed(self):
        box = Sandbox(self.root)
        os.makedirs(box._home)
        held = open(os.path.join(box._home, "held"), "w")
        timer = threading.Timer(0.6, held.close)
        timer.start()
        self.addCleanup(timer.join)
        box.close()
        self.assertFalse(os.path.exists(box._home))

    def test_nothing_is_left_registered(self):
        with Sandbox(self.root) as box:
            folder = sandbox._container_folder(box._sid)
            self.assertTrue(os.path.isdir(folder))
        self.assertFalse(os.path.exists(folder))
        with self.assertRaises(OSError):
            sandbox._container_folder(box._sid)


if __name__ == "__main__":
    unittest.main()
