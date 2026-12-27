"""Tests for the OpenCode Commit Winc plugin without requiring a Winc host."""

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import core  # noqa: E402

MAIN = os.path.join(ROOT, "main.py")


def read_frame(stream):
    length = None
    saw_header = False
    while True:
        line = stream.readline()
        if not line:
            return None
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
        return None
    return json.loads(data.decode("utf-8"))


class PluginClient:
    def __init__(self, env=None):
        self.proc = subprocess.Popen(
            [sys.executable, MAIN],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
        )
        self.messages = queue.Queue()
        self.stderr_lines = []
        self.threads = [
            threading.Thread(target=self._read_stdout, daemon=True),
            threading.Thread(target=self._read_stderr, daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    def _read_stdout(self):
        stream = self.proc.stdout
        while True:
            try:
                message = read_frame(stream)
            except Exception:
                break
            if message is None:
                break
            self.messages.put(message)

    def _read_stderr(self):
        for line in iter(self.proc.stderr.readline, b""):
            self.stderr_lines.append(line.decode("utf-8", "replace").rstrip())

    def send(self, message):
        body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        frame = b"Content-Length: %d\r\n\r\n" % len(body) + body
        self.proc.stdin.write(frame)
        self.proc.stdin.flush()

    def notify(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def respond(self, request, result=None, error=None, result_is_error=False):
        message = {"jsonrpc": "2.0", "id": request["id"]}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result
        self.send(message)

    def recv(self, timeout=5.0):
        try:
            return self.messages.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(
                "timed out waiting for plugin message; alive=%s; stderr=%s"
                % (self.proc.poll(), "\n".join(self.stderr_lines))
            )

    def close(self):
        if self.proc.poll() is None:
            try:
                self.notify("winc/exit", {})
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for thread in self.threads:
            thread.join(timeout=1)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except Exception:
                pass


def init_params(settings=None, locale="en-US", workspace=None):
    return {
        "protocol": 1,
        "version": "0.4.1-nightly.1",
        "capabilities": {},
        "plugin": "opencode.commit",
        "locale": locale,
        "settings": settings or {},
        "workspace": workspace if workspace is not None else {"path": "/workspace", "remote": None},
        "folders": [],
        "window": 1,
    }


def run_result(code=0, stdout="", stderr="", timed_out=False):
    return {
        "code": code,
        "stdout": stdout,
        "stderr": stderr,
        "stdoutTruncated": False,
        "stderrTruncated": False,
        "timedOut": timed_out,
    }


def pump_until(client, predicate, runs=None, timeout=6.0):
    collected = []
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(
                "timed out waiting for predicate; collected=%s; stderr=%s"
                % (collected, "\n".join(client.stderr_lines))
            )
        message = client.recv(timeout=remaining)
        collected.append(message)
        if isinstance(message, dict) and message.get("method") == "winc/run" and runs:
            runs(message)
        if isinstance(message, dict) and predicate(message):
            return message, collected


def open_page(client):
    client.notify("winc/pageOpened", {"page": "commit", "tab": 7})
    render, _ = pump_until(
        client, lambda m: m.get("method") == "winc/render", timeout=3.0
    )
    return render


def updates_by_id(messages):
    found = {}
    for message in messages:
        if isinstance(message, dict) and message.get("method") == "winc/update":
            found[message["params"]["id"]] = message["params"]["node"]
    return found


def notifications(messages, level=None):
    items = []
    for message in messages:
        if isinstance(message, dict) and message.get("method") == "winc/notify":
            if level is None or message.get("params", {}).get("level") == level:
                items.append(message["params"]["message"])
    return items


class CoreTests(unittest.TestCase):
    def test_clean_message_matches_extension(self):
        raw = "\x1b[0m\n```\nfeat(a): b\n\nbody\n```\n\n\n"
        self.assertEqual(core.clean_message(raw), "feat(a): b\n\nbody")
        self.assertEqual(core.clean_message('"fix: quoted"'), "fix: quoted")
        self.assertEqual(core.clean_message('"a"'), "a")
        self.assertEqual(core.clean_message(""), "")

    def test_first_error_line_prefers_reported_errors(self):
        stderr = "\x1b[0m\n> banner\nError: Free usage limit reached.\n"
        self.assertEqual(
            core.first_error_line("boom", stderr), "Free usage limit reached."
        )
        self.assertEqual(core.first_error_line("boom", "plain\nlast\n"), "last")
        self.assertEqual(core.first_error_line("boom", ""), "boom")

    def test_build_prompt_and_truncation(self):
        prompt = core.build_prompt(
            stat=" src/a.js | 2 ++",
            diff="x" * 5000,
            instructions="Use Chinese.",
            max_diff_chars=1000,
        )
        self.assertIn("Write the commit message", prompt)
        self.assertIn("Use Chinese.", prompt)
        self.assertIn("src/a.js | 2 ++", prompt)
        self.assertIn("... [diff truncated]", prompt)
        self.assertLess(prompt.index("Use Chinese."), prompt.index("--- git diff --stat ---"))
        self.assertLess(len(prompt), 3000)

        huge = core.build_prompt(
            stat="s",
            diff="d" * (core.MAX_STDIN_BYTES * 2),
            instructions="i" * 1000,
            max_diff_chars=core.MAX_STDIN_BYTES * 2,
        )
        self.assertLessEqual(len(huge.encode("utf-8")), core.MAX_STDIN_BYTES)

    def test_settings_defaults_and_bounds(self):
        defaults = core.normalize_settings({})
        self.assertEqual(defaults["command"], "opencode")
        self.assertEqual(defaults["args"], ["run", "--archived"])
        self.assertEqual(defaults["agent"], "")
        self.assertEqual(defaults["model"], "")
        self.assertEqual(defaults["maxDiffChars"], 60000)
        self.assertEqual(defaults["timeoutSeconds"], 120)

        custom = core.normalize_settings(
            {
                "command": " /opt/opencode ",
                "args": "run --flag 'two words'",
                "agent": " commit-msg ",
                "model": " google/gemini ",
                "instructions": "用中文",
                "maxDiffChars": "10",
                "timeoutSeconds": "9999",
            }
        )
        self.assertEqual(custom["command"], "/opt/opencode")
        self.assertEqual(custom["args"], ["run", "--flag", "two words"])
        self.assertEqual(custom["agent"], "commit-msg")
        self.assertEqual(custom["model"], "google/gemini")
        self.assertEqual(custom["maxDiffChars"], 1000)
        self.assertEqual(custom["timeoutSeconds"], 600)

        parsed_json = core.parse_args('["run", "--archived"]')
        self.assertEqual(parsed_json, ["run", "--archived"])
        self.assertEqual(core.parse_args(""), [])
        self.assertEqual(core.normalize_settings({"args": ["run"]})["args"], ["run"])

    def test_candidates_and_clipboard(self):
        self.assertEqual(
            core.candidate_commands("/opt/bin/opencode"),
            ["/opt/bin/opencode"],
        )
        self.assertEqual(
            core.candidate_commands("opencode", home="/home/me"),
            [
                "opencode",
                "/home/me/.opencode/bin/opencode",
                "/usr/local/bin/opencode",
                "/opt/homebrew/bin/opencode",
            ],
        )
        if os.name != "nt" and sys.platform != "darwin":
            self.assertEqual(core.clipboard_commands()[0], ["wl-copy"])
        self.assertEqual(core.timeout_error_text(120), "timed out after 120s")


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.clients = []

    def tearDown(self):
        for client in self.clients:
            client.close()

    def start(self, env=None):
        client = PluginClient(env=env)
        self.clients.append(client)
        return client

    def test_generate_success_updates_page_and_args(self):
        client = self.start()
        client.notify("winc/initialize", init_params())
        render = open_page(client)
        nodes = render["params"]["nodes"]
        types = [node["type"] for node in nodes]
        self.assertEqual(types[0], "heading")
        self.assertIn("input", types)
        self.assertIn("box", types)

        client.notify(
            "winc/settingsChanged",
            {
                "settings": {
                    "command": "opencode",
                    "args": "run",
                    "agent": " commit-msg ",
                    "model": "google/gemini",
                    "instructions": "Use Chinese.",
                    "maxDiffChars": 1000,
                    "timeoutSeconds": 30,
                }
            },
        )
        client.notify("winc/click", {"page": "commit", "id": "generate"})

        seen = []

        def runs(request):
            params = request["params"]
            argv = params["argv"]
            seen.append(params)
            if argv[0] == "git":
                if "rev-parse" in argv:
                    client.respond(request, result=run_result(stdout="/repo\n"))
                elif "--stat" in argv:
                    client.respond(request, result=run_result(stdout=" src/a | 2 ++"))
                else:
                    self.assertIn("--no-ext-diff", argv)
                    client.respond(request, result=run_result(stdout="d" * 5000))
                return
            self.assertEqual(
                argv,
                ["opencode", "run", "--agent", "commit-msg", "--model", "google/gemini"],
            )
            self.assertLessEqual(len(params["stdin"].encode("utf-8")), core.MAX_STDIN_BYTES)
            self.assertIn("Use Chinese.", params["stdin"])
            self.assertIn("... [diff truncated]", params["stdin"])
            self.assertEqual(params["timeout"], 30.0)
            client.respond(
                request,
                result=run_result(
                    stdout="\x1b[0m\n```\nfeat: demo\n\nbody\n```\n\n"
                ),
            )

        message, collected = pump_until(
            client,
            lambda m: (
                isinstance(m, dict)
                and m.get("method") == "winc/update"
                and m["params"]["id"] == "cancel"
                and m["params"]["node"].get("disabled") is True
            ),
            runs=runs,
        )
        set_inputs = [
            m["params"]["value"]
            for m in collected
            if isinstance(m, dict) and m.get("method") == "winc/setInput"
        ]
        self.assertEqual(set_inputs[-1], "feat: demo\n\nbody")
        updates = updates_by_id(collected)
        self.assertEqual(updates["status"]["tone"], "success")
        self.assertIn("generated", updates["status"]["text"])
        self.assertFalse(updates["generate"]["disabled"])
        self.assertTrue(updates["cancel"]["disabled"])
        self.assertEqual(notifications(collected), [])
        self.assertEqual(len(seen), 4)
        self.assertIn("-C", seen[0]["argv"])
        self.assertIn("/workspace", seen[0]["argv"])
        self.assertIn("/repo", seen[1]["argv"])
        self.assertEqual(seen[3]["timeout"], 30.0)
        self.assertEqual(seen[1]["timeout"], 60.0)

    def test_no_staged_changes(self):
        client = self.start()
        client.notify("winc/initialize", init_params())
        open_page(client)
        client.notify("winc/click", {"page": "commit", "id": "generate"})
        opencode_called = []

        def runs(request):
            argv = request["params"]["argv"]
            if argv[0] != "git":
                opencode_called.append(argv)
            if "rev-parse" in argv:
                client.respond(request, result=run_result(stdout="/repo\n"))
            else:
                client.respond(request, result=run_result(stdout=""))

        _, collected = pump_until(
            client,
            lambda m: isinstance(m, dict) and m.get("method") == "winc/notify",
            runs=runs,
        )
        self.assertEqual(opencode_called, [])
        notes = notifications(collected)
        self.assertTrue(any("no staged changes" in note for note in notes))
        updates = updates_by_id(collected)
        self.assertEqual(updates["status"]["tone"], "warning")
        self.assertIn("no staged changes", updates["status"]["text"])

    def test_candidate_fallback_on_missing_executable(self):
        client = self.start()
        client.notify("winc/initialize", init_params())
        open_page(client)
        client.notify("winc/click", {"page": "commit", "id": "generate"})
        tried = []

        def runs(request):
            argv = request["params"]["argv"]
            if argv[0] == "git":
                if "rev-parse" in argv:
                    client.respond(request, result=run_result(stdout="/repo\n"))
                elif "--stat" in argv:
                    client.respond(request, result=run_result(stdout="s"))
                else:
                    client.respond(request, result=run_result(stdout="d"))
                return
            tried.append(argv[0])
            if len(tried) == 1:
                client.respond(
                    request, error={"code": -32007, "message": "program not found"}
                )
            else:
                client.respond(request, result=run_result(stdout="fix: fallback\n"))

        _, collected = pump_until(
            client,
            lambda m: (
                isinstance(m, dict)
                and m.get("method") == "winc/update"
                and m["params"]["id"] == "cancel"
                and m["params"]["node"].get("disabled") is True
            ),
            runs=runs,
        )
        self.assertEqual(len(tried), 2)
        self.assertEqual(tried[0], "opencode")
        self.assertTrue(tried[1].endswith(".opencode/bin/opencode") or tried[1] != "opencode")
        set_inputs = [
            m["params"]["value"]
            for m in collected
            if isinstance(m, dict) and m.get("method") == "winc/setInput"
        ]
        self.assertEqual(set_inputs[-1], "fix: fallback")

    def test_missing_and_permission_errors(self):
        client = self.start()
        client.notify(
            "winc/initialize",
            init_params(settings={"command": "/custom/opencode", "args": "run"}),
        )
        open_page(client)
        client.notify("winc/click", {"page": "commit", "id": "generate"})
        tried = []

        def missing(request):
            argv = request["params"]["argv"]
            if argv[0] == "git":
                if "rev-parse" in argv:
                    client.respond(request, result=run_result(stdout="/repo\n"))
                elif "--stat" in argv:
                    client.respond(request, result=run_result(stdout="s"))
                else:
                    client.respond(request, result=run_result(stdout="d"))
                return
            tried.append(argv[0])
            client.respond(request, error={"code": -32007, "message": "missing"})

        _, collected = pump_until(
            client,
            lambda m: (
                isinstance(m, dict)
                and m.get("method") == "winc/notify"
                and m.get("params", {}).get("level") == "error"
            ),
            runs=missing,
        )
        self.assertEqual(tried, ["/custom/opencode"])
        notes = notifications(collected, level="error")
        self.assertIn("could not find the opencode executable", notes[-1])
        self.assertIn("/custom/opencode", notes[-1])

        client2 = self.start()
        client2.notify(
            "winc/initialize",
            init_params(settings={"command": "opencode", "args": "run"}),
        )
        open_page(client2)
        client2.notify("winc/click", {"page": "commit", "id": "generate"})
        tried2 = []

        def denied(request):
            argv = request["params"]["argv"]
            if argv[0] == "git":
                if "rev-parse" in argv:
                    client2.respond(request, result=run_result(stdout="/repo\n"))
                elif "--stat" in argv:
                    client2.respond(request, result=run_result(stdout="s"))
                else:
                    client2.respond(request, result=run_result(stdout="d"))
                return
            tried2.append(argv[0])
            client2.respond(
                request, error={"code": -32010, "message": "Permission denied"}
            )

        _, collected2 = pump_until(
            client2,
            lambda m: (
                isinstance(m, dict)
                and m.get("method") == "winc/notify"
                and m.get("params", {}).get("level") == "error"
            ),
            runs=denied,
        )
        self.assertEqual(tried2, ["opencode"])
        notes2 = notifications(collected2, level="error")
        self.assertIn("permission denied", notes2[-1])
        updates = updates_by_id(collected2)
        self.assertEqual(updates["status"]["tone"], "error")

    def test_nonzero_empty_and_timeout_errors(self):
        client = self.start()
        client.notify(
            "winc/initialize", init_params(settings={"timeoutSeconds": 30})
        )
        open_page(client)
        scenario = {"mode": "nonzero"}

        def runs(request):
            argv = request["params"]["argv"]
            if argv[0] == "git":
                if "rev-parse" in argv:
                    client.respond(request, result=run_result(stdout="/repo\n"))
                elif "--stat" in argv:
                    client.respond(request, result=run_result(stdout="s"))
                else:
                    client.respond(request, result=run_result(stdout="d"))
                return
            mode = scenario["mode"]
            if mode == "nonzero":
                client.respond(
                    request,
                    result=run_result(
                        code=3, stderr="\x1b[0m\n> banner\nError: Free usage limit reached.\n"
                    ),
                )
            elif mode == "empty":
                client.respond(request, result=run_result(stdout="```\n```\n"))
            else:
                client.respond(request, result=run_result(code=None, timed_out=True))

        def run_one(mode, expected):
            scenario["mode"] = mode
            client.notify("winc/click", {"page": "commit", "id": "generate"})
            _, collected = pump_until(
                client,
                lambda m: (
                    isinstance(m, dict)
                    and m.get("method") == "winc/notify"
                    and m.get("params", {}).get("level") == "error"
                ),
                runs=runs,
            )
            notes = notifications(collected, level="error")
            self.assertEqual(notes[-1], "OpenCode Commit: " + expected)
            updates = updates_by_id(collected)
            self.assertEqual(updates["status"]["tone"], "error")
            self.assertIn(expected, updates["status"]["text"])

        run_one("nonzero", "Free usage limit reached.")
        run_one("empty", "opencode returned an empty message.")
        run_one("timeout", "timed out after 30s")

    def test_cancel_sends_cancel_request_and_is_silent(self):
        client = self.start()
        client.notify("winc/initialize", init_params())
        open_page(client)
        client.notify("winc/click", {"page": "commit", "id": "generate"})
        held = {}

        def runs(request):
            argv = request["params"]["argv"]
            if argv[0] == "git":
                if "rev-parse" in argv:
                    client.respond(request, result=run_result(stdout="/repo\n"))
                elif "--stat" in argv:
                    client.respond(request, result=run_result(stdout="s"))
                else:
                    client.respond(request, result=run_result(stdout="d"))
                return
            held["request"] = request

        _, before = pump_until(
            client,
            lambda m: False,
            runs=runs,
            timeout=0.25,
        ) if False else (None, [])
        # Read until the opencode request arrives without responding to it.
        collected = []
        deadline = time.monotonic() + 5
        while "request" not in held:
            if time.monotonic() > deadline:
                self.fail("opencode request did not arrive")
            message = client.recv(timeout=1)
            collected.append(message)
            if message.get("method") == "winc/run":
                runs(message)
        self.assertNotIn("winc/notify", [m.get("method") for m in collected])

        client.notify("winc/click", {"page": "commit", "id": "cancel"})
        cancelled = None
        status_update = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (cancelled is None or status_update is None):
            message = client.recv(timeout=1)
            collected.append(message)
            if message.get("method") == "$/cancelRequest":
                cancelled = message
            if (
                message.get("method") == "winc/update"
                and message["params"]["id"] == "status"
                and message["params"]["node"].get("tone") == "info"
                and "cancelled" in message["params"]["node"].get("text", "")
            ):
                status_update = message["params"]["node"]
        self.assertIsNotNone(cancelled)
        self.assertEqual(cancelled["params"]["id"], held["request"]["id"])
        self.assertIsNotNone(status_update)
        self.assertEqual(notifications(collected, level="error"), [])

        # A late cancellation reply must not produce an error notification.
        client.respond(
            held["request"],
            error={"code": -32800, "message": "Request cancelled"},
        )
        time.sleep(0.1)
        later = []
        while not client.messages.empty():
            later.append(client.messages.get_nowait())
        self.assertEqual(notifications(later, level="error"), [])
        self.assertTrue(later == [] or all(m.get("method") != "winc/notify" for m in later))

    def test_action_without_page_keeps_message_for_page_open(self):
        client = self.start()
        client.notify("winc/initialize", init_params())
        client.notify(
            "winc/action",
            {
                "action": "generate",
                "context": {
                    "source": "menu",
                    "target": "repository",
                    "repository": {"path": "/repo", "remote": None},
                },
            },
        )
        calls = []

        def runs(request):
            params = request["params"]
            argv = params["argv"]
            calls.append(argv)
            if argv[0] == "git":
                if "--stat" in argv:
                    client.respond(request, result=run_result(stdout="s"))
                else:
                    client.respond(request, result=run_result(stdout="d"))
                return
            client.respond(request, result=run_result(stdout="feat: from action\n\nbody\n"))

        _, collected = pump_until(
            client,
            lambda m: isinstance(m, dict) and m.get("method") == "winc/notify",
            runs=runs,
        )
        notes = notifications(collected)
        self.assertIn("feat: from action", notes[-1])
        self.assertFalse(any(m.get("method") == "winc/render" for m in collected if isinstance(m, dict)))
        self.assertFalse(any(call[0] == "git" and "rev-parse" in call for call in calls))
        self.assertIn("/repo", calls[0])
        self.assertIn("diff", calls[0])

        render = open_page(client)
        input_node = next(
            node for node in render["params"]["nodes"] if node.get("id") == "message"
        )
        self.assertEqual(input_node["value"], "feat: from action\n\nbody")

    def test_action_without_repository_uses_workspace(self):
        client = self.start()
        client.notify(
            "winc/initialize",
            init_params(workspace={"path": "/workspace/sub", "remote": None}),
        )
        client.notify(
            "winc/action",
            {"action": "generate", "context": {"source": "key", "target": "editor"}},
        )
        calls = []

        def runs(request):
            argv = request["params"]["argv"]
            calls.append(argv)
            if argv[0] == "git":
                if "rev-parse" in argv:
                    client.respond(request, result=run_result(stdout="/workspace\n"))
                elif "--stat" in argv:
                    client.respond(request, result=run_result(stdout="s"))
                else:
                    client.respond(request, result=run_result(stdout="d"))
                return
            client.respond(request, result=run_result(stdout="chore: ws\n"))

        _, collected = pump_until(
            client,
            lambda m: isinstance(m, dict) and m.get("method") == "winc/notify",
            runs=runs,
        )
        self.assertIn("/workspace/sub", calls[0])
        self.assertIn("rev-parse", calls[0])
        self.assertIn("chore: ws", notifications(collected)[-1])

    def test_copy_uses_local_clipboard_and_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "bin")
            os.makedirs(bin_dir)
            clip_file = os.path.join(tmp, "clipboard.txt")
            wl_copy = os.path.join(bin_dir, "wl-copy")
            with open(wl_copy, "w", encoding="utf-8") as handle:
                handle.write('#!/bin/sh\ncat > "$CLIP_FILE"\n')
            os.chmod(wl_copy, 0o755)
            env = dict(os.environ)
            env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
            env["CLIP_FILE"] = clip_file
            client = self.start(env=env)
            client.notify("winc/initialize", init_params())
            open_page(client)
            client.notify("winc/input", {"page": "commit", "id": "message", "value": "fix: copied\n\nbody"})
            client.notify("winc/click", {"page": "commit", "id": "copy"})
            _, collected = pump_until(
                client,
                lambda m: isinstance(m, dict) and m.get("method") == "winc/notify",
            )
            with open(clip_file, "r", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "fix: copied\n\nbody")
            updates = updates_by_id(collected)
            self.assertEqual(updates["status"]["tone"], "success")
            self.assertIn("copied", updates["status"]["text"])
            self.assertIn("copied", notifications(collected)[-1])

            empty_dir = os.path.join(tmp, "empty")
            os.makedirs(empty_dir)
            env2 = dict(os.environ)
            env2["PATH"] = empty_dir
            client2 = self.start(env=env2)
            client2.notify("winc/initialize", init_params())
            open_page(client2)
            client2.notify("winc/input", {"page": "commit", "id": "message", "value": "msg"})
            client2.notify("winc/click", {"page": "commit", "id": "copy"})
            _, collected2 = pump_until(
                client2,
                lambda m: isinstance(m, dict) and m.get("method") == "winc/notify",
            )
            updates2 = updates_by_id(collected2)
            self.assertEqual(updates2["status"]["tone"], "warning")
            self.assertIn("clipboard", updates2["status"]["text"])
            self.assertIn("system clipboard", notifications(collected2)[-1])

    def test_chinese_locale(self):
        client = self.start()
        client.notify("winc/initialize", init_params(locale="zh-CN"))
        render = open_page(client)
        nodes = render["params"]["nodes"]
        self.assertEqual(nodes[0]["text"], "OpenCode 提交信息")
        buttons = next(node for node in nodes if node["type"] == "box")["children"]
        self.assertEqual([button["text"] for button in buttons], ["生成", "取消", "复制"])


if __name__ == "__main__":
    unittest.main()
