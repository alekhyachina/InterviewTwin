"""The key prompt: stars, Backspace, Ctrl+V arriving as a key (pasted from a fake clipboard: the real one is never
read), stray line ends and arrow keys; refused keys asked again; and two obviously fake keys checked against the real
Gradium and Anthropic services.   python test_keys.py <app folder>"""
import io, os, sys, types

sys.path.insert(0, sys.argv[1])
import msvcrt
import interview_twin_live as app
READ = app.read_secret  # the real prompt, kept before the test replaces it

ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(f"{'ok ' if cond else 'BAD'} {name} {detail}")


def scripted(keys, clip="", answers=None):
    """Run read_secret with these key presses; return (value, what was printed)."""
    it = iter(keys)
    old = (msvcrt.getwch, sys.stdin, sys.stdout, app.clipboard_text)
    msvcrt.getwch = lambda: next(it)
    sys.stdin = types.SimpleNamespace(isatty=lambda: True)
    out = io.StringIO()
    sys.stdout = out
    app.clipboard_text = lambda: clip
    try:
        return READ("Key: "), out.getvalue()
    finally:
        msvcrt.getwch, sys.stdin, sys.stdout, app.clipboard_text = old


v, shown = scripted(["\x16", "\r"], clip="  gsk_FAKEKEY123\r\n")
check("Ctrl+V as a key pastes the clipboard", v == "gsk_FAKEKEY123" and shown.count("*") == 14, repr(shown))
v, shown = scripted(list("gsk_ab") + ["\x08", "c", "\r"])
check("typed characters show as stars; Backspace works", v == "gsk_ac" and "\b \b" in shown, repr(shown))
v, _ = scripted(["\n"] + list("xyz") + ["\r"])
check("a stray line end before the key is skipped", v == "xyz")
v, _ = scripted(list("ab") + ["\xe0", "K", "\x00", ";"] + list("c") + ["\r"])
check("arrow and function keys are ignored", v == "abc")
v, _ = scripted(list("abc") + ["\r", "\n"])
check("Enter ends the key", v == "abc")
try:
    scripted(["a", "\x03"])
    check("Ctrl+C stops", False)
except KeyboardInterrupt:
    check("Ctrl+C stops", True)

# refused, then accepted: asked again, and only the accepted key is kept for this run
os.environ.pop("FAKE_KEY", None)
tries = iter([("\x16", "bad key"), ("\x16", "gsk_GOOD")])
real_read = app.read_secret


def fake_read(prompt):
    keys, clip = next(tries)
    return scripted([keys, "\r"], clip=clip)[0]


app.read_secret = fake_read
lines = []
real_say = app.say_line
app.say_line = lambda s="": lines.append(s)
v = app.key_from_env_or_ask("FAKE_KEY", "Gradium API key", lambda k: None if k == "gsk_GOOD" else "Gradium says it is invalid")
check("a refused key is asked for again", v == "gsk_GOOD" and os.environ["FAKE_KEY"] == "gsk_GOOD", str(lines))
os.environ["FAKE_KEY"] = "stale"
tries = iter([("\x16", "gsk_GOOD")])
lines.clear()
v = app.key_from_env_or_ask("FAKE_KEY", "Gradium API key", lambda k: None if k == "gsk_GOOD" else "Gradium says it is invalid")
check("a refused key in the environment is asked for again", v == "gsk_GOOD" and "FAKE_KEY is set" in lines[0], str(lines))
app.read_secret, app.say_line = real_read, real_say
os.environ.pop("FAKE_KEY", None)

# the real services, with keys that cannot work
p = app.gradium_key_problem("gsk_not_a_real_key_for_testing")
check("Gradium refuses a fake key", p and "401" in p, repr(p))
check("a key with a hidden character is refused at once", app.gradium_key_problem("\x16") == "it has spaces or hidden characters in it")
p = app.anthropic_key_problem("sk-ant-not-a-real-key-for-testing")
check("Anthropic refuses a fake key", p and "401" in p, repr(p))
print("ALL OK" if ok else "FAILED")
