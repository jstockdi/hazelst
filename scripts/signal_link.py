#!/usr/bin/env python3
"""Link frank's Signal sidecar to the owner's Signal account. Run on the Mac:

    python3 scripts/signal_link.py

It starts the link inside the sidecar over SSH, draws the one-time code as a QR
image in a private temporary folder, and opens a page that shows it. Scan it with
the phone: Signal > Settings > Linked devices > +. A fresh code replaces each one
that expires (about two minutes), for up to 45 minutes. The code is a credential:
it is never printed, and the folder is removed at the end, whatever the end is.

Needs SSH access to frank (the Mac's Tailscale on `battlecreek.work`) and qrencode.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SIDECAR = ("docker", "exec", "-i", "hazelst-signal", "python", "/app/shim.py")
WAITS = {
    "expired": "the code expired; getting a fresh one",
    "no-code": "signal-cli in the sidecar gave no code; trying again",
    "unreachable": "frank or the sidecar does not answer; trying again",
}
PAGE = """<!doctype html><meta charset="utf-8"><title>Hazel St link</title>
<body style="font:16px system-ui;text-align:center;margin-top:8vh">
<p>Signal &gt; Settings &gt; Linked devices &gt; +</p>
<img id="qr" width="360" height="360" alt="" style="visibility:hidden">
<p id="note">Getting a code&hellip;</p>
<script>
const qr = document.getElementById("qr"), note = document.getElementById("note");
qr.onload = () => { qr.style.visibility = "visible"; note.textContent = "Scan with the phone."; };
qr.onerror = () => { qr.style.visibility = "hidden";
  note.textContent = "No code now: linked, expired, or getting the next one."; };
setInterval(() => { qr.src = "qr.png?" + Date.now(); }, 1500);
</script>
"""


def say(text: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def ssh(host: str) -> list[str]:
    options = ("BatchMode=yes", "ConnectTimeout=10", "ServerAliveInterval=15")
    return ["ssh", "-T", *(part for option in options for part in ("-o", option)), host]


def draw(uri: str, folder: Path) -> None:
    """Write the code as qr.png, replacing the last one in one step. The URI goes by stdin."""
    partial = folder / "qr.png.partial"
    subprocess.run(
        ["qrencode", "-t", "PNG", "-s", "8", "-m", "4", "-o", str(partial)],
        input=uri.encode(),
        check=True,
        stderr=subprocess.DEVNULL,
    )
    os.replace(partial, folder / "qr.png")


def link_once(host: str, folder: Path, deadline: float, opened: bool) -> tuple[str, bool]:
    """One code: (`linked` | `already-linked` | `expired` | `no-code` | `busy` |
    `unreachable`, opened)."""
    proc = subprocess.Popen(
        [*ssh(host), *SIDECAR, "link"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    result, drawn = "unreachable", False
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            word, _, rest = line.strip().partition(" ")
            if word == "uri":
                draw(rest, folder)
                drawn = True
                if not opened:
                    subprocess.run(["open", str(folder / "index.html")], check=False)
                    opened = True
                say("a code is showing; waiting for the phone")
            elif word:
                result = word
            if time.monotonic() > deadline:
                break
    finally:
        (folder / "qr.png").unlink(missing_ok=True)
        assert proc.stdin is not None
        proc.stdin.close()  # ends the link in the sidecar if it is still waiting
        proc.terminate()
        proc.wait()
    return ("no-code" if result == "expired" and not drawn else result), opened


def wait_for_group(host: str, seconds: float) -> dict[str, object]:
    status: dict[str, object] = {}
    end = time.monotonic() + seconds
    while True:
        found = subprocess.run(
            [*ssh(host), *SIDECAR, "status"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            status = json.loads(found.stdout)
        except ValueError:
            status = {}
        if status.get("group") == "found" or time.monotonic() > end:
            return status
        time.sleep(5)


def stop(signum: int, frame: object) -> None:
    raise SystemExit(130)


def main() -> int:
    parser = argparse.ArgumentParser(description="Link the Signal sidecar on frank.")
    parser.add_argument("--host", default="frank")
    parser.add_argument("--minutes", type=float, default=45.0)
    args = parser.parse_args()
    if shutil.which("qrencode") is None:
        print("qrencode is needed: brew install qrencode", file=sys.stderr)
        return 2
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    os.umask(0o077)
    deadline = time.monotonic() + args.minutes * 60
    folder = Path(tempfile.mkdtemp(prefix="hazelst-link-"))  # 0700
    result, opened = "expired", False
    try:
        (folder / "index.html").write_text(PAGE)
        while time.monotonic() < deadline:
            result, opened = link_once(args.host, folder, deadline, opened)
            if result in {"linked", "already-linked"}:
                break
            say(WAITS.get(result, result))
            pause = 2.0 if result == "expired" else 15.0
            time.sleep(min(pause, max(0.0, deadline - time.monotonic())))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if result not in {"linked", "already-linked"}:
        say("not linked; run the same command again")
        return 1
    say(result)
    status = wait_for_group(args.host, 120)
    say(f"linked: {'yes' if status.get('linked') else 'no'}; group: {status.get('group')}")
    if status.get("group") != "found":
        say("post once in the group from the phone, then check again (hosting-frank.md)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
