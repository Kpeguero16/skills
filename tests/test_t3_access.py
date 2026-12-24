import json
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

class PopulatedTest(unittest.TestCase):
    def client(self, *args, discard=False):
        command, key, *rest = args
        if command == "start":
            name = key
            self.messages[name] = [rest[0]]
            return 1, {"status": "failed", "threadId": "t-" + name,
                       "error": "Failed to open codex provider session provider-session:test"}
        if command == "list":
            name = rest[0].removeprefix("p-")
        elif key.startswith("https://"):
            return 1, None
        else:
            name = key.removeprefix("t-")
        row = {"projectId": "p-" + name, "threadId": "t-" + name,
               "link": "https://app.t3.codes/threads/env/t-" + name,
               "providerInstanceId": "codex", "model": "probe-invalid", "status": "failed"}
        if command == "list":
            return 0, [row]
        if command == "show":
            return 0, {"thread": row, "messages": [
                {"role": "user", "text": text} for text in self.messages[name]]}
        self.assertEqual(command, "send")
        self.assertEqual(name, "a")
        self.messages[name].append(rest[0])
        if discard:
            return None, None
        return 0, dict(row, delivery="started", messageId="private")

    def setUp(self):
        self.messages = {}
        self.projects = {"a": "p-a", "b": "p-b"}

    def test_plain_text_error_on_link_read_still_allows_messaging(self):
        def run(argv, **kwargs):
            command, key, *rest = argv[4:]
            if command == "add":
                output = f"Added project p-{Path(key).name}".encode()
                return subprocess.CompletedProcess(argv, 0, output)
            if key == "probe-90-missing" or key.startswith("https://"):
                return subprocess.CompletedProcess(argv, 1, b"Thread not found")
            if command == "list" and not self.messages:
                return subprocess.CompletedProcess(argv, 0, b"[]")
            if command == "start":
                key = Path(key).name
            if command == "list":
                rest[0] = Path(rest[0]).name
            discard = kwargs["stdout"] == subprocess.DEVNULL
            code, data = self.client(command, key, *rest, discard=discard)
            return subprocess.CompletedProcess(argv, code or 0, None if discard else json.dumps(data).encode())

        with patch("subprocess.run", side_effect=run):
            report = probe([sys.executable, "-c", SERVER], seed=True)
        self.assertIn("show by link exit 1", report)
        self.assertEqual(len(self.messages["a"]), 3)
        self.assertTrue(report.success)

    def test_failed_runs_leave_reopenable_threads_and_separate_receipts(self):
        from scripts.t3_access import populated
        self.assertEqual(populated(self.client, self.projects), [
            "a provider failed, seed recovered", "b provider failed, seed recovered",
            "project and thread IDs and links stable", "show by link exit 1",
            "send started", "marker only in a", "discarded acknowledgement, one copy only in a"])

    def test_discovery_requires_canonical_thread_encoding(self):
        from scripts.t3_access import populated

        def client(command, key, *args, **kwargs):
            code, data = self.client(command, "t-a" if key == "mcp:one" else key,
                                     *args, **kwargs)
            if data:
                row = data[0] if command == "list" else data.get("thread", data)
                if row["threadId"] == "t-a":
                    row["threadId"] = "mcp:one"
                    row["link"] = "https://app.t3.codes/threads/env/" + encoded
            return code, data

        for encoded in ("mcp:one", "mcp%3aone"):
            self.assertEqual(populated(client, self.projects)[-1], "discovery failed")
            self.assertEqual(len(self.messages["a"]), 1)
        encoded = "mcp%3Aone"
        self.assertTrue(populated(client, self.projects).success)

    def test_changed_project_on_reconnect_blocks_send(self):
        from scripts.t3_access import populated

        def changed(*args, **kwargs):
            code, data = self.client(*args, **kwargs)
            if args == ("list", "--project", "p-a"):
                data[0]["projectId"] = "private"
            return code, data

        self.assertEqual(populated(changed, self.projects)[-1], "reconnect failed")
        self.assertEqual(len(self.messages["a"]), 1)

    def test_duplicate_after_lost_ack_fails_without_retry(self):
        from scripts.t3_access import populated

        def duplicate(*args, **kwargs):
            result = self.client(*args, **kwargs)
            if kwargs.get("discard"):
                self.messages["a"].append(args[2])
            return result

        report = populated(duplicate, self.projects)
        self.assertEqual(report[-1], "lost acknowledgement failed")
        self.assertFalse(report.success)
        self.assertEqual(len(self.messages["a"]), 4)

    def test_wrong_seed_on_link_read_fails_even_if_ids_match(self):
        from scripts.t3_access import populated

        def wrong(*args, **kwargs):
            if args[1].startswith("https://"):
                code, data = self.client("show", "t-a")
                data["messages"][0]["text"] = "private"
                return code, data
            return self.client(*args, **kwargs)

        self.assertEqual(populated(wrong, self.projects)[-1], "link read failed")
