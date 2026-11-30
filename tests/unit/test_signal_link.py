"""scripts/signal_link.py against a fake ssh: the code is shown, replaced, and removed."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = "sgnl://linkdevice?uuid=secret&pub_key=secret"

FAKE_SSH = """#!/bin/sh
for last; do :; done
if [ "$last" = status ]; then
  echo '{"linked": true, "state": "linked", "group": "GROUP"}'; exit 0
fi
n=$(cat "$FAKE_DIR/count" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "$FAKE_DIR/count"
echo "uri CODE&n=$n"
sleep 0.3
if [ $n -ge LINK_AT ]; then echo linked; else echo expired; fi
"""


def run(
    tmp_path: Path, *, link_at: int, group: str = "found", minutes: str = "1", uri: bool = True
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    temp = tmp_path / "tmp"
    temp.mkdir()
    ssh = FAKE_SSH.replace("CODE", CODE).replace("LINK_AT", str(link_at)).replace("GROUP", group)
    if not uri:
        ssh = ssh.replace('echo "uri', ': "')
    scripts = {
        "ssh": ssh,
        # Records the code it was given (by stdin, never in its arguments).
        "qrencode": '#!/bin/sh\ncase "$*" in *sgnl*) exit 9;; esac\n'
        'for out; do :; done\ncat > "$out"; cat "$out" >> "$FAKE_DIR/drawn"; '
        'echo >> "$FAKE_DIR/drawn"\n',
        "open": '#!/bin/sh\necho "$1" >> "$FAKE_DIR/opened"\nls -ld "$(dirname "$1")" > '
        '"$FAKE_DIR/mode"\n',
    }
    for name, text in scripts.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "TMPDIR": str(temp),
        "FAKE_DIR": str(tmp_path),
    }
    script = str(ROOT / "scripts" / "signal_link.py")
    return subprocess.run(
        [sys.executable, script, "--minutes", minutes],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_a_fresh_code_replaces_an_expired_one_and_nothing_is_left(tmp_path: Path) -> None:
    result = run(tmp_path, link_at=2)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "drawn").read_text().split() == [f"{CODE}&n=1", f"{CODE}&n=2"]
    assert len((tmp_path / "opened").read_text().split()) == 1  # the page swaps the image
    assert (tmp_path / "mode").read_text().startswith("drwx------")
    assert "linked: yes; group: found" in result.stdout
    assert "secret" not in result.stdout + result.stderr
    assert list((tmp_path / "tmp").iterdir()) == []


def test_a_link_that_gives_no_code_opens_nothing_and_says_so(tmp_path: Path) -> None:
    result = run(tmp_path, link_at=99, minutes="0.01", uri=False)
    assert result.returncode == 1
    assert "gave no code" in result.stdout
    assert not (tmp_path / "opened").exists()


def test_it_stops_at_the_time_limit_with_the_code_removed(tmp_path: Path) -> None:
    result = run(tmp_path, link_at=99, minutes="0.02")
    assert result.returncode == 1
    assert "not linked; run the same command again" in result.stdout
    assert list((tmp_path / "tmp").iterdir()) == []
