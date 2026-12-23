import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.t3_access import probe


class AccessTest(unittest.TestCase):
    def test_failed_server_does_not_expose_client_output_or_inherit_credentials(self):
        with TemporaryDirectory() as directory:
            cli = Path(directory) / "fake.py"
            cli.write_text("""
import os, sys
from pathlib import Path
print('sensitive', file=sys.stderr)
if 'T3_ACCESS_SECRET' not in os.environ and Path.home() == Path.cwd():
    Path(__file__).with_suffix('.ok').touch()
sys.exit(1)
""")
            with patch.dict("os.environ", T3_ACCESS_SECRET="secret"):
                self.assertEqual(probe([sys.executable, str(cli)]), ["server failed"])
            self.assertTrue(cli.with_suffix(".ok").exists())

    def test_empty_lists_for_both_projects_survive_reconnect(self):
        fake = """
import sys, time
if 'serve' in sys.argv:
    time.sleep(30)
elif 'list' in sys.argv:
    print('[]')
elif 'show' in sys.argv:
    sys.exit(1)
"""
        self.assertEqual(probe([sys.executable, "-c", fake]),
                         ["a added", "b added", "a empty", "b empty", "a empty", "b empty",
                          "missing thread show exit 1"])

    def test_invalid_listing_stops_before_more_reads(self):
        fake = """
import sys, time
if 'serve' in sys.argv:
    time.sleep(30)
elif 'list' in sys.argv:
    print('sensitive')
"""
        self.assertEqual(probe([sys.executable, "-c", fake]),
                         ["a added", "b added", "a unexpected"])
