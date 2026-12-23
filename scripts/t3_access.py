"""Probe a disposable loopback T3 server with the standalone T3 executable."""
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def probe(cli):
    with TemporaryDirectory() as home:
        base = str(Path(home) / "data")
        env = {k: home for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR")}
        env.update(T3CODE_HOME=base, PATH="", DO_NOT_TRACK="1")
        if os.name == "nt":
            env["SystemRoot"] = os.environ["SystemRoot"]
        options = dict(cwd=home, env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = str(sock.getsockname()[1])
        with subprocess.Popen([*cli, "serve", "--host", "127.0.0.1", "--port", port,
                               "--base-dir", base], stdout=subprocess.DEVNULL, **options) as server:
            try:
                server.wait(timeout=3)
                return ["server failed"]
            except subprocess.TimeoutExpired:
                results = []
                for action in ("add", "list", "list"):
                    for name in ("a", "b"):
                        project = Path(home) / name
                        project.mkdir(exist_ok=True)
                        args = (["project", "add", str(project)] if action == "add" else
                                ["thread", "list", "--project", str(project), "--json"])
                        result = subprocess.run([*cli, *args, "--base-dir", base],
                                                stdout=subprocess.PIPE, timeout=20, **options)
                        if result.returncode:
                            return results + [f"{name} {action} failed"]
                        status = "added"
                        if action == "list":
                            try:
                                empty = json.loads(result.stdout) == []
                            except ValueError:
                                empty = False
                            if not empty:
                                return results + [f"{name} unexpected"]
                            status = "empty"
                        results.append(f"{name} {status}")
                missing = subprocess.run(
                    [*cli, "thread", "show", "probe-90-missing", "--json", "--base-dir", base],
                    stdout=subprocess.DEVNULL, timeout=20, **options)
                results.append(f"missing thread show exit {missing.returncode}")
                return results
            finally:
                if server.poll() is None:
                    server.terminate()


if __name__ == "__main__":
    print(*probe([str(Path(sys.argv[1]).resolve())]), sep="\n")
