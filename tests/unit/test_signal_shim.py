"""The Signal sidecar's shim, against a fake signal-cli."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import stat
import sys
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
URL = "https://hazelst.thmxtp.com"
TEXT = f'4" for Killington Saturday\n\n{URL}'
PREVIEW = {"url": URL, "title": "Hazel St Forecast"}
TITLE = "HazelSt Forecast"


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


shim = load("signal_shim", ROOT / "sidecar" / "signal" / "shim.py")


def group(title: str = TITLE, gid: str = "gid-1", others: int = 2, **more: Any) -> dict[str, Any]:
    members = [{"number": f"+1555555010{i}", "uuid": f"uuid-{i}"} for i in range(others + 1)]
    base = {"id": gid, "name": title, "isMember": True, "isTerminated": False}
    return {**base, "members": members, **more}


def results(*types: str) -> dict[str, Any]:
    found = [{"type": t, "recipientAddress": {"number": "+15555550100"}} for t in types]
    return {"timestamp": 1, "results": found}


class FakeRpc:
    def __init__(self, groups: list[dict[str, Any]], accounts: int = 1) -> None:
        self.groups = groups
        self.accounts = accounts
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.up = True
        self.send_result: Exception | dict[str, Any] = results("SUCCESS", "SUCCESS")

    def alive(self) -> bool:
        return self.up

    def stop(self) -> None:
        self.up = False

    def call(self, method: str, params: dict[str, Any], timeout_s: float = 0) -> Any:
        self.calls.append((method, params))
        if method == "listAccounts":
            return [{"number": "+15555550100"}] * self.accounts
        if method == "listGroups":
            return self.groups
        if method == "send":
            if isinstance(self.send_result, Exception):
                raise self.send_result
            return self.send_result
        return {}

    def methods(self) -> list[str]:
        return [m for m, _ in self.calls]


def link_store(store: Path, accounts: int = 1, registered: bool = True) -> None:
    data = store / "data"
    data.mkdir(exist_ok=True)
    listed = [{"path": str(i), "number": f"+1555555010{i}"} for i in range(accounts)]
    (data / "accounts.json").write_text(json.dumps({"accounts": listed, "version": 2}))
    for i in range(accounts):
        (data / str(i)).write_text(json.dumps({"registered": registered}))


def sidecar(store: Path, rpc: FakeRpc, reachable: bool = True) -> Any:
    return shim.Sidecar(store, TITLE, start_rpc=lambda: rpc, reachable=lambda: reachable)


def linked(tmp_path: Path, groups: list[dict[str, Any]] | None = None) -> tuple[Any, FakeRpc]:
    link_store(tmp_path)
    rpc = FakeRpc([group()] if groups is None else groups)
    car = sidecar(tmp_path, rpc)
    car.tick(1000.0)
    return car, rpc


# --- requests -------------------------------------------------------------------------------


def test_a_post_is_text_and_an_optional_preview() -> None:
    assert shim.parse_post(json.dumps({"text": TEXT}).encode()) == {"message": TEXT}
    assert shim.parse_post(json.dumps({"text": TEXT, "preview": PREVIEW}).encode()) == {
        "message": TEXT,
        "previewUrl": URL,
        "previewTitle": "Hazel St Forecast",
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"recipient": "+15555550100"},
        {"groupId": "other"},
        {"group": "other"},
        {"account": "+15555550100"},
        {"attachment": ["/store/data/accounts.json"]},
        {"attachments": ["data:text/plain;base64,QQ=="]},
        {"noteToSelf": True},
        {"mention": ["0:1:x"]},
        {"previewImage": "/store/data/0"},
        {"args": ["--config", "/tmp"]},
        {"preview": {**PREVIEW, "image": "/store/data/0"}},
        {"preview": {**PREVIEW, "description": "x"}},
        {"preview": {"url": URL}},
        {"preview": {**PREVIEW, "url": "https://example.com"}},
        {"preview": {**PREVIEW, "url": f"{URL}/x"}},
        {"preview": {**PREVIEW, "title": "x" * 81}},
        {"preview": {**PREVIEW, "title": "a\nb"}},
        {"preview": {**PREVIEW, "url": [URL]}},
        {"preview": "x"},
        {"text": ""},
        {"text": " \n"},
        {"text": "x" * 1001},
        {"text": "a\x00b"},
        {"text": 3},
    ],
)
def test_anything_else_is_rejected(extra: dict[str, Any]) -> None:
    with pytest.raises(shim.BadRequest):
        shim.parse_post(json.dumps({"text": TEXT, **extra}).encode())


@pytest.mark.parametrize(
    "body",
    [b"", b"x", b"[]", b'"x"', b"{}", b'{"text": "a", "text": "b"}', b"\xff\xfe"],
)
def test_bodies_that_are_not_one_object_are_rejected(body: bytes) -> None:
    with pytest.raises(shim.BadRequest):
        shim.parse_post(body)


def test_the_preview_url_must_be_in_the_text() -> None:
    with pytest.raises(shim.BadRequest):
        shim.parse_post(json.dumps({"text": "no link", "preview": PREVIEW}).encode())


# --- linking, the group, and its pin ------------------------------------------------------------


def test_an_unlinked_store_is_not_linked_and_never_starts_signal_cli(tmp_path: Path) -> None:
    rpc = FakeRpc([group()])
    car = sidecar(tmp_path, rpc)
    car.tick(1000.0)
    assert car.health() == (
        True,
        {"status": "ok", "linked": False, "state": "not linked", "group": "unknown"},
    )
    assert rpc.calls == []
    assert car.post({"message": TEXT}) == (503, {"outcome": "not_sent", "reason": "not_linked"})
    assert car.note_to_self()[0] == 503


@pytest.mark.parametrize(("accounts", "registered"), [(1, False), (2, True)])
def test_only_one_registered_account_counts_as_linked(
    tmp_path: Path, accounts: int, registered: bool
) -> None:
    link_store(tmp_path, accounts, registered)
    rpc = FakeRpc([group()])
    car = sidecar(tmp_path, rpc)
    car.tick(1000.0)
    assert not car.health()[1]["linked"] and rpc.calls == []


def test_signal_cli_does_not_start_while_a_link_is_under_way(tmp_path: Path) -> None:
    link_store(tmp_path)
    rpc = FakeRpc([group()])
    car = sidecar(tmp_path, rpc)
    with shim.link_lock(tmp_path) as free:
        assert free
        car.tick(1000.0)
        assert car.link_state == "linking" and rpc.calls == []
    car.tick(1005.0)
    assert car.link_state == "linked"


def test_the_group_is_found_by_exact_title_and_pinned(tmp_path: Path) -> None:
    others = [
        group("hazelst forecast", "low"),
        group("HazelSt Forecast ", "space"),
        group(gid="left", isMember=False),
        group(gid="ended", isTerminated=True),
        group(),
    ]
    car, rpc = linked(tmp_path, others)
    assert car.health()[1] == {
        "status": "ok",
        "linked": True,
        "state": "linked",
        "group": "found",
    }
    pin = tmp_path / "group.json"
    assert json.loads(pin.read_text()) == {"title": TITLE, "id": "gid-1"}
    assert stat.S_IMODE(pin.stat().st_mode) == 0o600
    # Renamed, with another group taking the title: still the pinned one.
    rpc.groups = [group("Renamed", "gid-1"), group(TITLE, "imposter")]
    car.tick(1000.0 + shim.GROUP_RECHECK_S)
    assert car.group_state == "found"
    car.post({"message": TEXT})
    assert rpc.calls[-1] == ("send", {"message": TEXT, "groupId": "gid-1"})


def test_an_ambiguous_title_is_an_error(tmp_path: Path) -> None:
    car, rpc = linked(tmp_path, [group(gid="a"), group(gid="b")])
    assert car.group_state == "ambiguous"
    assert car.post({"message": TEXT}) == (
        503,
        {"outcome": "not_sent", "reason": "group_ambiguous"},
    )
    assert "send" not in rpc.methods() and not (tmp_path / "group.json").exists()


def test_a_missing_group_asks_the_phone_to_sync_then_is_found(tmp_path: Path) -> None:
    car, rpc = linked(tmp_path, [group("Other", "x")])
    assert car.group_state == "missing"
    assert rpc.methods() == ["listAccounts", "listGroups", "sendSyncRequest"]
    assert car.post({"message": TEXT})[1]["reason"] == "group_missing"
    car.tick(1000.0 + shim.GROUP_RETRY_S)
    assert rpc.methods().count("sendSyncRequest") == 1  # at most every 10 minutes
    rpc.groups.append(group())
    car.tick(1000.0 + 2 * shim.GROUP_RETRY_S)
    assert car.group_state == "found"


def test_a_pinned_group_that_is_gone_is_never_replaced(tmp_path: Path) -> None:
    shim.write_pin(tmp_path, TITLE, "old")
    car, rpc = linked(tmp_path, [group()])
    assert car.group_state == "missing"
    assert car.post({"message": TEXT})[1]["reason"] == "group_missing"
    assert "send" not in rpc.methods()


def test_a_store_that_is_unlinked_later_stops_posting(tmp_path: Path) -> None:
    car, rpc = linked(tmp_path)
    link_store(tmp_path, registered=False)
    car.tick(2000.0)
    assert car.link_state == "not linked" and not rpc.up
    assert car.post({"message": TEXT})[1]["reason"] == "not_linked"


def test_an_account_that_does_not_load_is_unhealthy(tmp_path: Path) -> None:
    link_store(tmp_path)
    car = sidecar(tmp_path, FakeRpc([], accounts=0))
    car.tick(1000.0)
    healthy, body = car.health()
    assert not healthy and body["state"] == "account did not load"


# --- outcomes -------------------------------------------------------------------------------------


def failed(*types: str) -> dict[str, Any]:
    return {"response": results(*types)}


UNREGISTERED, IDENTITY = "UNREGISTERED_FAILURE", "IDENTITY_FAILURE"


@pytest.mark.parametrize(
    ("answer", "outcome", "reason"),
    [
        (shim.RpcDown(), "not_sent", "signal_cli_down"),
        (shim.RpcUnknown(), "unknown", "no_answer"),
        (shim.RpcError(-1, "not a member", None), "not_sent", "refused"),
        (shim.RpcError(-32603, "Failed (IOException)", None), "unknown", "send_error"),
        (shim.RpcError(-32603, "AuthorizationFailedException", None), "unknown", "unauthorized"),
        (shim.RpcError(-3, "io", None), "unknown", "send_error"),
        # Results that are not signal-cli's: no crash, and nothing is claimed.
        ({}, "unknown", "no_recipient_reached"),
        ([], "unknown", "no_recipient_reached"),
        ({"results": ["x"]}, "unknown", "no_recipient_reached"),
    ],
)
def test_send_outcomes_without_results(
    tmp_path: Path, answer: Any, outcome: str, reason: str
) -> None:
    car, rpc = linked(tmp_path)
    rpc.send_result = answer
    status, body = car.post({"message": TEXT})
    assert body == {"outcome": outcome, "reason": reason}
    assert status == {"not_sent": 503, "unknown": 504}[outcome]


@pytest.mark.parametrize(
    ("answer", "outcome", "counts"),
    [
        (results("SUCCESS", "SUCCESS"), "sent", (2, 0, 0)),
        # A partial success stays sent: a second send would duplicate it.
        (results("SUCCESS", "NETWORK_FAILURE"), "sent", (1, 1, 0)),
        (results("SUCCESS", UNREGISTERED), "sent", (1, 1, 0)),
        (results("SUCCESS"), "sent", (1, 0, 1)),
        # signal-cli drops the results when the sync to the own devices fails after the sends.
        (results(), "unknown", (0, 0, 2)),
        (shim.RpcError(-1, "x", failed(UNREGISTERED)), "unknown", (0, 1, 1)),
        (shim.RpcError(-1, "x", failed(UNREGISTERED, IDENTITY)), "not_sent", (0, 2, 0)),
        (shim.RpcError(-1, "x", failed(UNREGISTERED, "NETWORK_FAILURE")), "unknown", (0, 2, 0)),
        (shim.RpcError(-1, "x", failed(*["NETWORK_FAILURE"] * 2)), "unknown", (0, 2, 0)),
        (shim.RpcError(-1, "x", failed("NEW_FAILURE", UNREGISTERED)), "unknown", (0, 2, 0)),
        (shim.RpcError(-5, "rate", failed(*["RATE_LIMIT_FAILURE"] * 2)), "not_sent", (0, 2, 0)),
        (shim.RpcError(-4, "untrusted", failed(IDENTITY, IDENTITY)), "not_sent", (0, 2, 0)),
        (results(UNREGISTERED, UNREGISTERED), "not_sent", (0, 2, 0)),
    ],
)
def test_send_outcomes_and_counts(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    answer: Any,
    outcome: str,
    counts: tuple[int, int, int],
) -> None:
    car, rpc = linked(tmp_path)
    rpc.send_result = answer
    capfd.readouterr()
    status, body = car.post({"message": TEXT})
    assert body["outcome"] == outcome
    assert status == {"sent": 200, "not_sent": 503, "unknown": 504}[outcome]
    assert rpc.methods().count("send") == 1
    line = json.loads(capfd.readouterr().out)
    assert line.pop("ts")
    reached, not_reached, unreported = counts
    expected = {"reached": reached, "failed": not_reached, "unreported": unreported}
    assert line == {"event": "post", **body, **expected}


def test_a_group_of_only_the_owner_is_sent_with_no_results(tmp_path: Path) -> None:
    car, rpc = linked(tmp_path, [group(others=0)])
    rpc.send_result = results()
    assert car.post({"message": TEXT}) == (200, {"outcome": "sent"})


def test_the_member_count_follows_the_lookup(tmp_path: Path) -> None:
    car, rpc = linked(tmp_path)
    rpc.groups = [group(others=1)]
    car.tick(1000.0 + shim.GROUP_RECHECK_S)
    rpc.send_result = shim.RpcError(-1, "x", failed(UNREGISTERED))
    assert car.post({"message": TEXT})[1]["outcome"] == "not_sent"


def test_offline_is_known_before_the_send(tmp_path: Path) -> None:
    link_store(tmp_path)
    rpc = FakeRpc([group()])
    car = sidecar(tmp_path, rpc, reachable=False)
    car.tick(1000.0)
    assert car.post({"message": TEXT}) == (503, {"outcome": "not_sent", "reason": "offline"})
    assert "send" not in rpc.methods()


def test_note_to_self_is_a_fixed_text_to_no_group(tmp_path: Path) -> None:
    car, rpc = linked(tmp_path)
    assert car.note_to_self() == (200, {"outcome": "sent"})
    assert rpc.calls[-1] == ("send", {"message": shim.NOTE_TEXT, "noteToSelf": True})


# --- pictures ------------------------------------------------------------------------------------


def put_avatars(store: Path) -> Path:
    """What signal-cli stored before this was handled."""
    avatars = store / "avatars"
    avatars.mkdir(mode=0o700, exist_ok=True)
    avatars.chmod(0o700)
    for name in ("group-secret-id", "profile-secret-id", "contact-secret-id"):
        (avatars / name).write_bytes(b"picture")
    return avatars


def test_stored_pictures_go_before_signal_cli_starts(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    link_store(tmp_path)
    shim.write_pin(tmp_path, TITLE, "gid-1")
    (tmp_path / "attachments").mkdir()
    (tmp_path / "attachments" / "kept").write_text("kept")
    data = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    avatars = put_avatars(tmp_path)
    seen: list[list[str]] = []
    rpc = FakeRpc([group()])

    def start() -> FakeRpc:
        seen.append(os.listdir(avatars))
        return rpc

    car = shim.Sidecar(tmp_path, TITLE, start_rpc=start, reachable=lambda: True)
    car.tick(1000.0)
    assert seen == [[]] and car.group_state == "found"
    assert stat.S_IMODE(avatars.stat().st_mode) == 0o500
    after = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert {p: b for p, b in after.items() if p.name != ".link.lock"} == data
    out = capfd.readouterr().out
    assert json.loads(out.splitlines()[0])["count"] == 3 and "secret-id" not in out


def test_signal_cli_can_write_no_picture(tmp_path: Path) -> None:
    linked(tmp_path)
    with pytest.raises(PermissionError):
        (tmp_path / "avatars" / "group-x").write_bytes(b"picture")


def test_pictures_stored_during_a_lookup_go_at_the_next_tick(tmp_path: Path) -> None:
    car, _ = linked(tmp_path)
    avatars = put_avatars(tmp_path)
    car.tick(1005.0)
    assert os.listdir(avatars) == []
    assert stat.S_IMODE(avatars.stat().st_mode) == 0o500


def test_only_the_avatars_directory_itself_is_cleared(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    link_store(tmp_path)
    (tmp_path / "avatars").symlink_to(tmp_path / "data")
    car = sidecar(tmp_path, FakeRpc([group()]))
    car.tick(1000.0)
    car.tick(1005.0)
    assert (tmp_path / "data" / "accounts.json").exists()
    assert car.link_state == "linked" and car.group_state == "found"  # posting goes on
    assert capfd.readouterr().out.count("avatars_error") == 1
    (tmp_path / "avatars").unlink()
    avatars = put_avatars(tmp_path)
    (avatars / "link").symlink_to(tmp_path / "data" / "accounts.json")
    car.tick(1010.0)
    assert os.listdir(avatars) == []
    assert (tmp_path / "data" / "accounts.json").exists()


# --- over HTTP, and the logs ---------------------------------------------------------------------


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[Any, FakeRpc, int, int]]:
    car, rpc = linked(tmp_path)
    servers = [
        ThreadingHTTPServer(("127.0.0.1", 0), shim.handler(car, admin=admin))
        for admin in (False, True)
    ]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield car, rpc, servers[0].server_address[1], servers[1].server_address[1]
    for server in servers:
        server.shutdown()
        server.server_close()


def request(
    port: int, method: str, path: str, body: bytes | None = None
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def test_http_post_health_and_rejections(
    served: tuple[Any, FakeRpc, int, int], capfd: pytest.CaptureFixture[str]
) -> None:
    _, rpc, port, admin = served
    assert request(port, "GET", "/health")[1]["group"] == "found"
    body = json.dumps({"text": TEXT, "preview": PREVIEW}).encode()
    assert request(port, "POST", "/post", body) == (200, {"outcome": "sent"})
    sends = [p for m, p in rpc.calls if m == "send"]
    assert sends == [
        {
            "message": TEXT,
            "previewUrl": URL,
            "previewTitle": "Hazel St Forecast",
            "groupId": "gid-1",
        }
    ]
    extra = json.dumps({"text": TEXT, "recipient": "+15555550100"}).encode()
    assert request(port, "POST", "/post", extra)[0] == 400
    assert request(port, "POST", "/post", b"x" * 5000)[0] == 413
    assert request(port, "POST", "/post")[0] == 413
    for method, path in (("POST", "/"), ("POST", "/note-to-self"), ("GET", "/post")):
        assert request(port, method, path)[0] == 404
    assert request(admin, "POST", "/post", body)[0] == 404
    assert len([m for m in rpc.methods() if m == "send"]) == 1
    assert request(admin, "POST", "/note-to-self")[0] == 200
    out = capfd.readouterr()
    assert "Killington" not in out.out + out.err
    assert "+1555" not in out.out + out.err and "gid-1" not in out.out + out.err


FAKE_CLI = """#!{python}
import json, sys
print(json.dumps({{"method": "receive", "params": {{"message": "secret"}}}}), flush=True)
print("not json", flush=True)
for line in sys.stdin:
    asked = json.loads(line)
    print(json.dumps({{"method": "receive", "params": {{"id": asked["id"]}}}}), flush=True)
    if asked["method"] == "die":
        break
    if asked["method"] == "fail":
        reply = {{"error": {{"code": -1, "message": "User +15555550100 is not registered"}}}}
    else:
        reply = {{"result": asked["params"]}}
    print(json.dumps({{"id": asked["id"], **reply}}), flush=True)
"""


def test_rpc_drops_received_messages_and_reports_a_lost_answer(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "signal-cli"
    script.write_text(FAKE_CLI.format(python=sys.executable))
    script.chmod(0o755)
    rpc = shim.Rpc([str(script)])
    assert rpc.call("echo", {"a": 1}) == {"a": 1}
    with pytest.raises(shim.RpcError) as caught:
        rpc.call("fail", {})
    assert "+1555" not in str(caught.value)
    with pytest.raises(shim.RpcUnknown):
        rpc.call("die", {}, 10)
    rpc.stop()
    with pytest.raises(shim.RpcDown):
        rpc.call("echo", {})
    out = capfd.readouterr()
    assert out.out == "" and out.err == ""


def test_link_prints_the_uri_and_never_the_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "signal-cli"
    script.write_text(
        "#!/bin/sh\necho 'sgnl://linkdevice?uuid=u&pub_key=k'\n"
        "echo 'Associated with: +15555550100'\n"
    )
    script.chmod(0o755)
    monkeypatch.setattr(shim, "SIGNAL_CLI", str(script))
    monkeypatch.setattr(shim, "STORE", tmp_path)
    stdin, _open_end = os.pipe()
    assert shim.link(stdin) == 5  # the fake linked nothing
    assert capfd.readouterr().out == "uri sgnl://linkdevice?uuid=u&pub_key=k\nexpired\n"
    link_store(tmp_path)
    assert shim.link(stdin) == 3
    assert capfd.readouterr().out == "already-linked\n"


def test_link_ends_when_its_caller_goes_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "signal-cli"
    script.write_text("#!/bin/sh\nexec sleep 60\n")
    script.chmod(0o755)
    monkeypatch.setattr(shim, "SIGNAL_CLI", str(script))
    monkeypatch.setattr(shim, "STORE", tmp_path)
    stdin, open_end = os.pipe()
    os.close(open_end)
    assert shim.link(stdin) == 5
    assert capfd.readouterr().out == "expired\n"
