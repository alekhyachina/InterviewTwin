"""Offline test of assistant.py: a fake Claude scripts each reply, in a temporary project folder. No key, no cost.
    python assistant\\test_assistant.py"""
import builtins
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

import anthropic
import httpx2 as httpx  # the HTTP library of anthropic 2.x

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import assistant as A  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(f"{'ok ' if cond else 'BAD'} {name}{'  ' + str(detail) if detail and not cond else ''}")


# ---------------------------------------------------------------------------------------------- a project to work on
TMP = Path(tempfile.mkdtemp()).resolve()
A.ROOT, A.NOTES, A.BACKUPS, A.LOGS = TMP, TMP / "PROJECT_NOTES.md", TMP / "assistant" / "backups", TMP / "assistant" / "logs"
(TMP / "PROJECT_NOTES.md").write_text("Test project notes.", encoding="utf-8")
APP = TMP / "app.py"
APP.write_bytes(b"def foo():\r\n    return 1\r\n\r\n\r\ndef bar():\r\n    return 1\r\n")
(TMP.parent / "outside.txt").write_text("secret", encoding="utf-8")
(TMP / "big.py").write_text("x = 1\n" * 1200, encoding="utf-8")


# ---------------------------------------------------------------------------------------------- a fake Claude
def text(t):
    return NS(type="text", text=t)


def think():
    return NS(type="thinking", thinking="", signature="sig")


def use(i, name, **inp):
    return NS(type="tool_use", id=i, name=name, input=inp)


def fallback():
    return NS(type="fallback", to=NS(model="claude-opus-4-8"))


def usage(i=1000, o=100, w=0, r=0):
    return NS(input_tokens=i, output_tokens=o, cache_creation_input_tokens=w, cache_read_input_tokens=r)


def reply(content, stop="end_turn", u=None):
    return NS(content=content, stop_reason=stop, model="claude-opus-5-5", usage=u or usage(), stop_details=None)


class Stream:
    def __init__(self, item):
        self.item = item

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        if isinstance(self.item, BaseException):
            raise self.item
        for b in self.item.content:
            yield NS(type="content_block_start", content_block=b)
            if b.type == "text":
                yield NS(type="content_block_delta", delta=NS(type="text_delta", text=b.text))

    def get_final_message(self):
        return self.item


class FakeClient:
    def __init__(self, script, beta_typeerror=False, beta_fallback_400=False):
        self.script, self.calls = list(script), []
        self.beta_typeerror, self.beta_fallback_400 = beta_typeerror, beta_fallback_400
        self.beta = NS(messages=NS(stream=self.beta_stream))
        self.messages = NS(stream=lambda **kw: self.stream(False, kw))

    def beta_stream(self, **kw):
        if self.beta_typeerror:
            raise TypeError("stream() got an unexpected keyword argument 'fallbacks'")
        if self.beta_fallback_400:
            self.calls.append(("beta-400", kw))
            req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
            raise anthropic.BadRequestError("fallbacks: not supported", response=httpx.Response(400, request=req),
                                            body=None)
        return self.stream(True, kw)

    def stream(self, beta, kw):
        self.calls.append(("beta" if beta else "plain", kw))
        check_history(kw["messages"], "request history valid")
        return Stream(self.script.pop(0))


def check_history(messages, name):
    """The rules the API enforces: user first; every tool call answered in the next message."""
    good = bool(messages) and messages[0]["role"] == "user"
    for i, m in enumerate(messages):
        if m["role"] != "assistant":
            continue
        ids = [b.id for b in m["content"] if b.type == "tool_use"]
        if ids:
            nxt = messages[i + 1] if i + 1 < len(messages) else None
            got = [r["tool_use_id"] for r in nxt["content"]] if nxt and nxt["role"] == "user" and isinstance(
                nxt["content"], list) else []
            good &= got == ids
    if not good:
        check(name, False, [(m["role"], m["content"] if isinstance(m["content"], str) else
                             [getattr(b, "type", b.get("type") if isinstance(b, dict) else b) for b in m["content"]])
                            for m in messages])


ANSWERS = []


def fake_input(prompt=""):
    print(prompt, end="")
    if not ANSWERS:
        raise AssertionError(f"unexpected question: {prompt}")
    a = ANSWERS.pop(0)
    if isinstance(a, BaseException):
        raise a
    print(a)
    return a


builtins.input = fake_input


def bot_with(script, **kw):
    client = FakeClient(script, **{k: kw.pop(k) for k in ("beta_typeerror", "beta_fallback_400") if k in kw})
    return A.Assistant(client, **kw), client


def results(bot, n=-1):
    return {r["tool_use_id"]: r for r in bot.messages[n]["content"]}


# ---------------------------------------------------------------------------------------------- 1. a question
bot, client = bot_with([reply([think(), text("Looking."), use("t1", "search", pattern="def foo"),
                               use("t2", "read_file", path="app.py", offset=1, limit=2),
                               use("t3", "list_files")], "tool_use"),
                        reply([text("foo is at app.py:1")])])
bot.turn("Where is foo?")
r = results(bot, 2)
check("search finds the line", "app.py:1: def foo():" in r["t1"]["content"], r["t1"]["content"])
check("read_file numbers lines and pages", "     1\tdef foo():" in r["t2"]["content"]
      and "next part starts at offset 3" in r["t2"]["content"], r["t2"]["content"])
check("list_files lists the project", "app.py" in r["t3"]["content"] and "PROJECT_NOTES.md" in r["t3"]["content"])
check("history: user, assistant, results, assistant", [m["role"] for m in bot.messages] ==
      ["user", "assistant", "user", "assistant"])
check("thinking blocks are kept in the history", bot.messages[1]["content"][0].type == "thinking")
kind, kw = client.calls[0]
check("requests go to the beta endpoint with server-side fallbacks",
      kind == "beta" and kw["betas"] == [A.FALLBACK_BETA] and kw["fallbacks"] == "default")
check("model, adaptive thinking, effort, caching", kw["model"] == "claude-opus-5-5"
      and kw["thinking"]["type"] == "adaptive" and kw["output_config"] == {"effort": "high"}
      and kw["cache_control"] == {"type": "ephemeral"} and "Test project notes." in kw["system"])
check("every tool streams its input eagerly", all(t["eager_input_streaming"] is True for t in kw["tools"]))
check("no forced tool choice (400 on this model)", "tool_choice" not in kw)

# ---------------------------------------------------------------------------------------------- 2. an edit, approved
ANSWERS[:] = ["y"]
bot, client = bot_with([reply([use("e1", "edit_file", path="app.py", old_text="def foo():\n    return 1\n",
                                   new_text="def foo():\n    return 2\n")], "tool_use"), reply([text("Done.")])])
bot.turn("Make foo return 2")
data = APP.read_bytes()
check("the edit is applied", b"def foo():\r\n    return 2\r\n" in data, data)
check("Windows line endings are kept", data.count(b"\r\n") == 6 and data.count(b"\n") == 6, data)
backups = list(A.BACKUPS.rglob("app.py"))
check("the original is backed up", backups and b"return 1\r\n    " not in backups[0].read_bytes()
      and backups[0].read_bytes().count(b"return 1") == 2)
check("the result tells Claude the line", "line 1" in results(bot, 2)["e1"]["content"])

# ---------------------------------------------------------------------------------------------- 3. declined, with a reason
ANSWERS[:] = ["n", "keep foo as it is"]
before = APP.read_bytes()
bot, _ = bot_with([reply([use("e2", "edit_file", path="app.py", old_text="return 2", new_text="return 3")],
                         "tool_use"), reply([text("OK, left it.")])])
bot.turn("Make foo return 3")
r = results(bot, 2)["e2"]
check("a declined edit changes nothing", APP.read_bytes() == before)
check("Claude reads the reason", r["is_error"] is False and "keep foo as it is" in r["content"], r)

# ---------------------------------------------------------------------------------------------- 4-6. bad inputs
bot, _ = bot_with([reply([use("b1", "edit_file", path="app.py", old_text="x"),
                          use("b2", "read_file", path="../outside.txt"),
                          use("b3", "edit_file", path="app.py", old_text="    return", new_text="    yield"),
                          use("b4", "read_file", path=str(TMP / "app.py"), offset="3"),
                          use("b5", "write_file", path="big.py", content="x = 2\n")], "tool_use"),
                   reply([text("Sorry.")])])
bot.turn("Try things")
r = results(bot, 2)
check("a malformed input is not run (INVALID_JSON)", r["b1"]["is_error"] and "INVALID_JSON" in r["b1"]["content"])
check("a path outside the project is refused", r["b2"]["is_error"] and "outside the project" in r["b2"]["content"]
      and "secret" not in r["b2"]["content"])
check("a non-unique old_text is refused", r["b3"]["is_error"] and "appears 2 times" in r["b3"]["content"])
check("a wrong type is refused", r["b4"]["is_error"] and "INVALID_JSON" in r["b4"]["content"])
check("a whole large file is not replaced", r["b5"]["is_error"] and "edit_file" in r["b5"]["content"])
check("nothing changed", APP.read_bytes() == before)

# ---------------------------------------------------------------------------------------------- 7. commands
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-not-a-real-key"
ANSWERS[:] = ["y", "y"]
bot, _ = bot_with([reply([use("c1", "run_command", command='python -c "print(6*7)"'),
                          use("c2", "run_command",
                              command="python -c \"import os; print('KEY SEEN' if any('KEY' in k for k in os.environ) else 'NO KEYS')\"")],
                         "tool_use"), reply([text("42.")])])
bot.turn("Compute 6 times 7")
r = results(bot, 2)
check("a command runs and its output returns", "Exit code 0" in r["c1"]["content"] and "42" in r["c1"]["content"],
      r["c1"]["content"])
check("commands run without the API keys", "NO KEYS" in r["c2"]["content"], r["c2"]["content"])
os.environ.pop("ANTHROPIC_API_KEY")

# ---------------------------------------------------------------------------------------------- 8. a mid-reply fallback
ANSWERS[:] = []
bot, _ = bot_with([reply([think(), text("partial "), use("x1", "read_file", path="app.py"), fallback(), think(),
                          text("after"), use("x2", "read_file", path="app.py")], "tool_use"),
                   reply([text("Done.")])])
bot.turn("Read app.py")
check("before the fallback marker only text is echoed; the marker stays",
      [b.type for b in bot.messages[1]["content"]] == ["text", "fallback", "thinking", "text", "tool_use"])
check("only the tool call after the marker runs", list(results(bot, 2)) == ["x2"])

# ---------------------------------------------------------------------------------------------- 9. older SDK, or 400
bot, client = bot_with([reply([text("Hi.")])], beta_typeerror=True)
bot.turn("Hello")
check("an SDK without fallbacks uses the plain endpoint", client.calls[-1][0] == "plain" and not bot.fallbacks)
bot, client = bot_with([reply([text("Hi.")])], beta_fallback_400=True)
bot.turn("Hello")
check("a 400 about fallbacks retries without them", [c[0] for c in client.calls] == ["beta-400", "plain"]
      and not bot.fallbacks and bot.messages[-1]["role"] == "assistant")

# ---------------------------------------------------------------------------------------------- 10-12. stops
bot, _ = bot_with([reply([text("partial")], "refusal")])
bot.turn("Something")
check("a refused reply is not kept", [m["role"] for m in bot.messages] == ["user"])
bot, _ = bot_with([reply([use("m1", "write_file", path="new.txt", content="cut")], "max_tokens")])
bot.turn("Write")
check("a tool call cut off at max_tokens is not run or kept", not (TMP / "new.txt").exists()
      and [m["role"] for m in bot.messages] == ["user"])
bot, client = bot_with([ValueError("bad json"), reply([text("Second try.")])])
bot.turn("Again")
check("a garbled tool input is asked again", len(client.calls) == 2 and bot.messages[-1]["role"] == "assistant")
req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
bot, _ = bot_with([anthropic.RateLimitError("slow down", response=httpx.Response(429, request=req), body=None),
                   reply([text("Back.")])])
bot.turn("First")
bot.turn("go on")
check("after an API error the conversation goes on", [m["role"] for m in bot.messages] == ["user", "user", "assistant"])

# ---------------------------------------------------------------------------------------------- 13. cost
bot, _ = bot_with([reply([text("x")], u=usage(1000, 100, 2000, 10000))])
bot.turn("Cost?")
check("cost at Opus 5.5 list prices", abs(bot.total_cost - 0.018) < 1e-9, bot.total_cost)
bot, _ = bot_with([reply([text("x")], u=NS(input_tokens=1, output_tokens=1, cache_creation_input_tokens=0,
                                            cache_read_input_tokens=0,
                                            iterations=[usage(1000, 0), usage(1000, 100)]))])
bot.turn("Cost with a fallback?")
check("a fallback's attempts are all counted", abs(bot.total_cost - 0.010) < 1e-9, bot.total_cost)

# ---------------------------------------------------------------------------------------------- 14-15. Ctrl+C
ANSWERS[:] = [KeyboardInterrupt()]
bot, _ = bot_with([reply([use("k1", "edit_file", path="app.py", old_text="def bar", new_text="def baz"),
                          use("k2", "read_file", path="app.py")], "tool_use")])
bot.turn("Rename bar")
r = results(bot, -1)
check("Ctrl+C at a question answers every call", list(r) == ["k1", "k2"] and all(x["is_error"] for x in r.values()))
check("and changes nothing", APP.read_bytes() == before)
bot, _ = bot_with([reply([text("Fine.")])])
bot.messages = [{"role": "user", "content": "x"}, {"role": "assistant", "content": [use("o1", "list_files")]}]
bot.turn("Next")
check("an unanswered call from a stop is answered before the next request",
      [m["role"] for m in bot.messages] == ["user", "assistant", "user", "user", "assistant"])

# ---------------------------------------------------------------------------------------------- 16. new file, always
ANSWERS[:] = ["a"]
bot, _ = bot_with([reply([use("w1", "write_file", path="notes/todo.md", content="- one\n- two\n"),
                          use("w2", "edit_file", path="notes/todo.md", old_text="- two", new_text="- three")],
                         "tool_use"), reply([text("Written.")])])
bot.turn("Make a todo")
check("a new file is created", (TMP / "notes" / "todo.md").read_text(encoding="utf-8") == "- one\n- three\n")
check("'always' approves the later edit without asking", not ANSWERS)

# ---------------------------------------------------------------------------------------------- 17. the conversation loop
ANSWERS[:] = ["/effort medium", "/help", "/cost", "/new", "What is foo?", "/exit"]
client = FakeClient([reply([text("A function.")])])
A.make_client = lambda: client
sys.stdin.isatty = lambda: True
A.main([])
kw = client.calls[0][1]
check("/effort changes the next request", kw["output_config"] == {"effort": "medium"})
check("the log is written", any(p.read_text(encoding="utf-8").count("What is foo?") for p in A.LOGS.glob("*.md")))

print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
