"""Probe a disposable loopback T3 server with the standalone T3 executable."""
import json
import os
import socket
import subprocess
import sys
import time
from urllib.parse import quote
from uuid import uuid4
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple


class ThreadIdentity(NamedTuple):
    project_id: str
    thread_id: str
    link: str


class Report(list):
    success = False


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


def populated(client, projects):
    """Check only records tied to this run's add and failed start results."""
    results = Report()
    threads = {}
    expected = {path: [uuid4().hex] for path in projects}

    def read(command, *args):
        code, data = client(command, *args)
        if code:
            raise ValueError
        return data

    def identity(row):
        return ThreadIdentity(row["projectId"], row["threadId"], row["link"])

    def verify(path, data=None):
        if data is None:
            data = read("show", threads[path].thread_id, "--messages", "100")
        if identity(data["thread"]) != threads[path]:
            raise ValueError
        actual = [message["text"] for message in data["messages"] if message["role"] == "user"]
        if actual != expected[path]:
            raise ValueError

    stage = "discovery"
    try:
        for path, project in projects.items():
            code, start = client("start", path, expected[path][0], "--provider", "codex",
                                 "--model", "probe-invalid", "--wait")
            if (code != 1 or start["status"] != "failed" or
                    not start["error"].startswith("Failed to open codex provider session")):
                raise ValueError
            row, = read("list", "--project", path)
            thread = identity(row)
            prefix, environment, encoded = thread.link.rsplit("/", 2)
            if (not project or thread.project_id != project or not thread.thread_id
                    or thread.thread_id != start["threadId"]
                    or row["providerInstanceId"] != "codex" or row["model"] != "probe-invalid"
                    or row["status"] != "failed" or prefix != "https://app.t3.codes/threads"
                    or not environment or encoded != quote(thread.thread_id, safe="")):
                raise ValueError
            threads[path] = thread
            verify(path)
            results.append(f"{Path(path).name} provider failed, seed recovered")

        stage = "reconnect"
        target, control = threads
        thread, other = threads[target], threads[control]
        if (thread.project_id == other.project_id or thread.thread_id == other.thread_id or
                thread.link.rsplit("/", 1)[0] != other.link.rsplit("/", 1)[0]):
            raise ValueError
        for path in projects:
            row, = read("list", "--project", projects[path])
            if identity(row) != threads[path]:
                raise ValueError
            verify(path)
        results.append("project and thread IDs and links stable")
        stage = "link read"
        code, data = client("show", thread.link)
        if code == 0:
            if not data:
                raise ValueError
            verify(target, data)
        results.append(f"show by link exit {code}")

        for discard in (False, True):
            stage = "lost acknowledgement" if discard else "send"
            marker = uuid4().hex
            code, ack = client("send", thread.thread_id, marker, discard=discard)
            if not discard:
                if (code or ack["threadId"] != thread.thread_id or
                        not ack["messageId"] or ack["delivery"] != "started"):
                    raise ValueError
                results.append("send started")
            expected[target].append(marker)
            verify(control)
            verify(target)
            results.append("discarded acknowledgement, one copy only in a" if discard else
                           "marker only in a")
    except (KeyError, TypeError, ValueError, AttributeError, subprocess.TimeoutExpired):
        results.append(f"{stage} failed")
    else:
        results.success = True
    return results


def probe(cli, startup_timeout=20, *, seed=False):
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
                    return Report([error])
                results = Report()
                projects = {}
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
                            return Report(results + [f"{name} {action} failed"])
                        if seed and action == "add":
                            words = result.stdout.decode("utf-8", "replace").split()
                            if len(words) < 3 or words[:2] != ["Added", "project"]:
                                return Report(results + ["missing project ID"])
                            projects[str(project)] = words[2]
                        status = "added"
                        if action == "list":
                            try:
                                empty = json.loads(result.stdout) == []
                            except ValueError:
                                empty = False
                            if not empty:
                                return Report(results + [f"{name} unexpected"])
                            status = "empty"
                        results.append(f"{name} {status}")
                missing = subprocess.run(
                    [*cli, "thread", "show", "probe-90-missing", "--json", "--base-dir", base],
                    stdout=subprocess.DEVNULL, timeout=20, **options)
                results.append(f"missing thread show exit {missing.returncode}")
                if not seed or missing.returncode != 1:
                    results.success = missing.returncode == 1
                    return results

                def client(*args, discard=False):
                    result = subprocess.run(
                        [*cli, "thread", *args, "--json", "--base-dir", base],
                        stdout=subprocess.DEVNULL if discard else subprocess.PIPE,
                        timeout=30, **options)
                    if discard:
                        return None, None
                    if result.returncode and args[0] == "show" and args[1].startswith("https://"):
                        return result.returncode, None
                    return result.returncode, json.loads(result.stdout) if result.stdout else None

                details = populated(client, projects)
                results.extend(details)
                results.success = details.success
                return results
            finally:
                if server.poll() is None:
                    server.terminate()


if __name__ == "__main__":
    seed = sys.argv[2:] == ["--populated"]
    if len(sys.argv) != 2 and not seed:
        sys.exit("usage: t3_access.py PATH_TO_T3 [--populated]")
    try:
        results = probe([str(Path(sys.argv[1]).resolve())], seed=seed)
    except subprocess.TimeoutExpired:
        sys.exit("client timed out")
    except OSError:
        sys.exit("probe failed")
    print(*results, sep="\n")
    sys.exit(0 if results.success else 1)
