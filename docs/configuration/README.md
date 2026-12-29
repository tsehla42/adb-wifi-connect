# Configuration

All ways to configure adb-wifi-connect.

## Configuration precedence

```
real environment variable  >  ./.env  >  ~/.config/awc/.env
```

The tool reads `.env` files at startup (`load_env`), but never overrides
variables already present in the environment. Only `AWC_*` keys are
imported from files.

## Environment variables

| Variable | Required | Default | Meaning |
|----------|----------|---------|---------|
| `AWC_DEFAULT_IP` | no | *(none)* | Read in two places: prefills the `--direct` IP prompt, and the `flow.connect()` Python entry falls back to it after failed mDNS discovery (unset → failure reported instead of a guessed address). The no-arg `awc` CLI does **not** read it when discovery finds nothing — it waits for a QR scan or exits with failure. |

`.env` example (tracked as `.env.example`; your real `.env` is gitignored):

```dotenv
# Prefills the --direct IP prompt; flow.connect() (Python API) falls back
# to it after failed discovery. The no-arg awc CLI does not read it when
# discovery finds nothing (QR wait or failure).
AWC_DEFAULT_IP=192.168.1.100
```

```bash
# Equivalent, straight from the shell:
export AWC_DEFAULT_IP=192.168.1.100
```

## CLI flags

| Flag | Description |
|------|-------------|
| `--ip IP` | Device IP — skips discovery (single-device mode) |
| `--port N` | Connection port; requires `--ip` or `--direct`. Skips mDNS port discovery and scanning. Ignored with `--watch --ip` |
| `--skip-pair` | Skip pairing (phone already paired) |
| `--manual` | Force manual 6-digit pairing (no QR) |
| `--wait` | Keep the Enter prompt even for a single Connected phone. Ready and Unpaired phones prompt by default on a TTY |
| `--all` | Connect to every discovered device without selection or Enter confirmation, even with one phone or `--wait`. Pairing may still require input |
| `-l`, `--list` | List discovered devices and exit — `awc -l` is the shorthand agents should reach for. A connected phone's row ends in its adb serial (use it with `adb -s`); phones adb has connected are listed even when mDNS misses them |
| `-v`, `--verbose` | With `-l` (`awc -lv`): under each row, the phone's live adb serials (incl. the mDNS-form duplicate), mDNS short name and connect port |
| `--direct [IP[:PORT] [CODE]]` | Manual/remote path: no discovery, no QR. Connect-first by address; pairs only when unreachable (guided) or immediately when a code is given. `--direct` values come **last**; conflicts with `--ip`; composes with `--port` (connection port), `--watch`, `--debug` |
| `--watch` | Reconnect forever until Ctrl+C (pairs when needed) |
| `--on-connect CMD` | Shell command run after each successful connect; device in `$AWC_TARGET`. `awc` waits for it and stops it after 60 seconds — end long-running commands with `&` |
| `--qr auto\|sixel\|ascii` | QR rendering mode (default `ascii`; `auto` probes for Sixel — DA1 can advertise Sixel without rendering). Inside the multi-device selector the QR is always redrawn as ASCII art (a Sixel image can't be repainted in curses) |
| `--adb-path PATH` | Path to the adb executable (default: `adb` on PATH) |
| `--debug` | DEBUG logging: adb pair, connect, disconnect and identity commands with results, mDNS events |
| `--describe SERIAL…` | For scripts: print `SERIAL<TAB>Name (model) · SERIAL` per already-connected adb serial (`ip:port` or mDNS form) and exit — stdout carries nothing else; an unreadable phone comes back as its bare serial |

Selection semantics: checkboxes reflect **desired state** — checked
devices get connected, checked-already stay, unchecked-but-connected
devices are disconnected (by exact serial — `Disconnected:` lines only
for serials adb really removed). Numbered input only adds phones;
connected rows stay selected. Status column priority:
**Connected → Ready → Unpaired → Not connected**. Ready means the phone
advertises `_adb-tls-connect`; pairing with this PC may still be needed.

**Script change:** with piped stdin, one disconnected phone now causes
plain `awc` to exit 1 with guidance. Use `awc --all` to opt in or
`awc --ip IP --skip-pair` for a known, already-paired target.

Exit codes:

- `0` — success, an empty selection, or a batch where at least one phone
  connected.
- `1` — no devices found, Ctrl+C before connecting, or no phone connected
  (including a failed `--ip` connection).
- `2` — invalid arguments, including `--port` without `--ip` or `--direct`.

Examples:

```bash
awc --watch --on-connect 'scrcpy -s $AWC_TARGET &'   # keep connected, launch scrcpy
awc --qr auto                           # pixel QR when terminal supports Sixel
awc --adb-path "/opt/android-sdk/platform-tools/adb"
```

## Optional extras

| Extra | Installs | Enables |
|-------|----------|---------|
| `qr` | `qrcode` | terminal QR generation |
| `mdns` | `zeroconf` | automatic device/port discovery |
| `sixel` | `sixel`, `qrcode[pil]` | pixel-perfect Sixel QR |
| `all` | everything | full feature set |

With none installed, `awc` lists only phones adb already has connected.
Use `awc --direct` or `--ip` to pair or connect others with a pairing code.
Without `qrcode`, the QR is replaced by its raw `QR data` text.

```bash
uv tool install --editable ".[all]"
```

## Cross-platform notes

| Platform | Status | Notes |
|----------|--------|-------|
| Linux | full | curses checkbox UI, Enter-to-manual during QR wait, Sixel where the terminal supports it |
| macOS | full | Same as Linux; iTerm2 3.5+ renders Sixel |
| Windows | works | Numbered selection instead of curses; QR wait polls stdin readiness (`msvcrt.kbhit` — `select()` cannot watch stdin there); point `--adb-path` at `adb.exe` if it is not on PATH; `--on-connect` runs in `cmd.exe`, so use `%AWC_TARGET%` and `start` |

`adb` must be on PATH (or given via `--adb-path`) on every platform.
