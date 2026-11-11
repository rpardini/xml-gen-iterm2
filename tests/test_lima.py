from __future__ import annotations

import json
import shlex
import subprocess

import pytest

from xml_gen_iterm2.lima import SSH_CONFIG_HEADER, discover_all, ssh_config
from xml_gen_iterm2.model import Kind
from xml_gen_iterm2.parse import ConfigError, parse_bytes
from xml_gen_iterm2.render import render, tmux_script


def _vm(name: str, status: str = "Running", port: int = 60022, *, fixed: bool = False) -> dict[str, object]:
    return {
        "name": name,
        "status": status,
        "sshAddress": "127.0.0.1",
        "sshLocalPort": port,
        "IdentityFile": "/lima/_config/user",
        "config": {"user": {"name": "tester"}, "ssh": {"localPort": port if fixed else 0}},
    }


@pytest.fixture
def fake_limactl(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Canned `limactl list --json`; records LIMA_HOME of each call."""
    homes: list[str | None] = []
    by_home = {
        None: [
            *(_vm("dev", port=61235, fixed=True), _vm("fixed", "Stopped", 61236, fixed=True)),
            _vm("random", "Stopped", 0),
            *(_vm("colima-bogus"), _vm("no-port", port=0)),
        ],
        "colima": [_vm("colima"), _vm("colima-arm"), _vm("other")],
    }

    def run(cmd: list[str], env: dict[str, str], **_: object) -> subprocess.CompletedProcess[str]:
        home = env.get("LIMA_HOME")
        homes.append(home)
        insts = by_home["colima" if home and home.endswith("/.colima/_lima") else None]
        return subprocess.CompletedProcess(cmd, 0, "\n".join(json.dumps(i) for i in insts), "")

    monkeypatch.setattr(subprocess, "run", run)
    return homes


def _cfg(attrs: str) -> str:
    return f'<profiles><local name="Local" {attrs}/></profiles>'


def test_profiles_for_vms(fake_limactl: list[str | None]) -> None:
    cfg = parse_bytes(_cfg('lima="true" colima="true"').encode())
    profiles = {p.name: p for p in render(cfg, None, None, discover_all(cfg))}
    assert [n for n in profiles if n != "Local"] == [
        "Local lima dev",
        "Local lima dev root",
        "Local lima dev tmux",
        "Local lima fixed",  # stopped, but with a fixed port
        "Local lima fixed root",
        "Local lima fixed tmux",
        "Local lima colima-bogus",
        "Local lima colima-bogus root",
        "Local lima colima-bogus tmux",
        "Local colima default",
        "Local colima default root",
        "Local colima default tmux",
        "Local colima arm",
        "Local colima arm root",
        "Local colima arm tmux",
    ]
    user, root = profiles["Local lima dev"], profiles["Local lima dev root"]
    assert user.command.endswith(" -o IdentitiesOnly=yes -p 61235 tester@127.0.0.1")
    assert root.command.endswith(" -i /lima/_config/user -p 61235 root@127.0.0.1")  # agent keys offered too
    for p in (user, root):
        words = p.command.split()
        assert "-F" not in words and "ControlMaster=no" in words and "ControlPath=none" in words
        assert {"ForwardAgent=yes", "ForwardX11=yes", "ForwardX11Trusted=yes"} <= set(words)
    assert "root" in root.tags and "root" not in user.tags and "lima" in user.tags
    tmux = profiles["Local lima dev tmux"]
    assert (
        tmux.kind is Kind.TMUX
        and tmux.tags == ("local", "lima", "tmux")
        and tmux.badge == "dev\n\\(tab.tmuxWindowName)"
    )
    assert tmux.command == f"{user.command.replace(' -p ', ' -t -p ')} {shlex.quote(tmux_script('dev'))}"
    assert "tmux -CC new -s colima &&" in profiles["Local colima default tmux"].command  # = its hostname


def test_ssh_config(fake_limactl: list[str | None]) -> None:
    cfg = parse_bytes(_cfg('lima="true" colima="true"').encode())
    text = ssh_config(discover_all(cfg))
    assert text.startswith(SSH_CONFIG_HEADER)
    hosts = [line.split()[1] for line in text.splitlines() if line.startswith("Host ")]
    # only fixed ports: not colima-bogus nor Colima's (random port), even though they get profiles
    assert hosts == ["lima-dev", "lima-dev-root", "lima-fixed", "lima-fixed-root"]
    user, root = text.split("\nHost ")[1:3]
    assert "  Port 61235\n" in user and "  User tester\n" in user and "  IdentitiesOnly yes\n" in user
    assert '  IdentityFile "/lima/_config/user"\n' in user and "  ForwardAgent yes\n" in user
    assert "  User root\n" in root and "IdentitiesOnly" not in root  # agent keys offered too


def test_ssh_config_without_vms() -> None:
    assert ssh_config({}) == SSH_CONFIG_HEADER


def test_off_by_default(fake_limactl: list[str | None]) -> None:
    cfg = parse_bytes(_cfg("").encode())
    assert discover_all(cfg) == {}
    assert fake_limactl == []


def test_missing_limactl_is_not_fatal(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object, **__: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", boom)
    assert discover_all(parse_bytes(_cfg('lima="true"').encode())) == {}


def test_bad_bool() -> None:
    with pytest.raises(ConfigError):
        parse_bytes(_cfg('lima="yes"').encode())
