"""Does a text really say what the AI claims to quote from it?"""
import re

_SAME = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "\u00a0": " ",
                       "|": " ", "\u202f": " ", "\u2009": " "})


def plain(text: str) -> str:
    return " ".join(text.translate(_SAME).lower().split())


def inside(part: str, whole: str) -> bool:
    """`part` is in `whole` and does not begin or end in the middle of a word or a number: 5.2 is not in 15.2."""
    part = plain(part)
    if not part:
        return True
    before = r"(?<!\w)(?<!\d[.,])" if part[0].isalnum() else ""
    after = r"(?!\w)(?![.,]\d)" if part[-1].isalnum() else ""
    return re.search(before + re.escape(part) + after, whole) is not None


def said(text: str, whole: str) -> bool:
    """Every sentence of the text is in the passages (made `plain` before), word for word."""
    return inside(text, whole) or all(inside(s.rstrip(".;"), whole) for s in re.split(r"(?<=[.;!?])\s+|\n+", text.strip()))
