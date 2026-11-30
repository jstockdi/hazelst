"""The Signal sidecar: signal-cli behind one narrow POST endpoint (docs/design/agent-runs.md).

It holds the linked account store, so nothing about an account, a recipient, or a
group comes from a request. It posts text to one group, named in its own
environment. Received messages are read so the queue drains, and dropped: nothing
that arrives is logged, stored, or returned. signal-cli's own log is discarded, and
it can keep no picture.

Modes (`python shim.py <mode>`): `serve` (default), `link`, `status`, `note-to-self`,
`healthcheck`. Standard library only.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SIGNAL_CLI = os.environ.get("SIGNAL_CLI", "signal-cli")
STORE = Path(os.environ.get("SIGNAL_STORE", "/store"))
GROUP_TITLE = os.environ.get("SIGNAL_GROUP_TITLE", "HazelSt Forecast")
DEVICE_NAME = "Hazel St"
PORT = 8081
ADMIN_PORT = 8082  # loopback only: hazelst cannot reach it

PREVIEW_URLS = frozenset({"https://hazelst.thmxtp.com"})
MAX_BODY = 4096
MAX_TEXT = 1000
MAX_TITLE = 80
NOTE_TEXT = "Hazel St Forecast: Signal link test"

SEND_TIMEOUT_S = 60.0
CALL_TIMEOUT_S = 30.0
TICK_S = 5.0
RESTART_S = 30.0
GROUP_RETRY_S = 20.0
GROUP_RECHECK_S = 3600.0
SYNC_EVERY_S = 600.0
SIGNAL_HOST = ("chat.signal.org", 443)

# Per-recipient results that prove nothing was delivered; NETWORK_FAILURE does not.
NOT_DELIVERED = frozenset(
    {
        "UNREGISTERED_FAILURE",
        "IDENTITY_FAILURE",
        "RATE_LIMIT_FAILURE",
        "INVALID_PRE_KEY_FAILURE",
    }
)


def log(event: str, **fields: Any) -> None:
    """One JSON line. Callers pass only fixed words and counts, never signal-cli's text."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(json.dumps({"ts": stamp, "event": event, **fields}), flush=True)


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any) -> None:
        super().__init__(f"code {code}")  # the message may hold a number: never in str()
        self.code = code
        self.message = message
        self.data = data


class RpcUnknown(Exception):
    """No answer: the call may or may not have taken effect."""


class RpcDown(Exception):
    """The call was never handed to signal-cli."""


class Rpc:
    """`signal-cli jsonRpc`: one child process, receiving continuously."""

    def __init__(self, argv: list[str]) -> None:
        self._proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        self._lock = threading.Lock()
        self._next = 0
        self._waiting: dict[str, tuple[threading.Event, list[dict[str, Any]]]] = {}
        threading.Thread(target=self._read, daemon=True).start()

    def alive(self) -> bool:
        return self._proc.poll() is None

    def stop(self) -> None:
        self._proc.terminate()
        try:
            self._proc.wait(10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait()

    def _read(self) -> None:
        assert self._proc.stdout is not None
        for line in self._proc.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            # A notification ("receive") has no id: a received message, dropped here.
            if not isinstance(message, dict) or "id" not in message:
                continue
            with self._lock:
                found = self._waiting.pop(str(message["id"]), None)
            if found is not None:
                found[1].append(message)
                found[0].set()
        with self._lock:
            waiting, self._waiting = self._waiting, {}
        for event, _ in waiting.values():
            event.set()

    def call(self, method: str, params: dict[str, Any], timeout_s: float = CALL_TIMEOUT_S) -> Any:
        event: threading.Event = threading.Event()
        answer: list[dict[str, Any]] = []
        with self._lock:
            if not self.alive():
                raise RpcDown
            self._next += 1
            key = str(self._next)
            self._waiting[key] = (event, answer)
        request = {"jsonrpc": "2.0", "id": key, "method": method, "params": params}
        assert self._proc.stdin is not None
        try:
            self._proc.stdin.write(json.dumps(request).encode() + b"\n")
            self._proc.stdin.flush()
        except OSError:
            with self._lock:
                self._waiting.pop(key, None)
            raise RpcDown from None  # no reader: an incomplete line is never executed
        if not event.wait(timeout_s) or not answer:
            with self._lock:
                self._waiting.pop(key, None)
            raise RpcUnknown
        error = answer[0].get("error")
        if error is not None:
            raise RpcError(
                int(error.get("code", 0)), str(error.get("message", "")), error.get("data")
            )
        return answer[0].get("result")


# --- the store ---------------------------------------------------------------------


def linked_accounts(store: Path) -> int:
    """How many fully linked accounts the store holds (a phone-side unlink clears the flag)."""
    try:
        listed = json.loads((store / "data" / "accounts.json").read_text())["accounts"]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    count = 0
    for entry in listed or []:
        try:
            account = json.loads((store / "data" / entry["path"]).read_text())
        except (OSError, ValueError, KeyError, TypeError):
            continue
        count += account.get("registered") is True
    return count


@contextlib.contextmanager
def link_lock(store: Path) -> Iterator[bool]:
    """True when no link is under way; held by `link` for as long as it runs."""
    fd = os.open(store / ".link.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def read_pin(store: Path, title: str) -> str | None:
    """The pinned group id, or None (nothing pinned, or pinned for another title)."""
    try:
        pin = json.loads((store / "group.json").read_text())
        return str(pin["id"]) if pin["title"] == title else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_pin(store: Path, title: str, group_id: str) -> None:
    partial = store / "group.json.partial"
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump({"title": title, "id": group_id}, handle)
    os.replace(partial, store / "group.json")


def clear_avatars(store: Path) -> int:
    """Delete the pictures signal-cli has stored and leave it a directory it cannot write to.

    `--ignore-avatars` covers received messages and device sync only; a group lookup, a
    profile refresh, and a storage sync always download. signal-cli 0.14.10 ignores the
    failed write. Returns how many files were deleted.
    """
    avatars = store / "avatars"
    avatars.mkdir(mode=0o500, exist_ok=True)
    fd = os.open(avatars, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with os.scandir(fd) as entries:
            names = [e.name for e in entries if not e.is_dir(follow_symlinks=False)]
        if names:
            os.fchmod(fd, 0o700)
            for name in names:
                os.unlink(name, dir_fd=fd)
        os.fchmod(fd, 0o500)
    finally:
        os.close(fd)
    return len(names)


def find_group(groups: Any, title: str, pinned: str | None) -> tuple[str, str | None]:
    """(`found` | `missing` | `ambiguous`, group id). A pinned id is never looked up again."""
    active = [g for g in groups or [] if g.get("isMember") and not g.get("isTerminated")]
    if pinned is not None:
        here = any(g.get("id") == pinned for g in active)
        return ("found", pinned) if here else ("missing", None)
    ids = [str(g["id"]) for g in active if g.get("name") == title]
    if len(ids) == 1:
        return "found", ids[0]
    return ("ambiguous" if ids else "missing"), None


def other_members(groups: Any, group_id: str | None) -> int:
    """How many members the group has besides this account, itself a member."""
    for group in groups or []:
        if group.get("id") == group_id:
            return max(len(group.get("members") or []) - 1, 0)
    return 0


# --- requests ----------------------------------------------------------------------


class BadRequest(ValueError):
    pass


def _only(data: Any, required: set[str], optional: set[str]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise BadRequest("not an object")
    if not required <= set(data) <= required | optional:
        raise BadRequest("fields")
    return data


def _line(value: Any, limit: int, *, newlines: bool) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise BadRequest("length")
    control = r"[\x00-\x09\x0b-\x1f\x7f]" if newlines else r"[\x00-\x1f\x7f]"
    if re.search(control, value):
        raise BadRequest("control characters")
    return value


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({k for k, _ in pairs}) != len(pairs):
        raise BadRequest("duplicate field")
    return dict(pairs)


def parse_post(body: bytes) -> dict[str, str]:
    """The `send` parameters a request may set: the message and an optional link preview."""
    try:
        data = json.loads(body, object_pairs_hook=_no_duplicates)
    except BadRequest:
        raise
    except ValueError:
        raise BadRequest("not JSON") from None
    data = _only(data, {"text"}, {"preview"})
    params = {"message": _line(data["text"], MAX_TEXT, newlines=True)}
    if "preview" in data:
        preview = _only(data["preview"], {"url", "title"}, set())
        url = _line(preview["url"], MAX_TITLE, newlines=False)
        if url not in PREVIEW_URLS or url not in params["message"]:
            raise BadRequest("preview url")
        params["previewUrl"] = url
        params["previewTitle"] = _line(preview["title"], MAX_TITLE, newlines=False)
    return params


def send_results(answer: Any) -> list[dict[str, Any]]:
    """The per-recipient results in a `send` answer, or in a failed one's `response`."""
    found = answer.get("results") if isinstance(answer, dict) else None
    return [r for r in found or [] if isinstance(r, dict)]


def tally(results: list[dict[str, Any]], others: int) -> dict[str, int]:
    """Counts only. `unreported` members are in the group but in no result."""
    reached = sum(r.get("type") == "SUCCESS" for r in results)
    return {
        "reached": reached,
        "failed": len(results) - reached,
        "unreported": max(others - len(results), 0),
    }


def none_reached(results: list[dict[str, Any]], others: int) -> tuple[str, str]:
    """`not_sent` only when every other member has a result that proves no delivery.

    signal-cli 0.14.10 drops the results of sends it has made when the sync message to
    the account's own devices then fails, so a missing result proves nothing.
    """
    certain = (
        bool(results)
        and len(results) >= others
        and all(r.get("type") in NOT_DELIVERED for r in results)
    )
    return ("not_sent" if certain else "unknown"), "no_recipient_reached"


def settle(results: list[dict[str, Any]], others: int) -> tuple[str, str]:
    """(outcome, reason) of a send signal-cli reports as done. It reports an empty one too."""
    if others == 0 or any(r.get("type") == "SUCCESS" for r in results):
        return "sent", ""  # a partial success stays sent: a second send would duplicate it
    return none_reached(results, others)


def classify(error: RpcError, others: int) -> tuple[str, str]:
    """(outcome, reason) of a failed send: `not_sent` only when nothing can have left."""
    if error.code == -1 and not error.data:
        return "not_sent", "refused"  # not a member, group unknown: raised before any send
    if isinstance(error.data, dict):
        results = send_results(error.data.get("response"))
        if results and all(r.get("type") in NOT_DELIVERED for r in results):
            return none_reached(results, others)
    if "AuthorizationFailed" in error.message:
        return "unknown", "unauthorized"  # raised by the sync message too, after the sends
    return "unknown", "send_error"


def online() -> bool:
    """Signal answers on TCP: checked before a send so that an outage is `not_sent`."""
    try:
        socket.create_connection(SIGNAL_HOST, 10).close()
    except OSError:
        return False
    return True


# --- the sidecar ---------------------------------------------------------------------


class Sidecar:
    def __init__(
        self,
        store: Path = STORE,
        title: str = GROUP_TITLE,
        start_rpc: Callable[[], Rpc] | None = None,
        reachable: Callable[[], bool] = online,
    ) -> None:
        self.store = store
        self.title = title
        self._start_rpc = start_rpc or self._spawn
        self._reachable = reachable
        self._rpc: Rpc | None = None
        self._ready = False  # signal-cli has answered and holds the account
        self._started = self._looked_up = self._synced = float("-inf")
        self._group_id: str | None = None
        self._others = 0  # the group's other members, at the last lookup
        self._avatars_error = ""
        self.link_state = "not linked"
        self.group_state = "unknown"
        self._send_lock = threading.Lock()

    def _spawn(self) -> Rpc:
        return Rpc(
            [
                SIGNAL_CLI,
                "--config",
                str(self.store),
                "jsonRpc",
                "--receive-mode",
                "on-start",
                "--ignore-attachments",
                "--ignore-stories",
                "--ignore-avatars",
                "--ignore-stickers",
            ]
        )

    def tick(self, now: float) -> None:
        """Bring signal-cli up once the store is linked, and find the group once."""
        self._drop_avatars()  # first: before signal-cli starts, and after each lookup or receive
        before = (self.link_state, self.group_state)
        self._tick(now)
        if (self.link_state, self.group_state) != before:
            log("state", linked=self.link_state, group=self.group_state)

    def _drop_avatars(self) -> None:
        error = ""
        try:
            removed = clear_avatars(self.store)
            if removed:
                log("avatars_removed", count=removed)
        except OSError as exc:  # posting goes on; the type only, once
            error = type(exc).__name__
            if error != self._avatars_error:
                log("avatars_error", type=error)
        self._avatars_error = error

    def _tick(self, now: float) -> None:
        accounts = linked_accounts(self.store)
        if accounts != 1:
            self._drop("not linked" if accounts == 0 else "several accounts")
            return
        if self._rpc is None or not self._rpc.alive():
            self._drop("starting")
            if now - self._started < RESTART_S:
                return
            with link_lock(self.store) as free:
                if not free:
                    self.link_state = "linking"
                    return
            self._started = now
            self._rpc = self._start_rpc()
        if not self._ready:
            try:
                listed = self._rpc.call("listAccounts", {})
            except (RpcError, RpcUnknown, RpcDown):
                return
            if len(listed or []) != 1:  # the account would not load: try again in a while
                self._rpc.stop()
                self._drop("account did not load")
                return
            self._ready, self.link_state = True, "linked"
        wait = GROUP_RECHECK_S if self.group_state == "found" else GROUP_RETRY_S
        if now - self._looked_up >= wait:
            self._looked_up = now
            self._look_up(now)

    def _drop(self, state: str) -> None:
        if self._rpc is not None:
            if self._rpc.alive():
                self._rpc.stop()
            self._rpc = None
        self._ready, self._group_id, self._others = False, None, 0
        self._looked_up = float("-inf")
        self.link_state, self.group_state = state, "unknown"

    def stop(self) -> None:
        self._drop("not linked")

    def _look_up(self, now: float) -> None:
        assert self._rpc is not None
        pinned = read_pin(self.store, self.title)
        try:
            groups = self._rpc.call("listGroups", {})
        except (RpcError, RpcUnknown, RpcDown):
            return
        self.group_state, self._group_id = find_group(groups, self.title, pinned)
        self._others = other_members(groups, self._group_id)
        if self._group_id is not None and pinned is None:
            write_pin(self.store, self.title, self._group_id)
        if self.group_state == "missing" and now - self._synced >= SYNC_EVERY_S:
            self._synced = now
            with contextlib.suppress(RpcError, RpcUnknown, RpcDown):
                self._rpc.call("sendSyncRequest", {})  # asks the phone for its group list

    def health(self) -> tuple[bool, dict[str, Any]]:
        """Not linked is healthy; a linked store whose signal-cli is not running is not."""
        linked = self.link_state == "linked"
        healthy = self.link_state in {"linked", "not linked", "linking", "starting"}
        body = {
            "status": "ok" if healthy else "error",
            "linked": linked,
            "state": self.link_state,
            "group": self.group_state,
        }
        return healthy, body

    def post(self, params: dict[str, str]) -> tuple[int, dict[str, str]]:
        """Post to the group: 200 sent, 503 certainly not sent, 504 unknown."""
        group = self._group_id
        if self.link_state != "linked":
            return _outcome("not_sent", "not_linked")
        if group is None:
            return _outcome("not_sent", f"group_{self.group_state}")
        return self._send({**params, "groupId": group}, "post", self._others)

    def note_to_self(self) -> tuple[int, dict[str, str]]:
        if self.link_state != "linked":
            return _outcome("not_sent", "not_linked")
        return self._send({"message": NOTE_TEXT, "noteToSelf": True}, "note_to_self", 0)

    def _send(self, params: dict[str, Any], event: str, others: int) -> tuple[int, dict[str, str]]:
        counts: dict[str, int] = {}
        with self._send_lock:
            rpc = self._rpc
            if rpc is None or not self._reachable():
                answer = _outcome("not_sent", "offline")
            else:
                try:
                    results = send_results(rpc.call("send", params, SEND_TIMEOUT_S))
                    counts = tally(results, others)
                    answer = _outcome(*settle(results, others))
                except RpcDown:
                    answer = _outcome("not_sent", "signal_cli_down")
                except RpcUnknown:
                    answer = _outcome("unknown", "no_answer")
                except RpcError as exc:
                    if isinstance(exc.data, dict):
                        counts = tally(send_results(exc.data.get("response")), others)
                    answer = _outcome(*classify(exc, others))
        log(event, **answer[1], **counts)
        return answer


def _outcome(outcome: str, reason: str) -> tuple[int, dict[str, str]]:
    status = {"sent": 200, "not_sent": 503, "unknown": 504}[outcome]
    return status, {"outcome": outcome, **({"reason": reason} if reason else {})}


# --- HTTP ------------------------------------------------------------------------------


def handler(sidecar: Sidecar, *, admin: bool) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 30
        server_version = "hazelst-signal"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            return  # requests carry message text

        def _answer(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path != "/health":
                return self._answer(404, {"error": "not found"})
            healthy, body = sidecar.health()
            return self._answer(200 if healthy else 503, body)

        def do_POST(self) -> None:
            if admin and self.path == "/note-to-self":
                return self._answer(*sidecar.note_to_self())
            if admin or self.path != "/post":
                return self._answer(404, {"error": "not found"})
            length = self.headers.get("Content-Length", "")
            if not length.isdigit() or not 0 < int(length) <= MAX_BODY:
                self.close_connection = True
                return self._answer(413, {"outcome": "rejected", "reason": "body size"})
            try:
                params = parse_post(self.rfile.read(int(length)))
            except (BadRequest, RecursionError) as exc:
                reason = str(exc) if isinstance(exc, BadRequest) else "nesting"
                return self._answer(400, {"outcome": "rejected", "reason": reason})
            return self._answer(*sidecar.post(params))

    return Handler


def serve() -> int:
    STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
    sidecar = Sidecar()
    for host, port, admin in (("0.0.0.0", PORT, False), ("127.0.0.1", ADMIN_PORT, True)):
        server = ThreadingHTTPServer((host, port), handler(sidecar, admin=admin))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
    log("state", linked=sidecar.link_state, group=sidecar.group_state)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # PID 1 has no default action
    try:
        run(sidecar)
    finally:
        sidecar.stop()
    return 0


def run(sidecar: Sidecar) -> None:
    while True:
        try:
            sidecar.tick(time.monotonic())
        except Exception as exc:  # the type only: the text may hold account data
            log("tick_error", type=type(exc).__name__)
        time.sleep(TICK_S)


# --- commands run with docker exec -------------------------------------------------


def link(stdin: int = 0) -> int:
    """Link this device. Prints the one-time URI for the caller to draw, then one word:
    `linked`, `expired`, `already-linked`, or `busy`. Ends when its stdin closes."""
    if linked_accounts(STORE):
        print("already-linked", flush=True)
        return 3
    with link_lock(STORE) as free:
        if not free:
            print("busy", flush=True)
            return 4
        proc = subprocess.Popen(
            [SIGNAL_CLI, "--config", str(STORE), "link", "-n", DEVICE_NAME],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

        def stop_at_eof() -> None:
            while os.read(stdin, 1024):
                pass
            proc.terminate()

        threading.Thread(target=stop_at_eof, daemon=True).start()
        assert proc.stdout is not None
        for raw in proc.stdout:  # "Associated with: <number>" follows; only the URI is passed on
            uri = raw.decode(errors="replace").strip()
            if uri.startswith("sgnl://linkdevice?"):
                print(f"uri {uri}", flush=True)
        proc.wait()
    print("linked" if linked_accounts(STORE) else "expired", flush=True)
    return 0 if linked_accounts(STORE) else 5


def _local(path: str, port: int, method: str) -> tuple[int, str]:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, data=None)
    try:
        with urllib.request.urlopen(request, timeout=SEND_TIMEOUT_S + 30) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()
    except OSError:
        return 0, '{"error": "the sidecar does not answer"}'


def command(path: str, port: int, method: str) -> int:
    status, body = _local(path, port, method)
    print(body, flush=True)
    return 0 if status == 200 else 1


def main(argv: list[str]) -> int:
    os.umask(0o077)
    mode = argv[0] if argv else "serve"
    if mode == "serve":
        return serve()
    if mode == "link":
        return link()
    if mode in {"status", "healthcheck"}:
        return command("/health", PORT, "GET")
    if mode == "note-to-self":
        return command("/note-to-self", ADMIN_PORT, "POST")
    print("modes: serve link status note-to-self healthcheck", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
