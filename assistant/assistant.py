"""Interview Twin assistant: ask Claude about this project, or ask it to change the project, through your own
Anthropic API key (billed to your Anthropic Console account, not to Claude Code).

It runs on this computer. Claude reads and searches the files in this folder, edits them and runs commands (the
tests, for example) through tools that run here. You see every edit and every command first, and nothing changes
without your yes. Each answer ends with what it cost.

    ask.cmd                                        a conversation (type /help inside)
    ask.cmd "How does the cut-in detection work?"  one question, then stop
    ask.cmd --effort medium                        cheaper, for simple questions

Options: --effort low|medium|high|xhigh|max (default high), --model (default claude-opus-5-5), --auto-edit (apply
edits without asking; commands still ask), --show-thinking, --no-color.
"""
import argparse
import datetime
import difflib
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import anthropic

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # the project folder: the only place the tools can read or write
NOTES = ROOT / "PROJECT_NOTES.md"
BACKUPS = HERE / "backups"
LOGS = HERE / "logs"


def load_project_env():
    """Load project keys from .env without overriding variables already set in the shell."""
    path = ROOT / ".env"
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if name and name not in os.environ:
            os.environ[name] = value


load_project_env()

MODEL = "claude-opus-5-5"
MAX_TOKENS = 64000
MAX_ROUNDS = 40  # tool rounds in one answer before you are asked whether to let Claude go on
MAX_RESULT_CHARS = 40000  # the most text one tool call returns to Claude
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# USD per million tokens: input, output, cache write (5 minutes), cache read. Used only for the cost estimate.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 6.25, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 6.25, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 2.50, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
}
SKIP_DIRS = {"__pycache__", ".git", "backups"}
BINARY = {".wav", ".mp3", ".npy", ".npz", ".pdf", ".docx", ".png", ".jpg", ".jpeg", ".gif", ".zip", ".pyc", ".exe",
          ".dll", ".whl"}
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# ------------------------------------------------------------------------------------------------ the terminal
COLOR = False


def paint(code, text):
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def dim(text):
    return paint("2", text)


def say(text="", end="\n"):
    print(text, end=end, flush=True)


def clipboard_text():
    """The text on the Windows clipboard ("" if there is none, or this is not Windows)."""
    if os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.OpenClipboard.argtypes, user32.GetClipboardData.argtypes = [wintypes.HWND], [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wintypes.HGLOBAL], ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        pointer = kernel32.GlobalLock(handle) if handle else None
        if not pointer:
            return ""
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def read_secret(prompt):
    """A key typed or pasted at a prompt, each character shown as *. Ctrl+V pastes from the clipboard."""
    if os.name != "nt" or not sys.stdin.isatty():
        import getpass
        return getpass.getpass(prompt)
    import msvcrt
    say(prompt, end="")
    chars = []
    while True:
        c = msvcrt.getwch()
        if c == "\r" or (c == "\n" and chars):
            break
        if c == "\x03":
            say()
            raise KeyboardInterrupt
        if c in ("\x00", "\xe0"):  # an arrow or function key: its second code follows
            msvcrt.getwch()
            continue
        if c == "\x08":
            if chars:
                chars.pop()
                say("\b \b", end="")
            continue
        if c == "\x16":  # Ctrl+V reached the program instead of pasting
            try:
                pasted = [ch for ch in clipboard_text().strip() if ch >= " "]
            except Exception:
                pasted = []
            chars.extend(pasted)
            say("*" * len(pasted), end="")
            continue
        if c < " ":
            continue
        chars.append(c)
        say("*", end="")
    say()
    return "".join(chars)


def make_client():
    """A client with a working key: ANTHROPIC_API_KEY, an `ant auth login` sign-in, or a key typed now."""
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        client = anthropic.Anthropic()
        if check_client(client) is not False:
            return client
        say("ANTHROPIC_API_KEY is set, but Anthropic refused it.")
    else:
        try:  # an `ant auth login` sign-in needs no key
            client = anthropic.Anthropic()
            if check_client(client):
                return client
        except Exception:
            pass
    for _ in range(3):
        key = read_secret("Anthropic API key (each character shows as *; paste with Ctrl+V or a right-click; "
                          "or set ANTHROPIC_API_KEY first): ").strip()
        if not key:
            sys.exit("No key: set ANTHROPIC_API_KEY and run again.")
        client = anthropic.Anthropic(api_key=key)
        if check_client(client) is not False:
            say(f"   {len(key)} characters received. The key works.")
            return client
        say(f"   {len(key)} characters received, but Anthropic refused the key. Copy it again and paste it here.")
    sys.exit("The key was refused 3 times. Check it in the Anthropic Console, then run again.")


def check_client(client):
    """True if Anthropic accepts the client's credentials, False if it refuses them, None if it cannot tell now.
    Listing models costs nothing."""
    try:
        client.models.list(limit=1)
        return True
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        return False
    except anthropic.APIConnectionError:
        return None
    except Exception:
        return False


# ------------------------------------------------------------------------------------------------ tools
TOOLS = [
    {"name": "list_files",
     "description": "List the files under a folder of the project, recursively, with their sizes. Call it to find "
                    "where something is before reading.",
     "input_schema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "Folder relative to the project root (default: the root)"},
         "pattern": {"type": "string", "description": "Optional file-name pattern, such as *.py"}},
         "required": []}},
    {"name": "read_file",
     "description": "Read a text file of the project, with line numbers. Long files come in parts: offset is the "
                    "first line (from 1) and limit the number of lines (default 400, at most 1500). Read the parts "
                    "you need, found with search, rather than whole large files.",
     "input_schema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "File path relative to the project root"},
         "offset": {"type": "integer", "description": "First line to read (default 1)"},
         "limit": {"type": "integer", "description": "Number of lines (default 400)"}},
         "required": ["path"]}},
    {"name": "search",
     "description": "Search the project's text files for a regular expression (case-insensitive). Returns "
                    "path:line: text for each match, 200 at most. Call it to find where a name is defined or used.",
     "input_schema": {"type": "object", "properties": {
         "pattern": {"type": "string", "description": "Python regular expression"},
         "path": {"type": "string", "description": "Folder or file to search (default: the whole project)"},
         "glob": {"type": "string", "description": "Optional file-name pattern, such as *.py"}},
         "required": ["pattern"]}},
    {"name": "edit_file",
     "description": "Change part of an existing file: old_text, which must appear exactly once in the file (copy "
                    "it from read_file without the line numbers, with enough surrounding lines to be unique), is "
                    "replaced by new_text. The user sees the change and must approve it. Use this for every change "
                    "to an existing file.",
     "input_schema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "File path relative to the project root"},
         "old_text": {"type": "string", "description": "The exact text to replace"},
         "new_text": {"type": "string", "description": "The text to put in its place (empty to delete)"}},
         "required": ["path", "old_text", "new_text"]}},
    {"name": "write_file",
     "description": "Create a new file, or replace a whole small file (up to 1,000 lines). The user sees it and "
                    "must approve it. For a change to part of an existing file, use edit_file.",
     "input_schema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "File path relative to the project root"},
         "content": {"type": "string", "description": "The whole content of the file"}},
         "required": ["path", "content"]}},
    {"name": "run_command",
     "description": "Run a PowerShell command in the project root on the user's Windows computer, such as the "
                    "tests (python tests\\run_all.py --quick) or a syntax check (python -m py_compile <file>). "
                    "`python` is the project's Python environment. The user sees the command and must approve it. "
                    "It cannot run the interview app itself, which needs a microphone and the user's keys.",
     "input_schema": {"type": "object", "properties": {
         "command": {"type": "string", "description": "The PowerShell command"},
         "timeout_s": {"type": "integer", "description": "Seconds before it is stopped (default 300, at most 1200)"}},
         "required": ["command"]}},
]
for _tool in TOOLS:
    _tool["eager_input_streaming"] = True  # large inputs (a new file, an edit) stream as Claude writes them


class ToolError(Exception):
    """A tool call that failed: its message goes back to Claude."""


def validate(name, args):
    """None if the input matches the tool's schema, else what is wrong. Streamed inputs are not checked by the API."""
    tool = next((t for t in TOOLS if t["name"] == name), None)
    if tool is None:
        return f"there is no tool called {name}"
    if not isinstance(args, dict):
        return "the input is not an object"
    props, required = tool["input_schema"]["properties"], tool["input_schema"]["required"]
    for key in required:
        if key not in args:
            return f"{key} is missing"
    for key, value in args.items():
        if key not in props:
            return f"{key} is not an input of {name}"
        want = props[key]["type"]
        if want == "string" and not isinstance(value, str):
            return f"{key} must be a string"
        if want == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            return f"{key} must be a whole number"
    return None


def resolve(path):
    """A path inside the project folder (model output is untrusted: `..`, other drives and links are refused)."""
    p = (path or ".").strip().strip('"').strip("'") or "."
    target = (Path(p) if os.path.isabs(p) else ROOT / p).resolve()
    if target != ROOT and not target.is_relative_to(ROOT):
        raise ToolError(f"{path} is outside the project folder {ROOT}")
    return target


def rel(path):
    return str(path.relative_to(ROOT)) if path != ROOT else "."


def size_text(n):
    return f"{n} B" if n < 1024 else f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def read_text(path):
    """A text file's content with \\n line ends, and whether it used \\r\\n."""
    if path.suffix.lower() in BINARY:
        raise ToolError(f"{rel(path)} is not a text file")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"{rel(path)} is not UTF-8 text") from None
    return text.replace("\r\n", "\n"), "\r\n" in text


def write_text(path, text, crlf):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def walk(base, pattern=None):
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if pattern and not fnmatch.fnmatch(name.lower(), pattern.lower()):
                continue
            yield Path(dirpath) / name


def tool_list_files(path=".", pattern=None):
    base = resolve(path)
    if base.is_file():
        return f"{rel(base)}  ({size_text(base.stat().st_size)})"
    if not base.is_dir():
        raise ToolError(f"{path} does not exist")
    rows = []
    for f in walk(base, pattern):
        rows.append(f"{rel(f)}  ({size_text(f.stat().st_size)})")
        if len(rows) >= 400:
            rows.append("[400 files shown: narrow it with path or pattern]")
            break
    return "\n".join(rows) or "(no files)"


def tool_read_file(path, offset=1, limit=400):
    f = resolve(path)
    if not f.is_file():
        raise ToolError(f"{path} is not a file")
    lines = read_text(f)[0].split("\n")
    start = max(1, offset)
    limit = max(1, min(limit, 1500))
    out, chars = [], 0
    for i in range(start, min(len(lines), start + limit - 1) + 1):
        line = lines[i - 1]
        if len(line) > 2000:
            line = line[:2000] + " [line cut]"
        chars += len(line) + 8
        if chars > MAX_RESULT_CHARS:
            break
        out.append(f"{i:6}\t{line}")
    last = start + len(out) - 1
    if start > len(lines):
        return f"[{rel(f)} has {len(lines)} lines]"
    more = f"; the next part starts at offset {last + 1}" if last < len(lines) else ""
    return "\n".join(out) + f"\n[{rel(f)}: lines {start}-{last} of {len(lines)}{more}]"


def tool_search(pattern, path=".", glob=None):
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise ToolError(f"bad regular expression: {e}") from None
    base = resolve(path)
    files = [base] if base.is_file() else walk(base, glob)
    hits = []
    for f in files:
        if f.suffix.lower() in BINARY or f.stat().st_size > 3_000_000:
            continue
        try:
            text = read_text(f)[0]
        except ToolError:
            continue
        for i, line in enumerate(text.split("\n"), 1):
            if rx.search(line):
                hits.append(f"{rel(f)}:{i}: {line.strip()[:300]}")
                if len(hits) >= 200:
                    return "\n".join(hits) + "\n[200 matches shown: narrow the search]"
    return "\n".join(hits) or "(no matches)"


def show_diff(old, new, name, first_line=1):
    """The change as the user sees it before approving: removed lines red, added lines green."""
    diff = list(difflib.unified_diff(old.split("\n"), new.split("\n"), lineterm="", n=3))[2:]
    if not diff:
        say(dim("   (no change)"))
        return
    for line in diff[:150]:
        if line.startswith("@@"):
            say(paint("36", line))
        elif line.startswith("+"):
            say(paint("32", line))
        elif line.startswith("-"):
            say(paint("31", line))
        else:
            say(line)
    if len(diff) > 150:
        say(dim(f"   ... {len(diff) - 150} more lines of the change"))


class Assistant:
    def __init__(self, client, model=MODEL, effort="high", auto_edit=False, show_thinking=False, interactive=True):
        self.client, self.model, self.effort = client, model, effort
        self.auto = {"edit": auto_edit, "command": False}
        self.show_thinking, self.interactive = show_thinking, interactive
        self.fallbacks = True
        self.total_cost = 0.0
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        self.backup_dir, self.backed_up = BACKUPS / stamp, set()
        LOGS.mkdir(parents=True, exist_ok=True)
        self.log_path = LOGS / f"{stamp}.md"
        self.new_conversation()

    # ---------------------------------------------------------------------------------------------- conversation
    def new_conversation(self):
        self.messages = []
        self.conversation_cost = 0.0
        notes = NOTES.read_text(encoding="utf-8") if NOTES.exists() else "(PROJECT_NOTES.md is missing)"
        self.system = SYSTEM.format(root=ROOT, notes=notes.strip())

    def log(self, text):
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(text + "\n")

    def answer_open_calls(self):
        """If the last reply's tool calls never got results (stopped at the wrong instant), answer them now:
        the API refuses a conversation with an unanswered tool call."""
        last = self.messages[-1] if self.messages else None
        if last and last["role"] == "assistant":
            uses = [b for b in last["content"] if getattr(b, "type", None) == "tool_use"]
            if uses:
                self.messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                     "content": "The user stopped this before it ran."} for b in uses]})

    def turn(self, user_text):
        """One request from the user: Claude answers, using tools as often as it needs."""
        self.answer_open_calls()
        self.messages.append({"role": "user", "content": user_text})
        self.log(f"\n## You\n\n{user_text}\n\n## Claude\n")
        cost, rounds, garbled = 0.0, 0, 0
        try:
            while True:
                rounds += 1
                if rounds > MAX_ROUNDS:
                    if not self.ask_yes(f"Claude has used tools {MAX_ROUNDS} times for this answer. Let it go on?"):
                        say("   Stopped. Ask again to continue.")
                        break
                    rounds = 1
                try:
                    msg = self.request()
                except ValueError:  # the SDK could not parse a streamed tool input at all: ask again
                    garbled += 1
                    if garbled > 2:
                        say("\n   Claude's tool input came garbled 3 times. Ask again, perhaps in smaller steps.")
                        break
                    say(dim("\n   (a tool input came garbled; asking again)"))
                    continue
                garbled = 0
                cost += self.account(msg)
                if msg.stop_reason == "refusal":
                    details = getattr(msg, "stop_details", None)
                    why = getattr(details, "category", None) if details else None
                    say(f"\n   Claude declined this request{f' ({why})' if why else ''}. Try rewording it.")
                    break  # a refused reply is not kept
                content = echo_content(msg.content)
                uses = [b for b in content if b.type == "tool_use"]
                if msg.stop_reason == "max_tokens" and uses:
                    say("\n   The reply ran past the length limit while writing a tool call. Ask for smaller steps.")
                    break  # a cut-off tool call is never run, nor kept
                self.log("".join(b.text for b in content if b.type == "text"))
                self.messages.append({"role": "assistant", "content": content})
                if msg.stop_reason == "pause_turn":
                    continue
                if not uses:
                    break
                results, stopped = self.run_tools(uses)  # never raises: every call gets a result
                self.messages.append({"role": "user", "content": results})
                if stopped:
                    say("\n   Stopped.")
                    break
        except KeyboardInterrupt:
            say("\n   Stopped. (What Claude had finished is kept; ask again to continue.)")
        except anthropic.AuthenticationError:
            say("\n   Anthropic refused the API key (401). Check it in the Anthropic Console.")
        except anthropic.PermissionDeniedError as e:
            say(f"\n   Anthropic refused the request (403): {e.message}")
        except anthropic.RateLimitError:
            say("\n   Rate limited, even after retries. Wait a minute, then type: go on")
        except anthropic.BadRequestError as e:
            say(f"\n   Anthropic refused the request (400): {e.message}")
        except anthropic.APIStatusError as e:
            say(f"\n   Anthropic error ({e.status_code}): {e.message}. Type 'go on' to try again.")
        except anthropic.APIConnectionError:
            say("\n   No connection to Anthropic. Check the internet, then type: go on")
        except Exception as e:  # never lose the conversation to an unexpected error
            say(f"\n   Unexpected error: {type(e).__name__}: {e}. Type 'go on' to try again.")
        self.total_cost += cost
        self.conversation_cost += cost
        line = f"this answer ${cost:.3f} · this conversation ${self.conversation_cost:.2f} · since start ${self.total_cost:.2f}"
        say("\n" + dim(f"   ({line})"))
        self.log(f"\n_{line}_\n")

    def request(self):
        """One streamed request. Claude's text appears as it is written. Returns the final message."""
        kwargs = dict(model=self.model, max_tokens=MAX_TOKENS, system=self.system, tools=TOOLS,
                      messages=self.messages, thinking={"type": "adaptive", "display": "summarized"},
                      output_config={"effort": self.effort},
                      cache_control={"type": "ephemeral"})  # caches the conversation so far for the next request
        if self.fallbacks:  # a declined request is retried on Anthropic's recommended fallback model
            try:
                return self.consume(self.client.beta.messages.stream(betas=[FALLBACK_BETA], fallbacks="default",
                                                                     **kwargs))
            except TypeError as e:  # an SDK that does not know the parameter
                if "fallbacks" not in str(e):
                    raise
                self.fallbacks = False
            except anthropic.BadRequestError as e:  # an account or model that does not offer them
                if "fallback" not in str(e).lower():
                    raise
                self.fallbacks = False
        return self.consume(self.client.messages.stream(**kwargs))

    def consume(self, manager):
        col0 = True  # the cursor is at the start of a line

        def status(text):  # a line of its own, between Claude's words
            nonlocal col0
            if not col0:
                say()
            say(dim(text))
            col0 = True

        with manager as stream:
            for event in stream:
                if event.type == "content_block_start":
                    kind = event.content_block.type
                    if kind == "thinking":
                        status("   · thinking")
                    elif kind == "tool_use" and event.content_block.name in ("edit_file", "write_file"):
                        status(f"   · writing the {event.content_block.name.replace('_', ' ')}")
                    elif kind == "fallback":
                        to = getattr(getattr(event.content_block, "to", None), "model", "another model")
                        status(f"   (the request was declined, and goes on with {to})")
                    elif kind == "text" and not col0:
                        say()
                        col0 = True
                elif event.type == "content_block_delta":
                    if event.delta.type == "text_delta" and event.delta.text:
                        say(event.delta.text, end="")
                        col0 = event.delta.text.endswith("\n")
                    elif event.delta.type == "thinking_delta" and self.show_thinking and event.delta.thinking:
                        say(dim(event.delta.thinking), end="")
                        col0 = event.delta.thinking.endswith("\n")
            message = stream.get_final_message()
        if not col0:
            say()
        return message

    def account(self, msg):
        """The cost of one response, from its usage (every attempt, if a fallback ran)."""
        usage = msg.usage
        attempts = [a for a in (getattr(usage, "iterations", None) or []) if hasattr(a, "output_tokens")] or [usage]
        cost = 0.0
        for a in attempts:
            model = getattr(a, "model", None) or msg.model or self.model
            p_in, p_out, p_write, p_read = PRICES.get(model, PRICES.get(self.model, PRICES[MODEL]))
            cost += ((getattr(a, "input_tokens", 0) or 0) * p_in + (getattr(a, "output_tokens", 0) or 0) * p_out
                     + (getattr(a, "cache_creation_input_tokens", 0) or 0) * p_write
                     + (getattr(a, "cache_read_input_tokens", 0) or 0) * p_read) / 1e6
        return cost

    # ---------------------------------------------------------------------------------------------- tools
    def run_tools(self, uses):
        """Run Claude's tool calls in order. Every call gets a result, even when you stop (Ctrl+C)."""
        results = []
        try:
            for block in uses:
                results.append(self.run_tool(block))
        except KeyboardInterrupt:
            for block in uses[len(results):]:
                results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                "content": "The user stopped this before it ran."})
            return results, True
        return results, False

    def run_tool(self, block):
        name, args = block.name, block.input
        problem = validate(name, args)
        if problem:  # streamed inputs are not validated by the API: never run one that does not match
            say(dim(f"   · {name}: the input was malformed ({problem}); Claude is told"))
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                    "content": json.dumps({"INVALID_JSON": json.dumps(args, ensure_ascii=False)})}
        try:
            text = getattr(self, f"do_{name}")(**args)
            is_error = False
        except ToolError as e:
            text, is_error = f"Error: {e}", True
            say(dim(f"     {e}"))
        except Exception as e:  # a tool must never end the conversation
            text, is_error = f"Error: {type(e).__name__}: {e}", True
            say(dim(f"     {type(e).__name__}: {e}"))
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + f"\n[cut at {MAX_RESULT_CHARS} characters]"
        self.log(f"\n- `{name}` {json.dumps({k: v for k, v in args.items() if len(str(v)) < 200})}"
                 f"{' (error)' if is_error else ''}")
        return {"type": "tool_result", "tool_use_id": block.id, "content": text or "(empty)", "is_error": is_error}

    def do_list_files(self, path=".", pattern=None):
        say(dim(f"   · list files: {path}{f' ({pattern})' if pattern else ''}"))
        return tool_list_files(path, pattern)

    def do_read_file(self, path, offset=1, limit=400):
        say(dim(f"   · read {path} from line {offset}"))
        return tool_read_file(path, offset, limit)

    def do_search(self, pattern, path=".", glob=None):
        say(dim(f"   · search {pattern!r} in {path}{f' ({glob})' if glob else ''}"))
        return tool_search(pattern, path, glob)

    def do_edit_file(self, path, old_text, new_text):
        f = resolve(path)
        if not f.is_file():
            raise ToolError(f"{path} does not exist: use write_file to create it")
        text, crlf = read_text(f)
        old, new = old_text.replace("\r\n", "\n"), new_text.replace("\r\n", "\n")
        if not old:
            raise ToolError("old_text is empty")
        count = text.count(old)
        if count == 0:
            raise ToolError(f"old_text was not found in {rel(f)}. Read that part again and copy it exactly "
                            "(without the line numbers).")
        if count > 1:
            raise ToolError(f"old_text appears {count} times in {rel(f)}: include more surrounding lines")
        line = text[:text.index(old)].count("\n") + 1
        updated = text.replace(old, new, 1)
        say("\n" + paint("1", f"   Edit {rel(f)} at line {line}:"))
        show_diff(text, updated, rel(f), line)
        ok, reason = self.approve("edit", "Apply this edit?")
        if not ok:
            return "The user declined this edit." + (f" They said: {reason}" if reason else "")
        self.backup(f)
        write_text(f, updated, crlf)
        say(dim(f"   · edited {rel(f)}"))
        return f"Edited {rel(f)} at line {line}."

    def do_write_file(self, path, content):
        f = resolve(path)
        new = content.replace("\r\n", "\n")
        if f.exists():
            if not f.is_file():
                raise ToolError(f"{path} is a folder")
            old, crlf = read_text(f)
            if old.count("\n") > 1000:
                raise ToolError(f"{rel(f)} has over 1,000 lines: change it with edit_file instead")
            say("\n" + paint("1", f"   Replace the whole of {rel(f)}:"))
            show_diff(old, new, rel(f))
        else:
            crlf = f.suffix.lower() in (".ps1", ".cmd", ".bat")
            lines = new.split("\n")
            say("\n" + paint("1", f"   Create {rel(f)} ({len(lines)} lines):"))
            for line in lines[:40]:
                say(paint("32", "+" + line))
            if len(lines) > 40:
                say(dim(f"   ... {len(lines) - 40} more lines"))
        ok, reason = self.approve("edit", "Write this file?")
        if not ok:
            return "The user declined this file." + (f" They said: {reason}" if reason else "")
        if f.exists():
            self.backup(f)
        write_text(f, new, crlf)
        say(dim(f"   · wrote {rel(f)}"))
        return f"Wrote {rel(f)} ({new.count(chr(10)) + 1} lines)."

    def do_run_command(self, command, timeout_s=300):
        timeout_s = max(10, min(timeout_s, 1200))
        say("\n" + paint("1", "   Run in PowerShell, in the project folder:"))
        say(paint("33", f"   {command}"))
        ok, reason = self.approve("command", "Run it?")
        if not ok:
            return "The user declined this command." + (f" They said: {reason}" if reason else "")
        return run_command(command, timeout_s)

    def backup(self, f):
        """The file as it was before this session's first change to it, in assistant\\backups\\<time>\\."""
        if f in self.backed_up:
            return
        target = self.backup_dir / rel(f)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, target)
        self.backed_up.add(f)
        say(dim(f"   · the original is kept as {target.relative_to(ROOT)}"))

    def approve(self, kind, question):
        """Your yes or no. 'a' approves this kind (edits, or commands) for the rest of the session."""
        if self.auto[kind]:
            say(dim("   (approved: always for this session)"))
            return True, ""
        if not self.interactive:
            say(dim("   (declined: no one is at the keyboard to approve it)"))
            return False, "no one was at the keyboard to approve it"
        try:
            while True:
                answer = input(f"   {question} [y]es / [n]o / [a]lways this session: ").strip().lower()
                if answer in ("y", "yes"):
                    return True, ""
                if answer in ("a", "always"):
                    self.auto[kind] = True
                    return True, ""
                if answer in ("n", "no"):
                    return False, input("   Why not? Claude reads this (Enter to skip): ").strip()
        except EOFError:
            return False, "no one was at the keyboard to approve it"

    def ask_yes(self, question):
        if not self.interactive:
            return False
        try:
            return input(f"   {question} [y/n]: ").strip().lower() in ("y", "yes")
        except EOFError:
            return False


def echo_content(content):
    """The response's blocks as they go back to Claude. After a mid-reply fallback to another model, the blocks
    before the last fallback marker that only the first model can use (its thinking, its tool calls) are left out,
    and those tool calls are never run; the marker itself stays where it was."""
    blocks = list(content)
    last = max((i for i, b in enumerate(blocks) if b.type == "fallback"), default=None)
    if last is None:
        return blocks
    return [b for i, b in enumerate(blocks) if i >= last or b.type in ("text", "fallback")]


def run_command(command, timeout_s):
    """Run a PowerShell command in the project folder, show its output as it comes, and return the end of it.
    `python` is this assistant's Python. API keys are taken out of the command's environment."""
    env = {k: v for k, v in os.environ.items()
           if not re.search(r"KEY|TOKEN|SECRET|PASSWORD", k, re.IGNORECASE)}
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    argv = (["powershell", "-NoProfile", "-NonInteractive", "-Command", command] if os.name == "nt"
            else ["bash", "-c", command])
    start = time.time()
    proc = subprocess.Popen(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    lines = []

    def pump():
        for line in proc.stdout:
            lines.append(line.rstrip("\n"))
            say(dim("   | " + line.rstrip("\n")[:200]))

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout_s)
        timed_out = False
    except subprocess.TimeoutExpired:
        proc.kill()
        code, timed_out = proc.wait(), True
    except KeyboardInterrupt:
        proc.kill()
        proc.wait()
        raise
    reader.join(timeout=5)
    output = "\n".join(lines)
    if len(output) > MAX_RESULT_CHARS:
        output = output[:3000] + "\n[... middle left out ...]\n" + output[-(MAX_RESULT_CHARS - 3500):]
    took = time.time() - start
    head = (f"Stopped after {timeout_s} s (time limit)." if timed_out else f"Exit code {code} after {took:.0f} s.")
    return head + "\n" + (output or "(no output)")


SYSTEM = """You are working with the user on their project, Interview Twin, in the folder {root} on their Windows \
computer. They ask you to explain parts of it, find problems, or change it.

Your tools run on their computer: list_files, read_file and search to look at the project; edit_file and \
write_file to change it; run_command for PowerShell commands such as the tests. The user sees every edit and \
command first and approves or declines it, sometimes with a reason. Follow their reason.

How to work:
- Look at the actual code before you answer or change anything, and name the places you mean as path:line.
- Keep each change as small as the request allows, in the style of the code around it.
- After a change to the app, check that it compiles and run the quick tests, then tell the user the result \
plainly, including any failure.
- The user runs the app with their microphone; when a change needs a live check, tell them what to try.
- Never ask for, print or write an API key.
- The user reads your answers in a terminal: write plain, short paragraphs and simple lists, without tables.

Project notes (PROJECT_NOTES.md in the project folder):
<project_notes>
{notes}
</project_notes>"""

HELP = """Type a question or a request, then Enter. For several lines, type \"\"\" on a line of its own before and after.
  /new            start a new conversation (cheaper: Claude forgets this one)
  /effort LEVEL   low, medium, high (default), xhigh or max: lower is cheaper and faster, higher thinks harder
  /cost           what this session has cost so far
  /exit           stop (or Ctrl+C at the prompt)
While Claude works, Ctrl+C stops it. Edits keep a copy of the original in assistant\\backups."""


def read_request():
    first = input("\n" + paint("1", "You: ")).strip()
    if first != '"""':
        return first
    lines = []
    while True:
        line = input()
        if line.strip() == '"""':
            return "\n".join(lines).strip()
        lines.append(line)


def main(argv=None):
    global COLOR
    p = argparse.ArgumentParser(description="Ask Claude about the Interview Twin project, or ask it for a change.")
    p.add_argument("question", nargs="*", help="one question or request, then stop (default: a conversation)")
    p.add_argument("--effort", choices=EFFORTS, default="high", help="how hard Claude thinks (default high)")
    p.add_argument("--model", default=MODEL, help=f"the Claude model (default {MODEL})")
    p.add_argument("--auto-edit", action="store_true", help="apply edits without asking (commands still ask)")
    p.add_argument("--show-thinking", action="store_true", help="show summaries of Claude's thinking")
    p.add_argument("--no-color", action="store_true", help="plain text, no colours")
    args = p.parse_args(argv)
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(errors="replace")
    COLOR = sys.stdout.isatty() and not args.no_color and "NO_COLOR" not in os.environ
    if COLOR and os.name == "nt":
        os.system("")  # turns on colour codes in the Windows console
    say(paint("1", "Interview Twin assistant") + dim(f"  ({args.model}, effort {args.effort}, project {ROOT})"))
    client = make_client()
    bot = Assistant(client, args.model, args.effort, args.auto_edit, args.show_thinking,
                    interactive=sys.stdin.isatty())
    if args.question:
        bot.turn(" ".join(args.question))
        return
    say(HELP)
    while True:
        try:
            text = read_request()
        except (KeyboardInterrupt, EOFError):
            say()
            break
        if not text:
            continue
        if text in ("/exit", "/quit"):
            break
        if text == "/help":
            say(HELP)
        elif text == "/new":
            bot.new_conversation()
            say(dim("   New conversation. The project notes were read again."))
        elif text.startswith("/effort"):
            level = text.split()[-1]
            if level in EFFORTS:
                bot.effort = level
                say(dim(f"   Effort is now {level}."))
            else:
                say(dim(f"   Choose one of: {', '.join(EFFORTS)}"))
        elif text == "/cost":
            say(dim(f"   This conversation ${bot.conversation_cost:.2f}; since start ${bot.total_cost:.2f} "
                    "(estimated from Anthropic's list prices)."))
        elif text.startswith("/"):
            say(dim("   Unknown command. Type /help."))
        else:
            bot.turn(text)
    say(dim(f"Total for this session: ${bot.total_cost:.2f}. The conversation is saved in "
            f"{bot.log_path.relative_to(ROOT)}"))


if __name__ == "__main__":
    main()
