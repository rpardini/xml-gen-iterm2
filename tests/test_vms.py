from __future__ import annotations

import ipaddress
import json
import shlex
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from xml_gen_iterm2.cli import main
from xml_gen_iterm2.lima import discover_all
from xml_gen_iterm2.model import Host, VmEntry
from xml_gen_iterm2.parse import ConfigError, parse_bytes
from xml_gen_iterm2.render import render, tmux_script, walk_hosts
from xml_gen_iterm2.vms import COMMENT, splice_vms, sync_targets
from xml_gen_iterm2.where import Address

DEV = VmEntry("dev", "lima", "tester", 61235)
ARM = VmEntry("colima-arm", "colima", "tester", 61300)
RANGED = VmEntry("ranged", "lima", "tester", 61236)
HERE: list[tuple[str, Address]] = [("en0", ipaddress.ip_address("192.0.2.30"))]


def _inst(name: str, forwards: list[dict[str, object]]) -> dict[str, object]:
    return {
        "name": name,
        "status": "Running",
        "sshAddress": "127.0.0.1",
        "sshLocalPort": 61335,
        "IdentityFile": "/lima/_config/user",
        "config": {"user": {"name": "tester"}, "ssh": {"localPort": 61335}, "portForwards": forwards},
    }


_IGNORE_ALL = {"guestIP": "0.0.0.0", "guestPortRange": [1, 65535], "hostIP": "127.0.0.1", "ignore": True}


@pytest.fixture
def fake_limactl(monkeypatch: pytest.MonkeyPatch) -> None:
    insts = [
        _inst("dev", [{"guestPort": 2222, "hostIP": "0.0.0.0", "hostPort": 61235}, _IGNORE_ALL]),
        _inst("ranged", [{"guestPortRange": [2222, 2222], "hostIP": "0.0.0.0", "hostPortRange": [61236, 61236]}]),
        _inst("local-only", [{"guestPort": 80, "hostIP": "127.0.0.1", "hostPort": 8080}, _IGNORE_ALL]),
        _inst("ignored", [{"guestPort": 2222, "hostIP": "0.0.0.0", "hostPort": 61237, "ignore": True}]),
    ]

    def run(cmd: list[str], env: dict[str, str], **_: object) -> subprocess.CompletedProcess[str]:
        out = "" if env.get("LIMA_HOME") else "\n".join(json.dumps(i) for i in insts)
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(subprocess, "run", run)


DOC = """\
<?xml version="1.0" encoding="UTF-8"?>
<profiles>
    <local name="Local" machine-ref="Mac" lima="true"/>  <!-- keep me -->
    <lan id="home" subnets="192.0.2.0/24">
        <group name="work">
            <host name="Mac" ip="192.0.2.30" tailnet="100.64.0.30" user="alice">
                <ssh name="Mac runner" port="2222"/>
            </host>
            <host name="Other" ip="192.0.2.31"/>
        </group>
    </lan>
</profiles>
"""


def _block(indent: str, *rows: str) -> str:
    inner = "".join(f"{indent}    {r}\n" for r in rows)
    return f"<vms>{COMMENT}\n{inner}{indent}</vms>" if rows else f"<vms>{COMMENT}</vms>"


DEV_ROW = '<vm name="dev" flavor="lima" user="tester" port="61235"/>'
ARM_ROW = '<vm name="colima-arm" flavor="colima" user="tester" port="61300"/>'


def _host(doc: str, name: str) -> Host:
    return next(h for h, _chain, _away in walk_hosts(parse_bytes(doc.encode())) if h.name == name)


def test_splice_inserts_as_last_child() -> None:
    out = splice_vms(DOC.encode(), "Mac", (DEV,)).decode()
    pad = " " * 16
    assert out == DOC.replace(
        '"2222"/>\n            </host>', f'"2222"/>\n{pad}{_block(pad, DEV_ROW)}\n            </host>'
    )
    assert parse_bytes(out.encode())  # still valid


def test_splice_replaces_existing_block_only() -> None:
    once = splice_vms(DOC.encode(), "Mac", (DEV, ARM))
    twice = splice_vms(once, "Mac", (DEV,))
    assert twice == splice_vms(DOC.encode(), "Mac", (DEV,))
    assert splice_vms(twice, "Mac", (DEV,)) == twice  # stable
    empty = splice_vms(twice, "Mac", ()).decode()
    assert f"{' ' * 16}{_block('')}\n            </host>" in empty
    assert splice_vms(empty.encode(), "Mac", (DEV,)) == twice


def test_splice_self_closing_and_one_line_hosts() -> None:
    out = splice_vms(DOC.encode(), "Other", (DEV,)).decode()
    pad = " " * 16
    assert f'<host name="Other" ip="192.0.2.31">\n{pad}{_block(pad, DEV_ROW)}\n            </host>\n' in out
    one_line = DOC.replace('<host name="Other" ip="192.0.2.31"/>', '<host name="Other" ip="192.0.2.31"></host>')
    out = splice_vms(one_line.encode(), "Other", (ARM,)).decode()
    assert f'<host name="Other" ip="192.0.2.31">\n{pad}{_block(pad, ARM_ROW)}\n            </host>\n' in out
    assert _host(out, "Other").vms == (ARM,)


def test_splice_unknown_host() -> None:
    with pytest.raises(ConfigError, match="no <host name='Nope'>"):
        splice_vms(DOC.encode(), "Nope", ())


def test_remote_port_and_sync_targets(fake_limactl: None) -> None:
    cfg = parse_bytes(DOC.encode())
    lima = discover_all(cfg)
    assert {vm.name: vm.remote_port for vm in lima["Local"]} == {
        "dev": 61235,
        "ranged": 61236,
        "local-only": None,
        "ignored": None,
    }
    assert sync_targets(cfg, lima, HERE) == {"Mac": (DEV, RANGED)}
    tailnet = [("utun4", ipaddress.ip_address("100.64.0.30"))]
    assert sync_targets(cfg, lima, tailnet).keys() == {"Mac"}
    elsewhere = [("en0", ipaddress.ip_address("192.0.2.99"))]
    assert sync_targets(cfg, lima, elsewhere) == {}  # another machine: <vms> is read-only


def test_vm_profiles() -> None:
    cfg = parse_bytes(splice_vms(DOC.encode(), "Mac", (DEV, ARM)))
    profiles = {p.name: p for p in render(cfg, "home") if p.name.startswith("Mac ")}
    assert list(profiles) == [
        "Mac tailnet",  # the host's own login (plus "Mac")
        "Mac runner",
        "Mac runner tailnet",
        "Mac lima dev",
        "Mac lima dev tailnet",
        "Mac lima dev root",
        "Mac lima dev root tailnet",
        "Mac lima dev tmux",
        "Mac lima dev tmux tailnet",
        "Mac colima arm",
        "Mac colima arm tailnet",
        "Mac colima arm root",
        "Mac colima arm root tailnet",
        "Mac colima arm tmux",
        "Mac colima arm tmux tailnet",
    ]
    assert profiles["Mac lima dev"].command.endswith(" -p 61235 tester@192.0.2.30")
    assert profiles["Mac lima dev root tailnet"].command.endswith(" -p 61235 root@100.64.0.30")
    assert profiles["Mac lima dev root tailnet"].tags == ("work", "lima", "root", "tailnet")
    assert profiles["Mac colima arm"].badge == "arm"
    tmux = profiles["Mac lima dev tmux tailnet"]
    assert tmux.command.endswith(f" -t -p 61235 tester@100.64.0.30 {shlex.quote(tmux_script('dev'))}")
    assert tmux.tags == ("work", "lima", "tmux", "tailnet") and tmux.badge == "dev tailnet\n\\(tab.tmuxWindowName)"
    away = {p.name: p for p in render(cfg, None)}
    assert away["Mac lima dev"].away and not away["Mac lima dev tailnet"].away


@pytest.mark.parametrize(
    ("doc", "error"),
    [
        (DOC.replace('machine-ref="Mac"', 'machine-ref="Nope"'), "no host has that name"),
        (DOC.replace('name="Other"', 'name="Mac"'), "several hosts have that name"),
        (DOC.replace(' lima="true"', ""), 'machine-ref needs lima="true"'),
        (DOC.replace("<ssh ", '<vms><vm name="x" flavor="docker" user="u" port="1"/></vms><ssh '), "flavor='docker'"),
        (DOC.replace("<ssh ", '<vms><vm name="x" flavor="lima" user="u"/></vms><ssh '), "'port'"),
        (DOC.replace("<ssh ", "<vms/><vms/><ssh "), "only one <vms>"),
    ],
)
def test_errors(doc: str, error: str) -> None:
    with pytest.raises(ConfigError, match=error):
        parse_bytes(doc.encode())


def test_cli_writes_xml_only_in_write_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_limactl: None) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr("xml_gen_iterm2.cli.local_addresses", lambda: HERE)
    xml = tmp_path / "config.xml"
    xml.write_text(DOC)
    xml.chmod(0o644)
    out = tmp_path / "profiles.json"
    runner = CliRunner()

    result = runner.invoke(main, [str(xml), "--stdout", "--no-tree"])
    assert result.exit_code == 0, result.output
    assert "Mac lima dev tailnet" in result.stdout  # rendered from the synced XML...
    assert xml.read_text() == DOC  # ...but not written
    assert runner.invoke(main, [str(xml), "-o", str(out), "--check", "--no-tree"]).exit_code == 1
    assert xml.read_text() == DOC and not out.exists()

    assert runner.invoke(main, [str(xml), "-o", str(out), "--no-tree"]).exit_code == 0
    assert xml.read_bytes() == splice_vms(DOC.encode(), "Mac", (DEV, RANGED))
    assert xml.stat().st_mode & 0o777 == 0o644  # not mkstemp's 0600
    assert runner.invoke(main, [str(xml), "-o", str(out), "--check", "--no-tree"]).exit_code == 0  # stable
