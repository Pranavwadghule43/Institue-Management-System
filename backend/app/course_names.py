"""Module 04: course names offered in the forms, name comparison and generated short codes."""
import re
import unicodedata
from difflib import SequenceMatcher

# Client change list, page 9. Suggestions for the forms only: nothing is created from this list.
COURSE_NAMES = ("MS-CIT", "Advance Excel", "Tally Prime with GST", "Advance Tally with GST", "Data Entry", "English Typing", "Marathi Typing",
                "MS-Office", "AutoCAD", "Graphics Design", "Photo Editing", "Corel Draw")


def name_key(name: str) -> str:
    """'MS-CIT' = 'ms cit' = 'MSCIT'; 'Advanced Excel' = 'Advance Excel'; 'Graphic Design' = 'Graphics Design'."""
    text = unicodedata.normalize("NFKC", name).casefold().replace("&", " and ")
    # Punctuation, symbols and spaces separate words. Marks stay: they are the vowels of Marathi names.
    words = "".join(" " if unicodedata.category(ch)[0] in "PSZC" else ch for ch in text).split()
    return "".join("advance" if w == "advanced" else w[:-1] if w.isascii() and len(w) > 3 and w.endswith("s") else w for w in words)


def looks_like(a: str, b: str) -> bool:
    """A likely typing mistake ('Marathi Tying'). Names that differ in a number ('Level 1', 'Level 2') are different."""
    a, b = name_key(a), name_key(b)
    return re.findall(r"\d+", a) == re.findall(r"\d+", b) and SequenceMatcher(None, a, b).ratio() >= 0.9


def base_code(name: str) -> str:
    """MS-CIT -> MSCIT, Tally Prime with GST -> TALLY-PG, a Marathi name -> COURSE."""
    words = [w for w in re.findall(r"[A-Z0-9]+", name.upper()) if w not in {"WITH", "AND", "OF", "IN", "THE", "FOR"}]
    joined = "".join(words)
    if len(joined) <= 10:
        return joined or "COURSE"
    return f"{words[0][:10]}-{''.join(w[0] for w in words[1:])[:6]}".rstrip("-")


def free_code(name: str, taken: set[str]) -> str:
    base = code = base_code(name)
    n = 1
    while code in taken:
        n += 1
        code = f"{base}-{n}"
    return code
