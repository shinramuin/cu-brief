# CU Brief

CU Brief is an independent desktop app for Central University students. The dashboard shows deadlines, assessments, and the calendar. Open an entry to read its instructions, review lesson materials, or open saved originals. A local Python reader imports LMS, Time, and Yandex Mail and Calendar into SQLite. The Rust desktop interface supports Russian and English.

## Install from a release

Download the package for your computer from [Releases](https://github.com/shinramuin/cu-brief/releases). Extract it into a writable folder in your home directory. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) first. The launcher uses the lockfile to install a private Python environment on first use. This requires internet access. You can reopen it offline to read your archive.

| System | Download | Start |
| --- | --- | --- |
| Debian, Ubuntu, Fedora or Arch Linux, x86-64 | `cu-brief-linux-x86_64.tar.gz` | Run `./cu-brief` in the extracted folder |
| NixOS, x86-64 | `cu-brief-linux-x86_64.tar.gz` | Run `nix-shell nixos.nix --run ./cu-brief` in the extracted folder |
| Windows 10/11, x64, NTFS volume | `cu-brief-windows-x86_64.zip` | Extract all files, then open `CU Brief.cmd` |
| macOS 15+ on Apple Silicon | `cu-brief-macos-arm64.tar.gz` | Open `CU Brief.command` in Terminal |
| macOS 15+ on Intel | `cu-brief-macos-x86_64.tar.gz` | Open `CU Brief.command` in Terminal |

The desktop binaries are unsigned. The Linux build uses glibc 2.35 or later and requires a graphical desktop with X11 or Wayland, an OpenGL/Vulkan or software graphics stack, and an unlocked Secret Service keyring. Windows uses Windows Credential Manager. macOS uses your login Keychain. Automatic system appearance monitoring and the extended accessibility adapter currently target GNOME/Linux.

On **Intel macOS**, the pinned cryptography dependency builds from source on first launch. Install the Xcode Command Line Tools, Rust, and OpenSSL 3 beforehand. With Homebrew, use `brew install rust openssl@3`. [Dependency build instructions](https://cryptography.io/en/latest/installation/).

### NixOS

The binary archive includes a Nix shell with the native dynamic loader, Python and Chromium. Start it with the command in the table above. For a source build, use a graphical session with an unlocked Secret Service keyring and a configured nixpkgs channel. From the source checkout run:

```sh
nix-shell --run 'uv sync --frozen && apps/desktop/launch'
```

The shell uses the Nix Python and Chromium. The first launch compiles the desktop using Cargo. Later launches reuse the optimized build. This works from the source checkout as well. Optional local OCR and speech readers are described in `infra/readers.nix`.

## Connect your own account

1. Open **Sources** and start CU sign-in. Complete the university's sign-in and 2FA in the browser. The app checks each connected service. A service may request a new session when it expires.
2. Select the import scope and the content you want, then refresh. You can read text, retain originals, and request a full history or a new-entries scan.
3. Open **My day** or **Assessments**. Select an entry to see its details and the available files.

Sign-in uses an installed Chrome, Chromium, or Windows Edge. Set `CU_CHROME` to an executable path to choose a browser. Alternatively, in the extracted package, run `uv run --frozen playwright install chromium`. The app uses the Playwright Node runtime; an external Node.js is a fallback. Telegram needs separate setup. Enable Handlog only if you have permission to mirror its content.

Time automatically syncs the active public and private channels you belong to and all accessible direct messages and group chats, including muted chats and chats hidden from the sidebar. Channel changes take effect on refresh. Earlier records from excluded channels stay on disk and are omitted from ordinary searches.

## Local access

From the package or source directory:

```sh
uv run --frozen cu-brief status
uv run --frozen cu-brief search "deadline"
uv run --frozen cu-brief read 1
```

For agent access, configure your MCP client to launch the installed `cu-brief` executable with the single argument `mcp`, using stdio. The executable is in `.venv/bin/` on Unix or `.venv\Scripts\` on Windows. The desktop and MCP can use the same local archive. Give this access only to a client you trust with your academic records. Remote AI providers used by that client may receive returned text. Time message delivery requires human review in the native window. Put the desktop executable on PATH or set `CU_BRIEF_DESKTOP` in the MCP client's environment for draft review.

| System | Default archive |
| --- | --- |
| Linux | `$XDG_DATA_HOME/cu-brief` or `~/.local/share/cu-brief` |
| macOS | `~/Library/Application Support/cu-brief` |
| Windows | `%LOCALAPPDATA%\cu-brief` |

`CU_BRIEF_HOME` overrides the archive directory. `CU_PROXY` optionally configures a proxy. `CU_COURSEWORK_HOME` opts into matching local coursework filenames for assignment checklists. Originals need a filesystem with hard-link support. Treat the archive and files as private.

Use `uv run --frozen cu-brief sync --saved-files --content ocr` to retry failed extraction on saved originals offline. Use `--source time` to limit the scope, or `--content all` to include speech. Use `save-files` first for missing originals.

## Development

The source launcher checks the locked Cargo build on each run. Packaged launchers use the included desktop binary. Keep the release allowlist in `packaging/reader-files.txt` in sync with runtime Python modules and the sign-in script. The bundle tests check completeness and reject redirected files.

```sh
uv sync --frozen
uv run --frozen python -m unittest discover -s tests
cargo test --locked --manifest-path apps/desktop/Cargo.toml
cargo build --release --locked --manifest-path apps/desktop/Cargo.toml
```

CU Brief's app code is [MIT licensed](LICENSE). Bundled fonts have their own notices under `apps/desktop/assets/`. The binary packages include third-party notices. Course materials belong to their respective owners.
