"""Main process of the OpenCode Commit Winc code plugin.

Winc talks to this script with JSON-RPC 2.0 over stdin/stdout, framed with
Content-Length headers.  The plugin keeps the settings, prompt, cleanup and
error semantics of the VS Code extension and shows the result on a Winc page
because Winc has no API to write into the Git commit message box directly.
"""

import asyncio
import json
import os
import shutil
import sys
import threading

from core import (
    MAX_FIELD_CHARS,
    MAX_NOTIFY_CHARS,
    PAGE_ID,
    build_prompt,
    candidate_commands,
    clean_message,
    clipboard_commands,
    clip_chars,
    first_error_line,
    normalize_settings,
    strip_ansi,
    timeout_error_text,
)

INPUT_ID = "message"
STATUS_ID = "status"
GENERATE_ID = "generate"
CANCEL_ID = "cancel"
COPY_ID = "copy"

UI = {
    "en": {
        "heading": "OpenCode Commit Message",
        "subtitle": "Generate a Git commit message from staged changes, then copy it into the Git commit box.",
        "input_label": "Commit message",
        "placeholder": "The generated commit message appears here. You can edit it before copying.",
        "tip": "Winc cannot write directly into the Git commit box. Click Copy, then paste the message into Git. Press Ctrl+Alt+G to generate.",
        "button_generate": "Generate",
        "button_cancel": "Cancel",
        "button_copy": "Copy",
        "tooltip_generate": "Generate a commit message from the staged diff",
        "tooltip_cancel": "Cancel the running generation",
        "tooltip_copy": "Copy the message to the system clipboard",
        "status_ready": "Ready. Stage your changes, then click Generate.",
        "status_generating": "Generating commit message from staged changes…",
        "status_done": "Commit message generated. Review it, then click Copy and paste it into the Git commit box.",
        "status_cancelled": "Generation cancelled.",
        "status_error": "OpenCode Commit: {detail}",
        "status_no_staged": "There are no staged changes to describe. Stage changes with git add first.",
        "status_copied": "Commit message copied to the clipboard.",
        "status_copy_failed": "Could not write to the system clipboard. Select the message and copy it manually.",
        "status_empty_copy": "There is no commit message to copy.",
        "notify_done_no_page": "Commit message ready: {subject}. Open the OpenCode Commit page to view and copy it.",
        "notify_no_staged": "OpenCode Commit: there are no staged changes to describe.",
        "notify_copied": "Commit message copied to the clipboard.",
        "notify_copy_failed": "Could not copy to the system clipboard. Select the message on the page and copy it manually.",
        "notify_empty_copy": "There is no commit message to copy.",
        "notify_already_generating": "A commit message is already being generated. Wait for it to finish or cancel it first.",
    },
    "zh": {
        "heading": "OpenCode 提交信息",
        "subtitle": "根据暂存区改动生成 Git 提交信息，然后复制并粘贴到 Git 提交框。",
        "input_label": "提交信息",
        "placeholder": "生成的提交信息会出现在这里，复制前可以继续修改。",
        "tip": "Winc 无法直接写入 Git 提交框。点击「复制」后粘贴到 Git 的提交信息输入框；按 Ctrl+Alt+G 可快速生成。",
        "button_generate": "生成",
        "button_cancel": "取消",
        "button_copy": "复制",
        "tooltip_generate": "根据暂存区 diff 生成提交信息",
        "tooltip_cancel": "取消正在进行的生成",
        "tooltip_copy": "把提交信息复制到系统剪贴板",
        "status_ready": "就绪。暂存改动后点击「生成」。",
        "status_generating": "正在根据暂存区改动生成提交信息…",
        "status_done": "提交信息已生成。检查并按需修改，然后点击「复制」粘贴到 Git 提交框。",
        "status_cancelled": "已取消生成。",
        "status_error": "OpenCode Commit: {detail}",
        "status_no_staged": "没有暂存的改动可描述。请先用 git add 暂存改动。",
        "status_copied": "提交信息已复制到剪贴板。",
        "status_copy_failed": "无法写入系统剪贴板。请选中提交信息并手动复制。",
        "status_empty_copy": "没有可复制的提交信息。",
        "notify_done_no_page": "提交信息已生成：{subject}。打开 OpenCode Commit 页面查看并复制。",
        "notify_no_staged": "OpenCode Commit: 没有暂存的改动可描述。",
        "notify_copied": "提交信息已复制到剪贴板。",
        "notify_copy_failed": "无法复制到系统剪贴板，请选中页面上的提交信息手动复制。",
        "notify_empty_copy": "没有可复制的提交信息。",
        "notify_already_generating": "正在生成提交信息，请等待完成或先取消。",
    },
}

STATE = {
    "settings": normalize_settings({}),
    "locale": "en-US",
    "workspace": None,
    "folders": [],
    "message": "",
    "status_text": "",
    "status_tone": "info",
    "generating": False,
    "task": None,
    "gen_seq": 0,
    "open_tabs": set(),
    "exit": False,
}

WRITE_LOCK = threading.Lock()
EOF = object()


class CommitError(Exception):
    def __init__(self, message, stderr=""):
        super().__init__(message)
        self.message = message
        self.stderr = stderr


class GenerationCancelled(Exception):
    pass


class RunFailure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def log_line(text):
    print(text, file=sys.stderr, flush=True)


def send(payload):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    frame = b"Content-Length: %d\r\n\r\n" % len(body) + body
    with WRITE_LOCK:
        try:
            sys.stdout.buffer.write(frame)
            sys.stdout.buffer.flush()
        except (BrokenPipeError, OSError):
            pass


def send_notification(method, params):
    send({"jsonrpc": "2.0", "method": method, "params": params})


def current_ui(key, **kwargs):
    language = str(STATE.get("locale") or "").lower()
    table = UI["zh"] if language.startswith("zh") else UI["en"]
    template = table.get(key) or UI["en"].get(key, key)
    return template.format(**kwargs) if kwargs else template


def notify(message, error=False):
    text = clip_chars(" ".join(str(message).split()), MAX_NOTIFY_CHARS).strip()
    if not text:
        return
    params = {"message": text}
    if error:
        params["level"] = "error"
    send_notification("winc/notify", params)


def read_frame(stream):
    length = None
    saw_header = False
    while True:
        line = stream.readline()
        if not line:
            return EOF
        line = line.strip()
        if not line:
            if saw_header:
                break
            continue
        saw_header = True
        name, sep, value = line.partition(b":")
        if sep and name.strip().lower() == b"content-length":
            try:
                length = int(value.strip())
            except ValueError:
                length = None
    if length is None or length < 0:
        return None
    data = stream.read(length)
    if len(data) < length:
        return EOF
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        log_line("[winc] invalid JSON message: %s" % err)
        return None


class WincClient:
    def __init__(self):
        self.next_id = 1
        self.pending = {}

    async def run(self, argv, stdin="", timeout=60.0):
        rid = self.next_id
        self.next_id += 1
        future = asyncio.get_running_loop().create_future()
        self.pending[rid] = future
        send(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "winc/run",
                "params": {"argv": list(argv), "stdin": stdin, "timeout": float(timeout)},
            }
        )
        try:
            message = await future
        except asyncio.CancelledError:
            self.cancel(rid)
            raise
        finally:
            self.pending.pop(rid, None)
        if not isinstance(message, dict):
            raise RunFailure(-32603, "invalid response from Winc")
        error = message.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            text = error.get("message") or "Winc run failed"
            if code == -32800:
                raise GenerationCancelled()
            raise RunFailure(code, text)
        result = message.get("result")
        return result if isinstance(result, dict) else {}

    def resolve(self, message):
        rid = message.get("id")
        future = self.pending.get(rid)
        if future is not None and not future.done():
            future.set_result(message)
            return True
        return False

    def cancel(self, rid):
        self.pending.pop(rid, None)
        send({"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": rid}})

    def cancel_all(self):
        for rid in list(self.pending):
            self.cancel(rid)


client = WincClient()


def location_path(value):
    if not isinstance(value, dict):
        return None
    path = value.get("path")
    if isinstance(path, str) and path:
        return path
    remote = value.get("remote")
    if isinstance(remote, dict):
        remote_path = remote.get("path")
        if isinstance(remote_path, str) and remote_path:
            return remote_path
    return None


def workspace_path():
    return location_path(STATE.get("workspace"))


def parent_path(path):
    if "\\" in path:
        trimmed = path.rstrip("\\/")
        index = trimmed.rfind("\\")
        if index > 1:
            return trimmed[:index]
        if index == 0:
            return "\\"
    trimmed = path.rstrip("/")
    if "/" in trimmed:
        parent = trimmed.rsplit("/", 1)[0]
        return parent or "/"
    return os.path.dirname(path)


def repo_hint(context):
    if not isinstance(context, dict):
        return None, False
    repository = location_path(context.get("repository"))
    if repository:
        return repository, True
    path = location_path(context)
    if path:
        return path, False
    return None, False


def error_detail(error):
    if isinstance(error, CommitError):
        return first_error_line(error.message, error.stderr)
    return first_error_line(str(error) or error.__class__.__name__)


def log_error(error, detail):
    log_line("[error] %s" % detail)
    if isinstance(error, CommitError) and error.stderr:
        text = strip_ansi(error.stderr).strip()
        if text:
            log_line(text)


async def run_git(repo, args, timeout=60.0):
    argv = ["git"]
    if repo:
        argv.extend(["-C", repo])
    argv.extend(args)
    try:
        result = await client.run(argv, timeout=timeout)
    except GenerationCancelled:
        raise
    except RunFailure as error:
        if error.code == -32010:
            raise CommitError(
                "permission denied to run git: %s" % first_error_line(error.message)
            )
        raise CommitError(first_error_line(error.message))
    if result.get("timedOut"):
        raise CommitError(timeout_error_text(timeout))
    code = result.get("code")
    if code != 0:
        stderr = result.get("stderr") or ""
        shown = "null" if code is None else code
        detail = first_error_line("git exited with code %s" % shown, stderr)
        raise CommitError(detail, stderr=stderr)
    return result.get("stdout") or ""


async def git_toplevel(path):
    output = await run_git(path, ["rev-parse", "--show-toplevel"])
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        raise CommitError("no Git repository in the current workspace.")
    return lines[-1]


async def resolve_repo_root(hint, trusted=False):
    if hint:
        if trusted:
            return hint
        try:
            return await git_toplevel(hint)
        except CommitError:
            parent = parent_path(hint)
            if parent and parent != hint:
                try:
                    return await git_toplevel(parent)
                except CommitError:
                    pass
            raise
    workspace = workspace_path()
    if workspace:
        return await git_toplevel(workspace)
    return await git_toplevel(None)


async def run_opencode(prompt, settings):
    candidates = candidate_commands(settings["command"])
    args = list(settings["args"])
    if settings["agent"]:
        args.extend(["--agent", settings["agent"]])
    if settings["model"]:
        args.extend(["--model", settings["model"]])
    timeout = settings["timeoutSeconds"]
    for command in candidates:
        argv = [command] + args
        try:
            result = await client.run(argv, stdin=prompt, timeout=timeout)
        except GenerationCancelled:
            raise
        except RunFailure as error:
            if error.code == -32010:
                raise CommitError(
                    "permission denied to run %s: %s"
                    % (command, first_error_line(error.message))
                )
            if error.code == -32007:
                continue
            raise CommitError(first_error_line(error.message))
        if result.get("timedOut"):
            raise CommitError(timeout_error_text(timeout))
        code = result.get("code")
        if code == 0:
            return result.get("stdout") or ""
        stderr = result.get("stderr") or ""
        shown = "null" if code is None else code
        raise CommitError("opencode exited with code %s" % shown, stderr=stderr)
    tried = ", ".join(candidates)
    raise CommitError(
        'could not find the opencode executable (tried: %s). '
        'Set the plugin\'s "command" setting to its absolute path.' % tried
    )


def display_message():
    return clip_chars(STATE.get("message") or "", MAX_FIELD_CHARS)


def button_node(ident, text, disabled=False, primary=False, tooltip=""):
    node = {
        "type": "button",
        "id": ident,
        "text": text,
        "disabled": bool(disabled),
    }
    if primary:
        node["primary"] = True
    if tooltip:
        node["tooltip"] = tooltip
    return node


def status_node():
    text = STATE.get("status_text") or current_ui("status_ready")
    return {
        "type": "text",
        "id": STATUS_ID,
        "text": clip_chars(text, MAX_FIELD_CHARS),
        "tone": STATE.get("status_tone") or "info",
    }


def build_nodes():
    generating = bool(STATE.get("generating"))
    return [
        {"type": "heading", "text": current_ui("heading")},
        {"type": "text", "text": current_ui("subtitle"), "muted": True},
        {
            "type": "input",
            "id": INPUT_ID,
            "value": display_message(),
            "multiline": True,
            "label": current_ui("input_label"),
            "placeholder": current_ui("placeholder"),
        },
        {
            "type": "box",
            "direction": "row",
            "gap": 8,
            "children": [
                button_node(
                    GENERATE_ID,
                    current_ui("button_generate"),
                    disabled=generating,
                    primary=True,
                    tooltip=current_ui("tooltip_generate"),
                ),
                button_node(
                    CANCEL_ID,
                    current_ui("button_cancel"),
                    disabled=not generating,
                    tooltip=current_ui("tooltip_cancel"),
                ),
                button_node(
                    COPY_ID,
                    current_ui("button_copy"),
                    tooltip=current_ui("tooltip_copy"),
                ),
            ],
        },
        status_node(),
        {"type": "separator"},
        {"type": "text", "text": current_ui("tip"), "muted": True},
    ]


def send_update(node_id, node):
    if not STATE["open_tabs"]:
        return
    send_notification(
        "winc/update",
        {"page": PAGE_ID, "id": node_id, "node": node},
    )


def update_status_node():
    send_update(STATUS_ID, status_node())


def update_controls():
    sending = bool(STATE.get("generating"))
    send_update(
        GENERATE_ID,
        button_node(
            GENERATE_ID,
            current_ui("button_generate"),
            disabled=sending,
            primary=True,
            tooltip=current_ui("tooltip_generate"),
        ),
    )
    send_update(
        CANCEL_ID,
        button_node(
            CANCEL_ID,
            current_ui("button_cancel"),
            disabled=not sending,
            tooltip=current_ui("tooltip_cancel"),
        ),
    )


def update_ui(include_input=False):
    if not STATE["open_tabs"]:
        return
    if include_input:
        send_notification(
            "winc/setInput",
            {"page": PAGE_ID, "id": INPUT_ID, "value": display_message()},
        )
    update_status_node()
    update_controls()


def set_status(text, tone):
    STATE["status_text"] = text
    STATE["status_tone"] = tone
    update_status_node()


def send_render(tab=None):
    params = {"page": PAGE_ID, "nodes": build_nodes()}
    if isinstance(tab, int):
        params["tab"] = tab
    send_notification("winc/render", params)


async def copy_to_clipboard(text):
    for argv in clipboard_commands():
        if shutil.which(argv[0]) is None:
            continue
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(process.communicate(text.encode("utf-8")), timeout=5)
        except asyncio.CancelledError:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            raise
        except Exception:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                    await process.wait()
                except Exception:
                    pass
            continue
        if process.returncode == 0:
            return True
    return False


async def copy_current_message():
    text = STATE.get("message") or ""
    if not text.strip():
        set_status(current_ui("status_empty_copy"), "warning")
        if not STATE["open_tabs"]:
            notify(current_ui("notify_empty_copy"))
        return
    copied = await copy_to_clipboard(text)
    if copied:
        set_status(current_ui("status_copied"), "success")
        notify(current_ui("notify_copied"))
    else:
        set_status(current_ui("status_copy_failed"), "warning")
        notify(current_ui("notify_copy_failed"))


def finish_cancelled():
    STATE["generating"] = False
    STATE["task"] = None
    set_status(current_ui("status_cancelled"), "info")
    update_controls()


def cancel_generation():
    task = STATE.get("task")
    if not STATE["generating"] and task is None:
        return
    STATE["gen_seq"] += 1
    STATE["generating"] = False
    STATE["task"] = None
    set_status(current_ui("status_cancelled"), "info")
    update_controls()
    if task is not None and not task.done():
        task.cancel()


def start_generation(repo_path=None, trusted=False):
    if STATE["generating"]:
        notify(current_ui("notify_already_generating"))
        return
    STATE["gen_seq"] += 1
    token = STATE["gen_seq"]
    STATE["generating"] = True
    STATE["status_text"] = current_ui("status_generating")
    STATE["status_tone"] = "info"
    update_ui(include_input=False)
    task = asyncio.create_task(generate_task(repo_path, trusted, token))
    STATE["task"] = task


async def generate_task(repo_path, trusted, token):
    try:
        settings = dict(STATE["settings"])
        root = await resolve_repo_root(repo_path, trusted)
        stat = await run_git(root, ["diff", "--cached", "--stat", "--no-color"])
        if not stat.strip():
            if token != STATE["gen_seq"]:
                return
            STATE["generating"] = False
            STATE["task"] = None
            set_status(current_ui("status_no_staged"), "warning")
            update_controls()
            notify(current_ui("notify_no_staged"))
            return
        diff = await run_git(
            root,
            ["diff", "--cached", "--no-color", "--no-ext-diff", "--unified=3"],
        )
        prompt = build_prompt(
            stat=stat,
            diff=diff,
            instructions=settings["instructions"],
            max_diff_chars=settings["maxDiffChars"],
        )
        stdout = await run_opencode(prompt, settings)
        message = clean_message(stdout)
        if not message:
            raise CommitError("opencode returned an empty message.")
        if token != STATE["gen_seq"]:
            return
        STATE["message"] = message
        STATE["generating"] = False
        STATE["task"] = None
        STATE["status_text"] = current_ui("status_done")
        STATE["status_tone"] = "success"
        update_ui(include_input=True)
        if not STATE["open_tabs"]:
            subject = message.split("\n")[0]
            notify(current_ui("notify_done_no_page", subject=subject))
    except GenerationCancelled:
        if token == STATE["gen_seq"] and STATE["generating"]:
            finish_cancelled()
    except asyncio.CancelledError:
        return
    except Exception as error:
        if token != STATE["gen_seq"]:
            return
        STATE["generating"] = False
        STATE["task"] = None
        detail = error_detail(error)
        log_error(error, detail)
        STATE["status_text"] = current_ui("status_error", detail=detail)
        STATE["status_tone"] = "error"
        update_ui(include_input=False)
        notify("OpenCode Commit: " + detail, error=True)


async def handle_notification(method, params):
    if not isinstance(params, dict):
        params = {}
    if method == "winc/initialize":
        STATE["settings"] = normalize_settings(params.get("settings"))
        locale = params.get("locale")
        if isinstance(locale, str):
            STATE["locale"] = locale
        workspace = params.get("workspace")
        STATE["workspace"] = workspace if isinstance(workspace, dict) else None
        folders = params.get("folders")
        STATE["folders"] = folders if isinstance(folders, list) else []
        if not STATE.get("status_text"):
            STATE["status_text"] = current_ui("status_ready")
            STATE["status_tone"] = "info"
        return
    if method == "winc/settingsChanged":
        STATE["settings"] = normalize_settings(params.get("settings"))
        return
    if method == "winc/workspaceChanged":
        STATE["workspace"] = params if location_path(params) else None
        return
    if method == "winc/foldersChanged":
        folders = params.get("folders")
        STATE["folders"] = folders if isinstance(folders, list) else []
        return
    if method == "winc/pageOpened":
        if params.get("page") != PAGE_ID:
            return
        tab = params.get("tab")
        STATE["open_tabs"].add(tab if isinstance(tab, int) else None)
        send_render(tab if isinstance(tab, int) else None)
        return
    if method == "winc/pageClosed":
        tab = params.get("tab")
        if isinstance(tab, int):
            STATE["open_tabs"].discard(tab)
        elif "page" in params:
            STATE["open_tabs"].clear()
        return
    if method == "winc/click":
        if params.get("page") != PAGE_ID:
            return
        ident = params.get("id")
        if ident == GENERATE_ID:
            start_generation()
        elif ident == CANCEL_ID:
            cancel_generation()
        elif ident == COPY_ID:
            await copy_current_message()
        return
    if method == "winc/input":
        if params.get("page") == PAGE_ID and params.get("id") == INPUT_ID:
            value = params.get("value")
            STATE["message"] = value if isinstance(value, str) else ""
        return
    if method == "winc/action":
        action = params.get("action")
        context = params.get("context")
        if action == "generate":
            hint, trusted = repo_hint(context)
            start_generation(hint, trusted)
        elif action == "cancel":
            cancel_generation()
        elif action == "copy":
            await copy_current_message()
        return
    if method == "winc/exit":
        STATE["exit"] = True
        return


async def handle_message(message):
    if not isinstance(message, dict):
        return
    method = message.get("method")
    if isinstance(method, str):
        if "id" in message:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )
            return
        await handle_notification(method, message.get("params"))
        return
    client.resolve(message)


async def amain():
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    def reader():
        stream = sys.stdin.buffer
        while True:
            message = read_frame(stream)
            if message is EOF:
                loop.call_soon_threadsafe(queue.put_nowait, None)
                return
            if message is None:
                continue
            loop.call_soon_threadsafe(queue.put_nowait, message)

    threading.Thread(target=reader, name="winc-stdin", daemon=True).start()
    try:
        while not STATE["exit"]:
            message = await queue.get()
            if message is None:
                break
            try:
                await handle_message(message)
            except Exception as error:
                log_line("[plugin] %s" % error)
    finally:
        task = STATE.get("task")
        if task is not None and not task.done():
            task.cancel()
        client.cancel_all()


if __name__ == "__main__":
    asyncio.run(amain())
