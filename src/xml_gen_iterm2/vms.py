"""`<local machine-ref="<host>">`: the Lima/Colima VMs found here are written into that host's `<vms>`, in the XML.

The XML is shared between machines (Dropbox), so the other machines get profiles for these VMs too, reached over the
host's LAN/tailnet addresses. Only the machine that *is* the host (one of its addresses is local) rewrites `<vms>`;
everywhere else it's just read. Only the `<vms>` element is replaced; every other byte of the file is kept.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from xml.parsers import expat
from xml.sax.saxutils import quoteattr

from xml_gen_iterm2.lima import LimaDiscovery
from xml_gen_iterm2.model import Config, Host, VmEntry
from xml_gen_iterm2.parse import ConfigError
from xml_gen_iterm2.render import walk_hosts
from xml_gen_iterm2.where import Address

COMMENT = "<!-- written by xml-gen-iterm2 from limactl on this host (<local machine-ref>); don't edit -->"
_INDENT = "    "

Targets = dict[str, tuple[VmEntry, ...]]  # host name -> its VMs


def is_this_machine(host: Host, addrs: list[tuple[str, Address]]) -> bool:
    mine = {ip for _iface, ip in addrs}
    return any(a is not None and ipaddress.ip_address(a) in mine for a in (host.ip, host.tailnet))


def sync_targets(config: Config, lima: LimaDiscovery, addrs: list[tuple[str, Address]]) -> Targets:
    """For each `<local machine-ref>` naming a host that is this machine: its VMs reachable from other machines."""
    hosts = {host.name: host for host, _chain, _away in walk_hosts(config)}
    out: Targets = {}
    for loc in config.locals:
        if loc.machine_ref is None or not is_this_machine(hosts[loc.machine_ref], addrs):
            continue
        vms = lima.get(loc.name, ())
        out[loc.machine_ref] = tuple(
            VmEntry(vm.name, vm.flavor, vm.user, vm.remote_port) for vm in vms if vm.remote_port
        )
    return out


def sync_xml(data: bytes, targets: Targets) -> bytes:
    for host_name, vms in targets.items():
        data = splice_vms(data, host_name, vms)
    return data


@dataclass
class _Spans:
    """Byte offsets in the document, found by `_find`."""

    host_start: int = -1  # the host's `<`
    host_end: int | None = None  # its `</host`; None when self-closing (`<host .../>`)
    vms: tuple[int, int] | None = None  # the whole `<vms>...</vms>` (or `<vms/>`), end exclusive


def _tag_end(data: bytes, start: int) -> int:
    """Offset just past the `>` closing the tag that starts at `start` (attribute values may contain `>`)."""
    quote = None
    for i in range(start, len(data)):
        c = data[i : i + 1]
        if quote:
            quote = None if c == quote else quote
        elif c in {b'"', b"'"}:
            quote = c
        elif c == b">":
            return i + 1
    raise ConfigError(f"unterminated tag at byte {start}")


def _find(data: bytes, host_name: str) -> _Spans:
    parser = expat.ParserCreate()
    spans = _Spans()
    stack: list[tuple[str, int]] = []  # (tag, start offset)
    in_host = -1  # depth of the matching <host>, -1 outside it

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal in_host
        if tag == "host" and attrs.get("name", "").strip() == host_name:
            in_host, spans.host_start = len(stack), parser.CurrentByteIndex
        stack.append((tag, parser.CurrentByteIndex))

    def end(tag: str) -> None:
        nonlocal in_host
        _, begin = stack.pop()
        here = parser.CurrentByteIndex
        empty = not data.startswith(b"</", here)  # expat reports `<x/>`'s end just past the `/>`
        if tag == "vms" and len(stack) == in_host + 1 and in_host >= 0:
            spans.vms = (begin, here if empty else _tag_end(data, here))
        if len(stack) == in_host:
            spans.host_end, in_host = (None if empty else here), -1

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(data, True)
    except expat.ExpatError as e:
        raise ConfigError(f"XML syntax error: {e}") from e
    if spans.host_start < 0:
        raise ConfigError(f"no <host name={host_name!r}> to write <vms> into")
    return spans


def _line_indent(data: bytes, offset: int) -> tuple[int, str]:
    """(start of `offset`'s line, its leading whitespace)."""
    line = data.rfind(b"\n", 0, offset) + 1
    head = data[line:offset].decode()
    return line, head[: len(head) - len(head.lstrip())]


def vms_xml(vms: tuple[VmEntry, ...], indent: str) -> str:
    """The `<vms>` element, its first line unindented (it goes where the old one started)."""
    rows = "".join(
        f"{indent}{_INDENT}<vm name={quoteattr(vm.name)} flavor={quoteattr(vm.flavor)} user={quoteattr(vm.user)}"
        f' port="{vm.port}"/>\n'
        for vm in vms
    )
    return f"<vms>{COMMENT}\n{rows}{indent}</vms>" if rows else f"<vms>{COMMENT}</vms>"


def splice_vms(data: bytes, host_name: str, vms: tuple[VmEntry, ...]) -> bytes:
    """`data` with the `<vms>` of `<host name=host_name>` replaced by `vms` (added as its last child if missing)."""
    spans = _find(data, host_name)
    if spans.vms is not None:
        begin, end = spans.vms
        _line, indent = _line_indent(data, begin)
        return data[:begin] + vms_xml(vms, indent).encode() + data[end:]

    _line, host_indent = _line_indent(data, spans.host_start)
    indent = host_indent + _INDENT
    block = vms_xml(vms, indent)
    if spans.host_end is None:  # `<host .../>` -> `<host ...>` + block + `</host>`
        tag_end = _tag_end(data, spans.host_start)
        open_tag = data[spans.host_start : tag_end - 2].rstrip() + b">"
        new = f"\n{indent}{block}\n{host_indent}</host>".encode()
        return data[: spans.host_start] + open_tag + new + data[tag_end:]
    line, _before = _line_indent(data, spans.host_end)
    if data[line : spans.host_end].strip():  # `</host>` shares its line with something else
        return data[: spans.host_end] + f"\n{indent}{block}\n{host_indent}".encode() + data[spans.host_end :]
    return data[:line] + f"{indent}{block}\n".encode() + data[line:]
