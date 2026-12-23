"""Probe a disposable loopback T3 server with the standalone T3 executable."""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def wait_for_server(server, port, timeout):
    deadline = time.monotonic() + timeout
    while server.poll() is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "server readiness timed out"
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=min(0.25, remaining)):
                if server.poll() is None:
                    return None
                break
        except OSError:
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    return "server failed"


def probe(cli, startup_timeout=20):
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
                error = wait_for_server(server, port, startup_timeout)
                if error:
                    return [error]
                results = []
                for action in ("add", "list", "list"):
                    for name in ("a", "b"):
                        project = Path(home) / name
                        project.mkdir(exist_ok=True)
                        args = (["project", "add", str(project)] if action == "add" else
                                ["thread", "list", "--project", str(project), "--json"])
                        deadline = time.monotonic() + 20
                        while True:
                            result = subprocess.run(
                                [*cli, *args, "--base-dir", base], stdout=subprocess.PIPE,
                                timeout=max(0, deadline - time.monotonic()), **options)
                            if (results or action != "add" or result.returncode != 78
                                    or b"ServerAlreadyRunningError: A T3 Code server already owns "
                                    not in result.stdout
                                    or b"server-owner.sqlite is the ownership lock" not in result.stdout
                                    or server.poll() is not None
                                    or time.monotonic() + 0.1 >= deadline):
                                break
                            time.sleep(0.1)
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
    if len(sys.argv) != 2:
        sys.exit("usage: t3_access.py PATH_TO_T3")
    try:
        results = probe([str(Path(sys.argv[1]).resolve())])
    except subprocess.TimeoutExpired:
        sys.exit("client timed out")
    except OSError:
        sys.exit("probe failed")
    print(*results, sep="\n")
    sys.exit(0 if results[-1] == "missing thread show exit 1" else 1)
