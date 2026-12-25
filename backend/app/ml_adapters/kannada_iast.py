"""
Canonical Kannada & Halegannada to IAST / ISO-15919 Romanization Engine.
Handles independent vowels, consonants with inherent 'a' tracking, vowel matras,
virama (halant) suppression, anusvara (ṁ), visarga (ḥ), archaic Sakata Repha (ಱ -> ṟ),
archaic Dravidian Kula (ೞ -> ḻ), Kannada numerals, and epigraphical punctuation.
"""

from typing import Dict

# Independent vowels (ಸ್ವರಗಳು)
VOWELS: Dict[str, str] = {
    "ಅ": "a",
    "ಆ": "ā",
    "ಇ": "i",
    "ಈ": "ī",
    "ಉ": "u",
    "ಊ": "ū",
    "ಋ": "r̥",
    "ೠ": "r̥̄",
    "ಌ": "l̥",
    "ೡ": "l̥̄",
    "ಎ": "e",
    "ಏ": "ē",
    "ಐ": "ai",
    "ಒ": "o",
    "ಓ": "ō",
    "ಔ": "au",
}

# Dependent vowel signs / matras (ಗುಣಿತಾಕ್ಷರ ಚಿಹ್ನೆಗಳು)
MATRAS: Dict[str, str] = {
    "\u0CBE": "ā",   # ಾ
    "\u0CBF": "i",   # ಿ
    "\u0CC0": "ī",   # ೀ
    "\u0CC1": "u",   # ು
    "\u0CC2": "ū",   # ೂ
    "\u0CC3": "r̥",   # ೃ
    "\u0CC4": "r̥̄",  # ೄ
    "\u0CC6": "e",   # ೆ
    "\u0CC7": "ē",   # ೇ
    "\u0CC8": "ai",  # ೈ
    "\u0CCA": "o",   # ೊ
    "\u0CCB": "ō",   # ೋ
    "\u0CCC": "au",  # ೌ
    "\u0CE2": "l̥",   # ೢ
    "\u0CE3": "l̥̄",  # ೣ
}

# Consonants (ವ್ಯಂಜನಗಳು) including archaic Halegannada ಱ and ೞ
CONSONANTS: Dict[str, str] = {
    "ಕ": "k", "ಖ": "kh", "ಗ": "g", "ಘ": "gh", "ಙ": "ṅ",
    "ಚ": "c", "ಛ": "ch", "ಜ": "j", "ಝ": "jh", "ಞ": "ñ",
    "ಟ": "ṭ", "ಠ": "ṭh", "ಡ": "ḍ", "ಢ": "ḍh", "ಣ": "ṇ",
    "ತ": "t", "ಥ": "th", "ದ": "d", "ಧ": "dh", "ನ": "n",
    "ಪ": "p", "ಫ": "ph", "ಬ": "b", "ಭ": "bh", "ಮ": "m",
    "ಯ": "y", "ರ": "r", "ಱ": "ṟ", "ಲ": "l", "ವ": "v",
    "ಶ": "ś", "ಷ": "ṣ", "ಸ": "s", "ಹ": "h", "ಳ": "ḷ",
    "ೞ": "ḻ",
}

# Yogavahas & modifiers
MODIFIERS: Dict[str, str] = {
    "\u0C81": "m̐",   # candrabindu
    "\u0C82": "ṁ",   # anusvara (ಂ)
    "\u0C83": "ḥ",   # visarga (ಃ)
}

# Kannada numerals -> Arabic numerals
DIGITS: Dict[str, str] = {
    "೦": "0", "೧": "1", "೨": "2", "೩": "3", "೪": "4",
    "೫": "5", "೬": "6", "೭": "7", "೮": "8", "೯": "9",
}

VIRAMA = "\u0CCD"  # ್
ZW_CHARS = {"\u200c", "\u200d"}  # ZWNJ / ZWJ


def kannada_to_iast(text: str, word_final_schwa_drop: bool = False) -> str:
    """
    Converts Kannada / Halegannada Unicode text into scholarly IAST / ISO-15919 Romanization.
    Preserves Latin characters, spaces, Leiden brackets, and punctuation unchanged.
    By default preserves inherent 'a' (Dravidian/Halegannada epigraphic convention).
    """
    if not text:
        return ""

    out = []
    n = len(text)
    i = 0

    while i < n:
        ch = text[i]

        if ch in ZW_CHARS:
            i += 1
            continue

        if ch in CONSONANTS:
            base = CONSONANTS[ch]
            next_ch = text[i + 1] if (i + 1) < n else ""

            if next_ch == VIRAMA:
                out.append(base)
                i += 2
                continue
            elif next_ch in MATRAS:
                out.append(base + MATRAS[next_ch])
                i += 2
                continue
            else:
                # Inherent 'a' vowel (optionally dropped only at word-end in modern forms)
                is_word_end = (i + 1 == n) or text[i + 1].isspace() or text[i + 1] in ".,;:!?।॥)]}"
                if word_final_schwa_drop and is_word_end:
                    out.append(base)
                else:
                    out.append(base + "a")
                i += 1
                continue

        if ch in VOWELS:
            out.append(VOWELS[ch])
        elif ch in MATRAS:
            out.append(MATRAS[ch])
        elif ch in MODIFIERS:
            out.append(MODIFIERS[ch])
        elif ch in DIGITS:
            out.append(DIGITS[ch])
        elif ch == VIRAMA:
            # Stray virama; ignore
            pass
        elif ch == "।":
            out.append("|")
        elif ch == "॥":
            out.append("||")
        else:
            out.append(ch)
        i += 1

    return "".join(out)


def iast_transliterate(
    text: str,
    strip_leiden: bool = True,
    word_final_schwa_drop: bool = False,
) -> str:
    """
    High-level convenience wrapper around kannada_to_iast().
    Optionally strips Leiden epigraphical markup ([ ], ( ), < >, { }, combining underdot U+0323)
    and normalizes redundant whitespace before returning clean ISO-15919 / IAST text.
    """
    import re
    if not text:
        return ""

    prepared = text
    if strip_leiden:
        prepared = re.sub(r"[\[\]\(\)\<\>\{\}†\u0323]", "", prepared)
    prepared = re.sub(r"\s+", " ", prepared).strip()
    return kannada_to_iast(prepared, word_final_schwa_drop=word_final_schwa_drop)

