"""Credential checks shared by notes, local recall and notebook snapshots."""
import re
from unicodedata import normalize


_SIGNATURE = re.compile(
    r"(?i)(?<![a-z0-9])sk-[\w-]+|bearer\s+\S+|-----BEGIN [\w ]*PRIVATE KEY|"
    r"(?:gh[pousr]_|github_pat_|xox[baprs]-|(?-i:AIza))[a-z0-9_-]{6,}|"
    r"(?-i:(?:AKIA|ASIA)[A-Z0-9]{16})|eyJ[a-z0-9_-]*\.[a-z0-9_-]+\.[a-z0-9_-]*"
)
_LABEL = r"(?:password|passwd|secret|api[ _-]?key|token|authorization|cookie|パスワード|認証情報|秘密鍵)"
_ASSIGNMENT = re.compile(r"(?i)(?:max[_-]tokens?|" + _LABEL + r""")['"\x60*]*\s*[:=]""")
_KEY = re.compile(_LABEL + r"\s*\Z", re.I)
_LIMIT = re.compile(r"max[_-]tokens?", re.I)

# A complete description may occur in a field, a Markdown cell, or the middle
# of an appended note. Never exempt its enclosing line, object or document.
_DESCRIPTION = re.compile(
    r"(?i)(?<![a-z0-9_.-])(?:"
    r"token *: *[0-9]{1,7}(?:以上|以下|未満)(?:の出力)?(?:で|は)(?:省略|切り捨て)(?:される|する)?|"
    r"パスワード *: *変更不要(?:の方針)?|"
    r"(?:cookie|認証情報|パスワード) *: *(?:保存対象外|保存しない|記録しない)(?:方針)?)"
    r"(?=[ \t]*(?:\Z|[\r\n。、,;|」』】)\]\x60]))"
)
# A numeric model limit ends at a token boundary. Continue scanning the
# surrounding prose, including assignments immediately following the number.
_NUMERIC_LIMIT = re.compile(
    r"(?i)(?<![a-z0-9_.-])max[_-]tokens? *[:=] *[0-9]{1,9}(?![a-z0-9_.+-])"
)


def contains_secret(text):
    """Scan one string. Preserve raw signatures as well as their NFKC forms."""
    folded = normalize("NFKC", text)
    if _SIGNATURE.search(folded) or (folded != text and _SIGNATURE.search(text)):
        return True
    for match in _ASSIGNMENT.finditer(folded):
        if not any(pattern.match(folded, match.start()) for pattern in (_DESCRIPTION, _NUMERIC_LIMIT)):
            return True
    return False


def record_contains_secret(value):
    """Check decoded JSON without confusing literal quotes and JSON delimiters."""
    if isinstance(value, dict):
        for key, child in value.items():
            label = normalize("NFKC", key).strip()
            if contains_secret(key) or record_contains_secret(child):
                return True
            if _LIMIT.fullmatch(label):
                if type(child) not in (str, int) or not re.fullmatch(r"[0-9]{1,9}", str(child)):
                    return True
            elif _KEY.search(label):
                return True
        return False
    if isinstance(value, list):
        return any(record_contains_secret(child) for child in value)
    return isinstance(value, str) and contains_secret(value)
