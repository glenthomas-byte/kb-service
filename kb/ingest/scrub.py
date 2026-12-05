"""Secrets are never stored (D-058): code (no AI) removes keys and passwords from a message before it is saved.

Each secret found becomes a marker, `[secret removed: <kind>]`; the rest of the message is kept so its meaning
survives. The original is never written anywhere (message, search index, history, backups), on purpose: no undo.

- **Always removed** (a recognisable shape): API keys and tokens of known services, private key blocks, sign-in
  tokens (JWTs), passwords inside web addresses, card numbers that pass the card-number checksum.
- **Removed only when labelled:** a value after "password:", "pwd =", "passcode", "api key:", "secret:", "token:"…
  The looser labels (secret, token) need a value that looks like one, so "secret: Santa" stays.
- **Left alone:** phone numbers, email addresses, home addresses, dates of birth — the memory needs them.

`clean(text)` returns the cleaned text and the kinds removed, in order.
"""
import re

MARK = "[secret removed: {}]"

API_KEY, PRIVATE_KEY, SIGN_IN, PASSWORD, CARD, SECRET = (
    "API key", "private key", "sign-in token", "password", "card number", "secret")

_B = r"(?<![A-Za-z0-9_\-])"                 # not glued to the end of a longer word
_E = r"(?![A-Za-z0-9_\-])"

# Known services' keys and tokens: their shape is distinctive enough to remove wherever they appear.
_SERVICE = [
    r"sk-ant-[A-Za-z0-9_\-]{20,}",                              # Anthropic
    r"sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}",        # OpenAI
    r"xox[abposr]-[A-Za-z0-9\-]{10,}",                          # Slack tokens
    r"xapp-[A-Za-z0-9\-]{10,}",                                 # Slack app tokens
    r"https://hooks\.slack\.com/(?:services|workflows)/[A-Za-z0-9/_\-]{20,}",   # Slack webhooks
    r"gh[pousr]_[A-Za-z0-9]{30,}", r"github_pat_[A-Za-z0-9_]{22,}",             # GitHub
    r"glpat-[A-Za-z0-9_\-]{20,}",                               # GitLab
    r"(?:AKIA|ASIA)[0-9A-Z]{16}",                               # AWS access key ids
    r"AIza[0-9A-Za-z_\-]{35}", r"GOCSPX-[A-Za-z0-9_\-]{20,}", r"ya29\.[0-9A-Za-z_\-]{20,}",   # Google
    r"(?:sk|rk|pk)_(?:live|test)_[0-9A-Za-z]{16,}", r"whsec_[0-9A-Za-z]{20,}",                # Stripe
    r"SG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}",            # SendGrid
    r"hf_[A-Za-z0-9]{30,}",                                     # Hugging Face
    r"npm_[A-Za-z0-9]{36}",                                     # npm
    r"ATATT[A-Za-z0-9_\-=]{30,}",                               # Atlassian
    r"dapi[0-9a-f]{32}",                                        # Databricks
    r"shp(?:at|ss|ca|pa)_[0-9a-fA-F]{32}",                      # Shopify
    r"kb(?:a|r|o|cs)?_[A-Za-z0-9_\-]{30,}",                     # this memory's own keys
]
_SERVICE_RE = re.compile(_B + "(?:" + "|".join(_SERVICE) + ")" + _E)

_PRIVATE_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
    r"(?:.*?-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|[A-Za-z0-9+/=\s:\-,]*)", re.S)

_JWT_RE = re.compile(_B + r"eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}" + _E)

# scheme://user:password@host — the user and host stay, the password goes.
_URL_PW_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^\s:/@]+:)([^\s@/]+)(@)")

# Card numbers: 13–19 digits, optionally grouped by single spaces or dashes, with a card issuer's first digits.
_CARD_RE = re.compile(r"(?<![\d.,\-/])(?:\d[ \-]?){12,18}\d(?![\d.,\-/]|[ \-]\d)")
_ISSUER = re.compile(r"^(?:4|5[1-5]|2[2-7]|3[47]|6(?:011|5|4[4-9]))")

# Labels. Strong labels take any value; loose ones need a value that looks like a secret.
_STRONG = (r"passwords?|passwd|pwd|pass ?codes?|pin(?: ?code)?|api[ _\-]?keys?|client[ _\-]?secrets?|"
           r"secret[ _\-]?(?:access[ _\-]?)?keys?|access[ _\-]?keys?|private[ _\-]?keys?|aws_secret_access_key")
_LOOSE = r"secrets?|tokens?|access[ _\-]?tokens?|auth[ _\-]?tokens?|refresh[ _\-]?tokens?|bearer[ _\-]?tokens?"
_LABEL_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?P<label>" + _STRONG + "|" + _LOOSE + r")(?![A-Za-z0-9])"
    r"(?P<sep>\s*[:=]\s*|\s+is\s+|\s+(?=\S*\d))"            # "password: x", "pwd = x", "password is x", "passcode 1234"
    r"(?P<q>[`'\"]?)(?P<value>[^\s`'\"]+?)(?P=q)(?=[\s,;.)\]]*(?:\s|$))")
_BEARER_RE = re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9_\-.~+/]{16,}=*)")
_PLACEHOLDER = {"none", "null", "n/a", "na", "nil", "empty", "unset", "redacted", "hidden", "changeme?", "tbd",
                "required", "optional", "string", "your", "here", "below", "above", "same"}
_STRONG_RE = re.compile(r"(?i)^(?:" + _STRONG + r")$")


def _luhn(digits: str) -> bool:
    total, odd = 0, True
    for ch in reversed(digits):
        d = int(ch)
        if not odd:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        odd = not odd
    return total % 10 == 0


def _looks_secret(v: str) -> bool:
    """A value after a loose label (secret, token): long and mixed, not a plain word."""
    return (len(v) >= 8 and bool(re.search(r"\d", v)) and bool(re.search(r"[A-Za-z]", v))) or len(v) >= 20


def _plain_value(v: str) -> bool:
    """Not a secret whatever the label: already a marker, a placeholder, masked dots or stars, a reference."""
    low = v.lower().strip(".,;:")
    return (low in _PLACEHOLDER or v.startswith(("[secret", "<", "{", "$", "%")) or set(v) <= set("*•x.-_#")
            or low.startswith(("http://", "https://")))


def clean(text: str) -> tuple[str, list[str]]:
    """The text with every secret replaced by a marker, and the kinds removed (in the order found)."""
    if not text:
        return text, []
    def sub(rx, s, fn=None, kind=""):
        return rx.sub(fn or (lambda m: MARK.format(kind)), s)

    s = sub(_PRIVATE_RE, text, kind=PRIVATE_KEY)
    s = sub(_SERVICE_RE, s, kind=API_KEY)
    s = sub(_JWT_RE, s, kind=SIGN_IN)
    s = sub(_URL_PW_RE, s, lambda m: m.group(1) + MARK.format(PASSWORD) + m.group(3))

    def card(m):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _ISSUER.match(digits) and _luhn(digits):
            return MARK.format(CARD)
        return m.group(0)
    s = sub(_CARD_RE, s, card)

    def label(m):
        v, lab, sep = m.group("value"), m.group("label"), m.group("sep")
        strong = bool(_STRONG_RE.match(lab))
        if _plain_value(v):
            return m.group(0)
        if not sep.strip() and not re.match(r"(?i)pass ?code|pin", lab):   # no ":" — only "passcode 1234"
            return m.group(0)
        if sep.strip().lower() == "is" or not sep.strip():   # "password is x", "passcode 1234": must look made up
            ok = len(v) >= 4 and bool(re.search(r"[\d\W_]", v)) if strong else _looks_secret(v)
        else:
            ok = len(v) >= 3 if strong else _looks_secret(v)
        if not ok:
            return m.group(0)
        kind = PASSWORD if re.match(r"(?i)pass|pwd|pin", lab) else SECRET
        return m.group(0)[:m.start("q") - m.start(0)] + MARK.format(kind)
    for k in range(3):                                          # "user: x password: y token: z" on one line
        before = s
        s = sub(_LABEL_RE, s, label)
        if s == before:
            break
    s = sub(_BEARER_RE, s, lambda m: m.group(1) + MARK.format(SIGN_IN))
    return s, _kinds(text, s)


def _kinds(before: str, after: str) -> list[str]:
    """The kinds removed: every marker in the result that was not already in the original text."""
    old = re.findall(r"\[secret removed: ([^\]]+)\]", before)
    out = re.findall(r"\[secret removed: ([^\]]+)\]", after)
    for k in old:
        if k in out:
            out.remove(k)
    return out


def text(s: str | None) -> str | None:
    """Just the cleaned text (for fields saved beside the message: a calendar title, a contact's note)."""
    return clean(s)[0] if s else s


def summary(kinds: list[str]) -> str:
    """'2 secrets removed before saving (API key, password)'."""
    n = len(kinds)
    return f"{n} secret{'s' if n != 1 else ''} removed before saving ({', '.join(dict.fromkeys(kinds))})"
