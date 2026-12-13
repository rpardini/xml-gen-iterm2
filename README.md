# xml-gen-iterm2

Generates [iTerm2 Dynamic Profiles](https://iterm2.com/documentation-dynamic-profiles.html) from a compact XML file:
ssh logins (multi-user, tailnet, bastion chains), picocom serial consoles reached through another host, Oracle OCI
instance consoles, and wake-on-LAN.

```sh
uv run xml-gen-iterm2                       # finds iterm2-profiles.xml (see below), writes ~/Library/Application Support/iTerm2/DynamicProfiles/nxcp.json
uv run xml-gen-iterm2 my.xml -o out.json    # explicit paths
uv run xml-gen-iterm2 --check               # diff against the existing output, exit 1 if it'd change
uv run xml-gen-iterm2 --stdout --no-tree    # JSON to stdout
uv run xml-gen-iterm2 --lan maresias        # pretend to be somewhere else (or --lan none)
```

Without a CONFIG argument, the first `iterm2-profiles.xml` that exists is used: in Dropbox
(`~/Library/CloudStorage/Dropbox/`, then `~/Dropbox/`), then in the current directory. The path it reads from is
logged on every run, along with a warning if a lower-priority copy exists and differs.

Every run prints a tree of what was parsed, where you are, and which profiles each host produces.

## Format

See [`examples/example.xml`](examples/example.xml) for a working example of every feature.

```xml
<profiles>
  <defaults user="root" ssh-opts="..." ssh-auth-sock="~/.gnupg/S.gpg-agent.ssh" wol-cmd="wakeonlan"/>
  <lan id="home">                                 <!-- organizational only -->
    <group name="Home" users="root alice" tags="x">
      <group name="bench" port="2222">             <!-- tag "Home/bench" = iTerm2 submenu -->
        <host name="Board" ip="192.0.2.10" tailnet="100.64.0.10" mac="00:11:22:33:44:55" tags="y">
          <ssh name="Board runner" user="runner" port="22222"/>
          <serial dev="/dev/ttyUSB0" baud="1500000">
            <host name="Other board" ip="192.0.2.11"/>
          </serial>
          <host name="VM behind Board" ip="10.0.0.5"/>
          <oci-console connection="ocid1.instanceconsoleconnection..." instance="ocid1.instance..."/>
        </host>
      </group>
    </group>
  </lan>
</profiles>
```

| Element         | Attributes                                                                          | Generates                                                    |
|-----------------|-------------------------------------------------------------------------------------|--------------------------------------------------------------|
| `<defaults>`    | `user` (root), `ssh-opts`, `ssh-auth-sock` (used by OCI consoles), `wol-cmd`        | nothing                                                      |
| `<lan>`         | `id`, `subnets` (space-separated CIDRs)                                             | nothing itself; drives location-aware routing (below)        |
| `<group>`       | `name`, `user`/`users`, `port`, `tags`                                              | nested names are joined with `/` into the first tag; the other attributes are inherited |
| `<host>`        | `name`, `ip` and/or `tailnet`, `user`/`users`, `port`, `tags`, `mac`, `wol`, `tmux`, `id`, `hypervisor` + `virsh-domain`, `hotkey`, `hotkey-user`, `style`, `ipv6`, `note` | one ssh profile per user × address                           |
| `<ssh>`         | `name`, `user`, `port`                                                              | one extra ssh profile per address                            |
| `<serial>`      | `dev` (or `port` inside `<usb>`/`<hub>`), `baud`, `user`, `args`, `name`            | `<target> serial via <host>`: `ssh -t host` + picocom wrapper |
| `<usb>`, `<hub>` | `<usb controller>` in a `<host>`; `<hub port name>` nested to any depth            | nothing itself; builds the by-path `dev` of the `<serial port>`s inside |
| `<local>`       | `name` (Local), `hotkey`, `style`, `tags`, `kube`, `lima`, `colima`, `machine-ref`; only directly under `<profiles>` | a plain local login-shell profile (tag `local`)              |
| `<vms>`         | none; in a `<host>`, at most one, holding `<vm name flavor user port>`; written by `<local machine-ref>` | user, root and tmux ssh profiles per VM and address          |
| `<oci-console>` | `connection` + `instance`, or `paste` (the raw string from OCI's web console)       | `<host> CONSOLE` (tag `ociConsole`)                          |

Rules:
- **Users**: with more than one user, the user is appended to the profile name.
- **tailnet**: generates an extra `<name> tailnet` profile, tagged `tailnet`. A host can be tailnet-only.
- **`wol="true"`** (needs `mac` and a LAN `ip`): generates `<name> WOL`, which runs `wol-cmd`, waits for the ssh
  port, then connects (tag `wol`). It isn't allowed on hosts behind a bastion. A `mac` without `wol` is metadata only.
  iTerm2 doesn't run commands through your login shell, so give `wol-cmd` a full path such as
  `/opt/homebrew/bin/wakeonlan`.
- **`tmux="true"`**: generates `<name> tmux` (per user and address, tag `tmux`) for iTerm2's tmux integration. It
  runs `ssh -t` and then `tmux -CC` on the most recently attached tmux session, adding a new window to it (a new
  iTerm2 tab) on every attach. With no session yet, it creates one named after the host (lowercased, eg. `my-box`).
  Detaching closes the gateway tab instead of reattaching. Lima/Colima VMs get the same automatically (below).
  To hide the gateway tab, use iTerm2's Settings → General → tmux → "Automatically bury the tmux client session
  after connecting". The badge shows the host (or VM) and the tmux window name, but tmux tabs only use the
  generated profile if "Use 'tmux' profile rather than profile of the connecting session" (on by default) is
  unchecked there; otherwise they all share iTerm2's `tmux` profile, and get no badge.
- **`<host>` inside `<host>`**: the parent is used as a bastion via `ProxyCommand`, and deeper nesting chains the
  bastions. A nested host inherits its enclosing *group's* users, port and tags, not the parent host's.
- **libvirt VMs**: put `id="…"` on the hypervisor host, and `hypervisor="<that id>" virsh-domain="<domain>"` on the
  VM's host. This adds `<vm> console via <hypervisor>`, which runs `virsh console` over `ssh -t` as the hypervisor's
  first user, reaching it through its own bastions or tailnet (tag `virsh`). The VM's own ssh profiles stay direct.
  Ids are unique across the file.
- **Hotkeys**: `hotkey="F12"` (`F1`–`F20`, optionally `cmd+`/`opt+`/`ctrl+`/`shift+`) turns a profile into an iTerm2
  hotkey window. On a `<host>` it goes on the main profile: the first user on the first address. `hotkey-user` picks
  another user. `style="quake"` (the default) drops a full-width window from the top at 40% height; `style="window"`
  uses your normal window. Hotkey windows auto-hide when they lose focus, and animate. Using the same hotkey twice is
  an error. On Mac laptop and Magic keyboards, F-keys are media keys unless "Use F1, F2, etc. keys as standard
  function keys" is on, and F13 and above only exist on extended keyboards.
- **Kubernetes contexts**: `<local kube="~/.kube/config ~/.kube/*.yaml">` (paths or globs; relative ones resolve
  against the XML file) adds a `<local> k8s context <ctx>` profile for every context found, with tags `local`, `k8s`
  and the context as badge. A context name that appears in two files gets the file name appended. Each profile runs
  `/usr/bin/env KUBECONTEXT=<ctx> KUBECONFIG=<overlay>:<kubeconfig> <your login shell> -l`.
  - **Why the overlay:** kubectl, k9s and helm ignore `KUBECONTEXT`, so the context is actually pinned by a tiny
    overlay file containing only `current-context`, listed first in `KUBECONFIG`.
  - **Where overlays live:** the generator writes them to `~/.kube/iterm2/` (`<defaults kube-overlay-dir="…">`
    overrides it), only when it writes the output (not with `--stdout` or `--check`), and removes stale ones.
  - **Safety:** your kubeconfigs are only read, never written, and their contents are never logged.
  - **Re-run** the generator after adding or removing contexts.
- **Lima and Colima VMs**: `<local lima="true" colima="true">` (both default `false`) adds two ssh profiles for every
  VM, found with `limactl list --json` (Colima: `LIMA_HOME=~/.colima/_lima`, instances `colima` and
  `colima-<profile>`): `<local> lima <vm>` as the VM's normal user and `<local> lima <vm> root` (tags `local`,
  `lima`, `root`), plus `<local> lima <vm> tmux` as the normal user (tag `tmux`, see `tmux="true"`; the new session
  is named after the VM). Colima names are `<local> colima default` / `<local> colima <profile>`.
  - The ssh commands are built from `limactl list --json` (`sshAddress`, `sshLocalPort`, `IdentityFile`,
    `config.user.name`), not from Lima's ssh.config. Both forward the agent and X11 (`ForwardAgent`, `ForwardX11`,
    `ForwardX11Trusted`), and use Lima's host key handling and `ControlMaster=no`, so every profile opens a new
    connection (with multiplexing, a root login would silently reuse the user's session).
  - **User:** `ssh … -i <Lima key> -o IdentitiesOnly=yes -p <port> <user>@127.0.0.1`.
  - **Root:** `ssh … -i <Lima key> -p <port> root@127.0.0.1`, without `IdentitiesOnly`, so your agent keys are offered
    too. Lima only authorizes its key for the normal user, so the guest must authorize one of them for root, eg. a
    Lima `provision` script (`mode: system`) running `ssh-import-id gh:<you>`.
  - **Stopped VMs** keep their profiles if their ssh port is fixed (`ssh.localPort`, eg. `limactl start
    --ssh-port`), so they're there while VMs are still starting at login. A VM with a random port (`localPort: 0`, as
    Colima's) only gets profiles while running.
  - **ssh config:** the generator also writes `~/.ssh/config.d/lima` (`<defaults lima-ssh-config="…">` overrides
    it), only when it writes the output (not with `--stdout` or `--check`). It has a `Host lima-<vm>` (the VM's own
    hostname) and `Host lima-<vm>-root` per fixed-port VM, with the same options as the profiles, so `ssh lima-<vm>`
    and other tools work by name, eg. IntelliJ's remote development (host `lima-<vm>`, "OpenSSH config and
    authentication agent"). Random-port VMs are left out, since their port changes on every start. Add it once, near
    the top of `~/.ssh/config` (before any `Host *`): `Include ~/.ssh/config.d/lima`.
  - **Re-run** the generator after creating or deleting VMs, or starting random-port ones. A missing `limactl` only
    logs a warning.
  - **From other machines:** `<local machine-ref="<host name>">` says this machine *is* that `<host>`. When the
    generator runs here (one of the host's `ip`/`tailnet` addresses is local), it rewrites that host's `<vms>` in the
    XML with every VM that publishes a port on the Mac's `0.0.0.0` (the first non-ignored single-port
    `portForwards` rule with `hostIP: 0.0.0.0`, eg. a second sshd on guest `127.0.0.1:2222`). VMs without one are
    left out. The XML is shared (Dropbox), so every machine then gets `<host> lima <vm>`, `<host> lima <vm> root`, `<host> lima <vm> tmux`,
    and their ` tailnet` twins (tags: the host's, `lima`, `root`, `tmux`, `tailnet`), reached like the host's other logins
    with the default `ssh-opts` (your agent, not Lima's key, so the guest must authorize your keys for its user
    too). On the host itself you get these as well as the `<local>` ones.
    - Only the `<vms>` element is replaced (added as the host's last child if missing); the rest of the file is kept
      byte for byte, and the file is only written when it changes, and never with `--stdout` or `--check`
      (`--check` exits 1 if it would change). Elsewhere `<vms>` is only read: don't edit it by hand.
- **Serial sessions** close when picocom quits normally, rather than restarting. picocom locks the port, so the
  wrapper checks for a busy device first (`fuser`), shows who holds it, and waits for Enter. It also waits for Enter
  if picocom fails, so the error stays visible. virsh consoles behave the same way: they close on Ctrl+], and wait
  for Enter if the console is already attached elsewhere or the domain isn't running.
- **`<serial>`**: this is the console of *another* board, cabled to this host's USB-serial adapter. picocom runs on this
  host. The serial node wraps the target board's `<host>`, which gets its own ssh profiles and can't nest further. A
  board without network uses `name=` instead.
- **USB hubs**: rather than repeating long `/dev/serial/by-path/...` paths, describe the USB tree once. `<usb
  controller="platform-xhci-hcd.1.auto">` holds `<hub port="N">`s (nested to any depth) and `<serial port="N">`s,
  and each serial's dev becomes `/dev/serial/by-path/<controller>-usb-0:<port.port...>:1.0-port0`. So
  `<usb controller="C"><hub port="2"><serial port="3" .../></hub></usb>` is `C-usb-0:2.3:1.0-port0`. A port can be
  used only once per hub. Read the controller and ports off `ls /dev/serial/by-path/` on the host. Multi-UART
  adapters (other than `:1.0-port0`) and `by-id` paths still use `dev=`.
- **GUIDs**: a uuid5 of the profile name, so they stay stable when you reorder entries. Duplicate names are an error.
- `ipv6` and `note` are metadata only.

### Location-aware routing

The generator checks this machine's own addresses against each `<lan subnets="...">` to work out which LAN you're
in. `--lan ID|none` overrides that. For hosts in a LAN that has subnets but isn't the current one ("away"):
- **Bastion hops and serial adapters** use the host's `tailnet` address when it has one, so things nested behind a
  tailnet-enabled box keep working from anywhere. A hop reached over the tailnet restarts the chain.
- **Direct LAN-IP and WOL profiles** are still generated, but are dimmed and marked `(away)` in the tree. A bastion
  hop with no tailnet route is flagged `⚠ unreachable from here?`.
- **Profile names, and so GUIDs, never depend on location**; only commands do. Re-run after you move.

A host's own `tailnet` profile always connects directly, even when nested. A LAN without `subnets` (for example
cloud hosts on public IPs) is never away. Common subnets like `192.168.0.0/24` can wrongly match in hotels or
cafés; use `--lan none` there. Unknown elements or attributes are errors, reported with line numbers.

## Development

```sh
uv sync
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest
UPDATE_GOLDEN=1 uv run pytest    # regenerate tests/expected/example.json after intentional output changes
```
