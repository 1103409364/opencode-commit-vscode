# OpenCode Commit

Generate a Git commit message from the staged diff with the `opencode` CLI.

The plugin reads `git diff --cached` through `winc/run`, sends the assembled prompt to `opencode` on standard input and displays the cleaned result on its page. Winc has no API for writing into the Git commit message box, so the page keeps the result editable and offers a Copy button for the local system clipboard.

## Usage

- Click the status bar button to open the OpenCode Commit page.
- Press `Ctrl+Alt+G` (`Cmd+Alt+G` on macOS) or use the repository / project menu to generate immediately.
- Use the page buttons to generate, cancel or copy the message. Edit the message before copying if needed.

## Requirements

- Python 3 on `PATH`
- `git` and the `opencode` CLI available on the workspace host
- A local clipboard helper for Copy: `wl-copy` (Wayland), `xclip`/`xsel` (X11), `pbcopy` (macOS) or `clip` (Windows). When none is available, select the text on the page and copy it manually.

## Packaging

The main process is `${plugin:dir}/main.py`; `core.py` is included through `main.files`. Winc loads `locales/*.json` automatically.

## Platforms

macOS, Linux and Windows (the host that runs Winc must provide Python 3 and the clipboard helper).
