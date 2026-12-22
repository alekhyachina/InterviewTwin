"""Speakable script: rewrites numbers, money, dates, times, codes, units and abbreviations the way a person says them.

The same rules as cells 3 to 5 of the Interview Twin notebook."""
# 3. Speakable script, part 1: numbers, money, dates, times and codes in words
import re, unicodedata

ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
        "fourteen fifteen sixteen seventeen eighteen nineteen").split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
BIG = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]
SCALE = {"k": "thousand", "K": "thousand", "M": "million", "B": "billion", "T": "trillion"}
MONTHS = ("January February March April May June July August September "
          "October November December").split()
MON = {m[:3].lower(): m for m in MONTHS}
MON["sept"] = "September"
DAYS = {"mon": "Monday", "tue": "Tuesday", "tues": "Tuesday", "wed": "Wednesday",
        "thu": "Thursday", "thur": "Thursday", "thurs": "Thursday", "fri": "Friday",
        "sat": "Saturday", "sun": "Sunday"}


def words(n):
    """Integer to English words: 1250 -> one thousand two hundred fifty."""
    n = int(n)
    if n < 0:
        return "minus " + words(-n)
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("-" + ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return ONES[n // 100] + " hundred" + (" " + words(n % 100) if n % 100 else "")
    for size, name in BIG:
        if n >= size:
            return words(n // size) + " " + name + (" " + words(n % size) if n % size else "")


def ordinal(n):
    w = words(n)
    head, _, last = w.rpartition(" ")
    if "-" in last:
        h2, _, last = last.rpartition("-")
        head = (head + " " + h2 + "-").strip() if head else h2 + "-"
        sep = ""
    else:
        sep = " " if head else ""
    special = {"one": "first", "two": "second", "three": "third", "five": "fifth",
               "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}
    if last in special:
        last = special[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return (head + sep + last) if head else last


def digits(s):
    """Read every digit on its own: 0142 -> zero one four two."""
    return " ".join(ONES[int(d)] for d in s if d.isdigit())


def grouped_digits(s, size=4):
    s = re.sub(r"\D", "", s)
    groups = [s[i:i + size] for i in range(0, len(s), size)]
    return ", ".join(digits(g) for g in groups)


def decimal(s):
    """Read a number with commas and decimals: 1,019.4 -> one thousand nineteen point four."""
    s = s.replace(",", "")
    whole, _, frac = s.partition(".")
    out = words(int(whole or 0))
    if frac:
        out += " point " + digits(frac)
    return out


def year(y):
    y = int(y)
    if 2000 <= y <= 2009 or y % 1000 == 0:
        return words(y)
    hi, lo = divmod(y, 100)
    if lo == 0:
        return words(hi) + " hundred"
    if lo < 10:
        return words(hi) + " oh " + ONES[lo]
    return words(hi) + " " + words(lo)


def money(amount, scale=None):
    amount = amount.replace(",", "")
    if scale:
        return decimal(amount) + " " + SCALE[scale] + " dollars"
    whole, _, cents = amount.partition(".")
    d = int(whole or 0)
    c = int((cents + "00")[:2]) if cents else 0
    parts = []
    if d or not c:
        parts.append(words(d) + (" dollar" if d == 1 else " dollars"))
    if c:
        parts.append(words(c) + (" cent" if c == 1 else " cents"))
    return " and ".join(parts)


def clock(h, m, ampm=None):
    h, m = int(h), int(m)
    if ampm:
        suffix = "A M" if ampm.lower().startswith("a") else "P M"
    else:
        suffix = "A M" if h < 12 else "P M"
    h12 = h % 12 or 12
    mins = "" if m == 0 else (" oh " + ONES[m] if m < 10 else " " + words(m))
    return f"{words(h12)}{mins} {suffix}"


def spell(token):
    """Spell a code one character at a time: GPU-417-Q4 -> G P U dash four one seven dash Q four."""
    out = []
    for ch in token:
        if ch.isdigit():
            out.append(ONES[int(ch)])
        elif ch.isalpha():
            out.append(ch.upper())
        elif ch == "-":
            out.append("dash")
        elif ch == "/":
            out.append("slash")
        elif ch == ".":
            out.append("dot")
    return " ".join(out)


# 4. Speakable script, part 2: abbreviations, units, symbols and code
ABBREV = {  # exact, case-sensitive, matched as whole words
    "Dr.": "Doctor", "Dept.": "Department", "govt.": "government", "Ref. no.": "Reference number",
    "Confirmation no.": "Confirmation number", "no.": "number", "Intl.": "International",
    "incl.": "including", "vs.": "versus", "ph.": "phone", "NB:": "Note:", "POC:": "Point of contact:",
    "w/": "with", "Apt": "Apartment", "approx.": "approximately", "e.g.": "for example",
    "i.e.": "that is", "et al.": "and colleagues", "YoY": "year over year", "QoQ": "quarter over quarter",
    "non-GAAP": "non-gap", "GAAP": "gap", "Rx:": "Prescription:", "PO": "by mouth", "BID": "twice a day",
    "TID": "three times a day", "QID": "four times a day", "qHS": "at bedtime", "qhs": "at bedtime",
    "QD": "once a day", "PRN": "as needed", "nocte": "at night", "NKDA": "no known drug allergies",
    "dep": "departs", "arr": "arrives", "req": "requests", "cc": "C C", "MKTP": "marketplace",
    "A/S": "A S", "LoRA": "Lora", "cuDNN": "C U D N N", "pass@1": "pass at one", "FY26": "fiscal year twenty-six",
    "En→De": "English to German", "seq len": "sequence length", "Co-pay": "co-pay", "ER": "extended release",
}
STREET_SUFFIX = {"St": "Street", "St.": "Street", "Ave": "Avenue", "Ave.": "Avenue", "Rd": "Road",
                 "Rd.": "Road", "Blvd": "Boulevard"}
STATES = {"CA": "California", "NY": "New York", "TX": "Texas", "WA": "Washington", "MA": "Massachusetts"}
UNITS = {"mg": "milligrams", "mcg": "micrograms", "ml": "milliliters", "mL": "milliliters", "mm": "millimeters",
         "cm": "centimeters", "km": "kilometers", "kg": "kilograms", "g": "grams", "lb": "pounds",
         "lbs": "pounds", "oz": "ounces", "h": "hours", "hr": "hours", "hrs": "hours", "min": "minutes",
         "s": "seconds", "ms": "milliseconds", "m": "meters", "GB": "gigabytes", "GiB": "gibibytes",
         "MB": "megabytes", "TB": "terabytes", "tsp": "teaspoons", "tbsp": "tablespoons", "°F": "degrees Fahrenheit",
         "°C": "degrees Celsius", "°": "degrees"}
PER = {"hr": "hour", "h": "hour", "min": "minute", "day": "day", "s": "second", "mo": "month", "yr": "year"}
SAY_AS_WORD = {"CUDA": "Cuda", "BLEU": "blue", "ELO": "Elo", "SHA": "Shah", "JSON": "Jason",
               "NASA": "NASA", "POST": "POST", "GET": "GET", "NVIDIA": "Nvidia", "TRITON": "Triton",
               "OCT": "October", "NOV": "November", "DEC": "December", "FLOPs": "flops", "AMAZON": "Amazon",
               "COM": "com", "ZELLE": "Zelle", "DOORDASH": "DoorDash", "PAYROLL": "payroll", "PDF": "P D F",
               "PATH": "path", "PIN": "PIN"}
GREEK = {"α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta", "Δ": "delta", "ε": "epsilon", "η": "eta",
         "θ": "theta", "λ": "lambda", "μ": "mu", "π": "pi", "σ": "sigma", "Σ": "sigma", "τ": "tau",
         "φ": "phi", "ω": "omega", "∇": "nabla"}
SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹ⁿᵗᵀ", "0123456789ntT")
SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")


def detect_domain(text):
    if re.search(r"`|^def |self\.|&&|::", text):
        return "code"
    if re.search(r"JSON|/v\d|=/|[A-Z]+_[A-Z]+=", text):
        return "docs"
    if re.search(r"[θλβεμηαΔ∈ℝ√‖≪∇]|et al\.", text):
        return "paper"
    if re.search(r"\$|Invoice|Statement|balance|\bDR\b|\bCR\b", text):
        return "money"
    if re.search(r"\b(Rx|mg|tablet|BID|qHS|PO)\b", text):
        return "medical"
    return "general"


# ---------- code ----------
CODE_WORDS = {"py": "pie", "pytest": "pie test", "torchrun": "torch run", "kv": "K V", "src": "source",
              "ts": "T S", "utf8": "U T F eight", "realloc": "re-alloc", "nproc": "N proc", "def": "def",
              "gpt2": "G P T two", "yaml": "yaml", "cfg": "config", "usr": "user", "cuda": "Cuda",
              "dev": "dev", "bin": "bin", "args": "args", "init": "init"}


def code_words(code):
    s = code
    s = re.sub(r"\bO\((\w+)\)", r"O of \1", s)
    s = re.sub(r"\.\[(\w+)\]", r" dot \1 ", s)
    s = re.sub(r"(^|\s)#\s", r"\1 comment: ", s)
    s = re.sub(r"(\d)\.(\d)", r"\1 point \2", s)
    s = re.sub(r"(?<=[A-Za-z])-(?=\d)", " ", s)
    for sym, say in [("->", " returns "), ("+=", " plus equals "), ("==", " equals equals "),
                     ("&&", " and then "), ("::", " colon colon "), ("--", " dash dash "),
                     ("=", " equals "), ("+", " plus "), ("|", " or "), ("#", " hash ")]:
        s = s.replace(sym, say)
    s = re.sub(r"(^|\s)-(\w)", r"\1 dash \2", s)
    s = re.sub(r"(?<=[\w\]\)])\.(?=\w)", " dot ", s)
    s = s.replace("/", " slash ")
    s = s.replace("_", " ")
    s = re.sub(r"[\[\]{}()'\"`]", " ", s)
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    s = re.sub(r"\b[A-Za-z]+\d*\b", lambda m: CODE_WORDS.get(m.group(0), m.group(0)), s)
    s = re.sub(r"\b[b-df-hj-np-tv-xz]{2,4}\b", lambda m: " ".join(m.group(0).upper()), s)
    s = re.sub(r"\b([a-z]+)(\d+)\b", lambda m: m.group(1) + " " + words(m.group(2)), s)
    s = re.sub(r"\d+", lambda m: words(m.group(0)), s)
    return re.sub(r"\s+", " ", s).strip()


def _code_span(m):
    return ", " + code_words(m.group(1)) + ", "


# 5. Speakable script, part 3: the rules, applied in order
import re, unicodedata

def speakable(text, domain=None):
    """Rewrite text so that a voice reads names, numbers, dates, codes and symbols correctly."""
    domain = domain or detect_domain(text)
    t = unicodedata.normalize("NFC", text).replace("’", "'").replace(" ", " ")

    # code
    t = re.sub(r"`([^`]+)`", _code_span, t)
    if domain == "code" and t.lstrip().startswith("def "):
        t = code_words(t)
    t = re.sub(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", lambda m: m.group(0).replace("_", " "), t)
    t = re.sub(r"\b([A-Za-z][A-Za-z ]*?[A-Za-z])=(?=\S)", r"\1 equals ", t)
    t = re.sub(r"(?<![\w.])(/[\w.\-]+)+", lambda m: " " + code_words(m.group(0)) + " ", t)
    t = re.sub(r"\b[a-z]\w*(?:_\w+)+\b", lambda m: m.group(0).replace("_", " "), t)
    t = re.sub(r"\b(\w+)\.(py|ts|js|yaml|json|md|txt|csv)\b", lambda m: m.group(1) + " dot " + CODE_WORDS.get(m.group(2), spell(m.group(2))), t)
    t = re.sub(r"(?<=[A-Za-z])\.(?=[A-Z]{2,}\b)", " dot ", t)  # AMAZON.COM
    t = re.sub(r"#(\d+)", lambda m: "number " + words(m.group(1)), t)
    t = re.sub(r"#\s*(?=[A-Z0-9])", "number ", t)
    t = re.sub(r"\b([A-Z]{3,})/(?=[A-Z0-9])", r"\1, ", t)
    t = re.sub(r"(?<=[A-Z0-9])/([A-Z]{3,})\b", r", \1", t)
    t = re.sub(r"\b([A-Za-z][A-Za-z ]*?[A-Za-z])=(?=\S)", r"\1 equals ", t)
    t = re.sub(r"\b([A-Z]{2,})-([a-z])", r"\1 \2", t)
    t = re.sub(r"\b([A-Z][a-z]+[A-Za-z]*)-(\d[\d.]*)(?:-(\d+[BMK]))?\b", lambda m: m.group(1) + " " + m.group(2) + (", " + m.group(3) if m.group(3) else ""), t)
    t = re.sub(r"\b([A-Z]\d+)-(\d+)(GB|GiB|TB)\b", r"\1, \2\3", t)
    t = re.sub(r"\b([A-Z]{2,})-([A-Z][a-z])", r"\1 \2", t)
    t = re.sub(r"(?<!\w)@(\w+)", lambda m: "at " + (spell(m.group(1)) if len(m.group(1)) <= 4 else m.group(1)), t)

    # word-level abbreviations (before punctuation is touched)
    for k in sorted(ABBREV, key=len, reverse=True):
        t = re.sub(r"(?<![\w.])" + re.escape(k) + r"(?![\w])", ABBREV[k], t)
    t = re.sub(r"\b([A-Z][a-z]+) (St\.?|Ave\.?|Rd\.?|Blvd)(?=[\s,.]|$)", lambda m: m.group(1) + " " + STREET_SUFFIX[m.group(2)], t)
    t = re.sub(r"\b(CA|NY|TX|WA|MA) (\d{5})\b", lambda m: STATES[m.group(1)] + ", " + digits(m.group(2)), t)

    # maths
    t = t.replace("ℝⁿ", " R n ")
    t = re.sub(r"‖(.+?)‖₂²", r" the squared L two norm of \1", t)
    t = re.sub(r"‖(.+?)‖", r" the norm of \1", t)
    t = re.sub(r"E_\{\((.+?)\)\s*~\s*(\w)\}\[", r"the expectation over \1 drawn from \2 of [", t)
    t = re.sub(r"(\d+(?:\.\d+)?)\s*×\s*10([⁰¹²³⁴⁵⁶⁷⁸⁹]+)", lambda m: decimal(m.group(1)) + " times ten to the " + words(m.group(2).translate(SUP)), t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)[eE]([-+]?)(\d+)\b", lambda m: decimal(m.group(1)) + " times ten to the " + ("minus " if m.group(2) == "-" else "") + words(m.group(3)), t)
    t = re.sub(r"\^\{([^}]*)\}", r" to the \1 ", t)
    t = t.replace("²", " squared").replace("³", " cubed").replace("ᵀ", " transpose")
    t = re.sub(r"[ⁿᵗ⁰¹⁴⁵⁶⁷⁸⁹]+", lambda m: " to the " + m.group(0).translate(SUP), t)
    t = re.sub(r"(\w)_\{([^}]*)\}", r"\1 \2", t)
    t = re.sub(r"([A-Za-zα-ω])_(\w+)", r"\1 \2", t)
    t = re.sub(r"[₀-₉]+", lambda m: " " + m.group(0).translate(SUB), t)
    for g, name in GREEK.items():
        t = re.sub(re.escape(g) + r"(-?)", lambda m: " " + name + ("-" if m.group(1) else " "), t)
    t = re.sub(r"√\s*", " square root of ", t)
    t = t.replace("ℝ", " R ").replace("∈", " in ").replace("≪", " much less than ").replace("≤", " is at most ")
    t = t.replace("≥", " is at least ").replace("≈", " approximately ").replace("±", " plus or minus ")
    t = t.replace("★", " stars").replace("→", " to ").replace("−", " minus ")
    if domain == "paper":
        t = re.sub(r"\b([A-Za-z]\w*)\(", lambda m: m.group(1) + " of (", t)
        t = re.sub(r"(?<=\w)\s*\|\s*(?=\w)", " given ", t)
        t = re.sub(r"(?<=[\w)])\s*/\s*(?=[\w(√]|square)", " over ", t)
        t = re.sub(r"\b(\w)\*", r"\1 star", t)
        t = re.sub(r"(?<=\w)\s*\+\s*(?=\w)", " plus ", t)
        t = re.sub(r"(?<=[\w)])\s*×\s*(?=\w)", " by ", t)
        t = re.sub(r"\bof \(", "of ", t)
        t = re.sub(r"\b(\w+) of ([^,;.]*?)\)", r"\1 of \2,", t)

    if domain in ("docs", "code"):
        t = re.sub(r'"', "", t)
        t = re.sub(r"\s\|\s", " or ", t)
        t = re.sub(r"\b[b-df-hj-np-tv-xz]{2,4}\b", lambda m: m.group(0) if m.group(0) in UNITS else " ".join(m.group(0).upper()), t)

    # phone numbers and long digit strings
    t = re.sub(r"\+(\d{1,3})\s*\((\d{3})\)\s*(\d{3})[-\s](\d{4})", lambda m: "plus " + ", ".join(digits(g) for g in m.groups()), t)
    t = re.sub(r"\((\d{3})\)\s*(\d{3})-(\d{4})", lambda m: ", ".join(digits(g) for g in m.groups()), t)
    t = re.sub(r"\+(\d{1,3})((?:\s\d{2,4}){2,4})\b", lambda m: "plus " + digits(m.group(1)) + ", " + ", ".join(digits(g) for g in m.group(2).split()), t)
    t = re.sub(r"\b(ending|PIN|pin|OTP|plate)\s+((?:\d{3,4}\s?)+)\b", lambda m: m.group(1) + " " + ", ".join(digits(g) for g in m.group(2).split()) + " ", t)

    # codes with both letters and digits
    t = re.sub(r"\b0x([0-9A-Fa-f]+)", lambda m: "hex " + spell(m.group(1)), t)
    t = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: ordinal(int(m.group(1))), t)
    t = re.sub(r"(?i)\b(Suite|Apartment|Apt|Unit|seat|car|Gate|Terminal|Platform)\s+(\d+)([A-Z])\b", lambda m: f"{m.group(1)} {words(m.group(2))} {m.group(3)}", t)
    t = re.sub(r"(?i)\b(Suite|Apartment|Apt|Unit|seat|car|Gate|Terminal|Platform)\s+([A-Z])(\d+)\b", lambda m: f"{m.group(1)} {m.group(2)} {words(m.group(3))}", t)

    def code_token(m):
        tok = m.group(0)
        if re.fullmatch(r"\d+(GB|GiB|TB|MB|B|M|K|T)", tok):
            return tok
        core = re.sub(r"[-/]", "", tok)
        if not (re.search(r"\d", core) and re.search(r"[A-Z]", core)):
            return tok
        mm = re.fullmatch(r"([A-Z]{2,5})-(\d{1,3})", tok)
        if mm:
            a = mm.group(1)
            return (SAY_AS_WORD.get(a) or " ".join(a)) + " " + words(mm.group(2))
        if len(core) >= 6 or re.search(r"[-/]", tok) and len(core) >= 5:
            return spell(tok)
        parts = re.findall(r"[A-Z]+|\d+", tok)
        return " ".join(words(p) if p.isdigit() else (p if p in SAY_AS_WORD else " ".join(p)) for p in parts)

    t = re.sub(r"(?<![\w.,$/])(?=[A-Z0-9/-]*\d)(?=[A-Z0-9/-]*[A-Z])[A-Z0-9]+(?:[-/][A-Z0-9]+)*(?![\w.]\d)\b", code_token, t)

    # money
    t = re.sub(r"~\s*\$", "about $", t)
    t = re.sub(r"\$(\d[\d,]*(?:\.\d+)?)([kMBT])?\s*[–-]\s*\$(\d[\d,]*(?:\.\d+)?)([kMBT])\b",
               lambda m: decimal(m.group(1)) + " to " + decimal(m.group(3)) + " " + SCALE[m.group(4)] + " dollars", t)
    t = re.sub(r"\$(\d[\d,]*(?:\.\d+)?)([kMBT])\b", lambda m: money(m.group(1), m.group(2)), t)
    t = re.sub(r"\$(\d[\d,]*(?:\.\d\d)?)", lambda m: money(m.group(1)), t)
    t = re.sub(r"\bUSD\s*(\d[\d,]*(?:\.\d\d)?)", lambda m: money(m.group(1)), t)
    t = re.sub(r"/(hr|h|min|day|mo|yr)\b", lambda m: " per " + PER[m.group(1)], t)
    if domain == "money":
        t = re.sub(r"\b(\d[\d,]*\.\d\d)\s+(DR|CR)\b", lambda m: money(m.group(1)) + (" debit" if m.group(2) == "DR" else " credit"), t)
        t = re.sub(r"\bACH CR\b", "A C H credit", t)
        if re.search(r"balance|\bDR\b|\bCR\b|Statement", text):
            t = re.sub(r"(?<![\d.])(\d[\d,]*\.\d\d)(?![\d%]|\s*stars)", lambda m: money(m.group(1)), t)

    # percentages, scales, units
    t = re.sub(r"\+(\d+(?:\.\d+)?)\b", lambda m: "plus " + decimal(m.group(1)), t)
    t = re.sub(r"\s\+\s", " plus ", t)
    t = re.sub(r"(\d[\d,]*(?:\.\d+)?)\s*%", lambda m: decimal(m.group(1)) + " percent", t)
    t = re.sub(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)([kMBT])\b", lambda m: decimal(m.group(1)) + " " + SCALE[m.group(2)], t)

    t = re.sub(r"(\d+(?:\.\d+)?)\s?°\s?([NSEW])\b", lambda m: decimal(m.group(1)) + " degrees " + {"N": "north", "S": "south", "E": "east", "W": "west"}[m.group(2)], t)
    unit_re = "|".join(sorted(map(re.escape, UNITS), key=len, reverse=True))
    t = re.sub(r"(\d[\d,]*(?:\.\d+)?½?)\s?(" + unit_re + r")(?![\w°])", lambda m: m.group(1) + " " + UNITS[m.group(2)], t)
    t = re.sub(r"(\d)½", lambda m: m.group(1) + " and a half", t).replace("½", "one half")
    t = re.sub(r"\b(milligrams|grams|micrograms)/(?=\s*\d)", r"\1 and ", t)
    t = re.sub(r"(\d+)\s*×\s*(\d+) days", lambda m: m.group(1) + " for " + m.group(2) + " days", t)
    t = re.sub(r"×\s*(\d+) days", r"for \1 days", t)
    t = re.sub(r"(\d[\d,]*)\s*×\s*(\d[\d,]*)", r"\1 by \2", t)
    t = re.sub(r"(\d)\s*×\s*", r"\1 times ", t)
    t = t.replace("×", " times ")

    # dates and times
    def mdy(mo, d, y=None):
        out = MONTHS[mo - 1] + " " + ordinal(d)
        return out + (", " + year(y) if y else "")
    t = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b",
               lambda m: mdy(int(m.group(1)), int(m.group(2)), m.group(3)) if int(m.group(1)) <= 12
               else "the " + ordinal(int(m.group(1))) + " of " + MONTHS[int(m.group(2)) - 1] + ", " + year(m.group(3)), t)

    def short_date(m):
        a, b = int(m.group(1)), int(m.group(2))
        if a <= 12 < b <= 31:
            return mdy(a, b)
        if b <= 12 < a <= 31:
            return "the " + ordinal(a) + " of " + MONTHS[b - 1]
        return m.group(0)
    t = re.sub(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])", short_date, t)
    t = re.sub(r"\b(\d+)/(\d+)\s+(cup|cups|tsp|teaspoons|mile|miles|inch)", lambda m: fraction(int(m.group(1)), int(m.group(2))) + " " + m.group(3), t)
    mon_re = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?"
    t = re.sub(r"\b" + mon_re + r"\s+(\d{1,2})\b(?!:\d)", lambda m: MON[m.group(1).lower()] + " " + ordinal(int(m.group(2))), t)
    t = re.sub(r"\b(\d{1,2})\s+" + mon_re + r"\b", lambda m: "the " + ordinal(int(m.group(1))) + " of " + MON[m.group(2).lower()], t)
    t = re.sub(r"\b(Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)\b\.?(?=\s+(the|\w+ \w+ieth|\w+ \w+th|January|February|March|April|May|June|July|August|September|October|November|December|[A-Z][a-z]+ (first|second|third)))",
               lambda m: DAYS[m.group(1).lower()], t)
    t = re.sub(r"\b(\d{1,2}):(\d{2})\s*([ap]\.?m\.?|[AP]M)?(?![\d:])",
               lambda m: clock(m.group(1), m.group(2), m.group(3)), t)
    t = re.sub(r"\s@\s", " at ", t)

    # remaining numbers
    t = re.sub(r"\b(\d+(?:\.\d+){2,})\b", lambda m: " point ".join(words(p) for p in m.group(1).split(".")), t)  # versions
    def long_number(m):
        n = m.group(1)
        if re.fullmatch(r"[1-9]\d*00", n):
            return words(n)
        return digits(n) if len(n) <= 6 else grouped_digits(n)
    t = re.sub(r"(?<![\w.,])(\d{5,})(?!\d|[,.]\d)", long_number, t)
    t = re.sub(r"(?<![\w.,])0\d+\b(?![,.]\d)", lambda m: digits(m.group(0)), t)
    t = re.sub(r"(?<![\w.,])([1-9]\d\d\d)(?!\d|[,.]\d)", lambda m: year(m.group(1)) if int(m.group(1)) >= 1100 and int(m.group(1)) % 100 else words(m.group(1)), t)
    t = re.sub(r"(?<![\w])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?", lambda m: decimal(m.group(0)), t)
    t = re.sub(r"\b([A-Za-z]+)(\d+)\b", lambda m: (" ".join(m.group(1).upper()) if not re.search("[aeiouAEIOU]", m.group(1)) else m.group(1)) + " " + words(m.group(2)), t)  # bf16, int8

    # acronyms and casing
    def acronym(m):
        w = m.group(0)
        if w in SAY_AS_WORD:
            return SAY_AS_WORD[w]
        vowels = sum(c in "AEIOU" for c in w)
        if len(w) >= 5 and vowels / len(w) >= 0.3:
            return w.capitalize()
        return " ".join(w)
    t = re.sub(r"\b[A-Z]{2,}s?\b", lambda m: acronym(m) if not m.group(0).endswith("s") or m.group(0) in SAY_AS_WORD else " ".join(m.group(0)[:-1]) + "s", t)
    t = re.sub(r"\b(Flash|Human|Res|Text|Door)([A-Z][a-z]+)", r"\1 \2", t)
    t = re.sub(r"\b(Adam)W\b", r"\1 W", t)

    # punctuation tidy-up
    t = re.sub(r"\s*[\[\]{}]\s*", " ", t)
    t = re.sub(r"\(\s*", ", ", t)
    t = re.sub(r"\s*\)", ",", t)
    t = re.sub(r"(?<=\w)/(?=\w)", " slash ", t)
    t = re.sub(r"(?<=\s)[*~]|[*~](?=\s)", " ", t)
    t = re.sub(r"\s+=\s+", " equals ", t)
    t = re.sub(r"\s*<\s*", " less than ", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", t)
    t = re.sub(r",\.", ".", t)
    t = re.sub(r",(?=[^\s\d\"'])", ", ", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t


def fraction(a, b):
    names = {2: "half", 3: "third", 4: "quarter"}
    name = names.get(b, ordinal(b))
    return words(a) + " " + name + ("s" if a > 1 else "")
