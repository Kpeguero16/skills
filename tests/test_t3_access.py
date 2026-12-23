import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.t3_access import probe


SERVER = """
import socket, sys, time
from pathlib import Path
if 'serve' in sys.argv:
    time.sleep(0.3)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', int(sys.argv[sys.argv.index('--port') + 1])))
        listener.listen()
        connection, _ = listener.accept()
        Path('connected').touch()
        connection.close()
        time.sleep(30)
"""


OWNER = "ServerAlreadyRunningError: A T3 Code server already owns this server."
LOCK = "server-owner.sqlite is the ownership lock"


def fail_once(project="a", code=78, message=f"{OWNER} {LOCK}"):
    return SERVER + f"""
elif 'add' in sys.argv and Path(sys.argv[3]).name == {project!r} and not Path('attempt').exists():
    Path('attempt').touch()
    print({message!r})
    sys.exit({code})
elif 'list' in sys.argv:
    print('[]')
elif 'show' in sys.argv:
    sys.exit(1)
"""


class AccessTest(unittest.TestCase):
    def test_first_add_recovers_when_listener_precedes_cli_readiness(self):
        self.assertEqual(probe([sys.executable, "-c", fail_once()]),
                         ["a added", "b added", "a empty", "b empty", "a empty", "b empty",
                          "missing thread show exit 1"])

    def test_first_add_requires_exit_78_and_both_ownership_markers_to_retry(self):
        for fake in (fail_once(code=1), fail_once(message=OWNER), fail_once(message=LOCK)):
            with self.subTest(cli=fake):
                self.assertEqual(probe([sys.executable, "-c", fake]), ["a add failed"])

    def test_second_add_never_retries_ownership_error(self):
        self.assertEqual(probe([sys.executable, "-c", fail_once(project="b")]),
                         ["a added", "b add failed"])

    def test_first_add_stops_when_retry_would_exceed_deadline(self):
        run = subprocess.run
        with patch("scripts.t3_access.time", wraps=time) as clock:
            def slow_add(*args, **kwargs):
                result = run(*args, **kwargs)
                clock.monotonic.return_value = time.monotonic() + 19.99
                return result

            with patch("subprocess.run", side_effect=slow_add):
                self.assertEqual(probe([sys.executable, "-c", fail_once()]), ["a add failed"])

    def test_failed_server_does_not_expose_client_output_or_inherit_credentials(self):
        with TemporaryDirectory() as directory:
            cli = Path(directory) / "fake.py"
            cli.write_text("""
import os, sys
from pathlib import Path
print('sensitive', file=sys.stderr)
if 'T3_ACCESS_SECRET' not in os.environ and Path.home().samefile(Path.cwd()):
    Path(__file__).with_suffix('.ok').touch()
sys.exit(1)
""")
            with patch.dict("os.environ", T3_ACCESS_SECRET="secret"):
                self.assertEqual(probe([sys.executable, str(cli)]), ["server failed"])
            self.assertTrue(cli.with_suffix(".ok").exists())

    def test_unreachable_server_times_out_without_adding_projects(self):
        fake = """
import sys, time
if 'serve' in sys.argv:
    time.sleep(30)
"""
        self.assertEqual(probe([sys.executable, "-c", fake], startup_timeout=0.3),
                         ["server readiness timed out"])

    def test_script_reports_failed_server_with_nonzero_exit(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "t3_access.py"
        result = subprocess.run([sys.executable, script, sys.executable],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.stdout, "server failed\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.returncode, 1)

    def test_waits_for_listener_before_adding_projects_and_reconnecting(self):
        fake = SERVER + """
elif 'add' in sys.argv and not Path('connected').exists():
    sys.exit(1)
elif 'list' in sys.argv:
    print('[]')
elif 'show' in sys.argv:
    sys.exit(1)
"""
        self.assertEqual(probe([sys.executable, "-c", fake]),
                         ["a added", "b added", "a empty", "b empty", "a empty", "b empty",
                          "missing thread show exit 1"])

    def test_invalid_listing_stops_before_more_reads(self):
        fake = SERVER + """
elif 'list' in sys.argv:
    print('sensitive')
"""
        self.assertEqual(probe([sys.executable, "-c", fake]),
                         ["a added", "b added", "a unexpected"])
