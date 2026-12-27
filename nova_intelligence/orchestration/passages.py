"""Picks the parts of a long document that fit the model and suit the question.

Plain word matching: a part scores more for sharing rarer words with the
question. It can miss an answer that uses different words, so callers must say
when the model saw only part of a document.
"""

import math
import re

PART_BYTES = 500


def _words(text):
    """Words of three letters or more, without a plural s."""
    return {w[:-1] if w.endswith("s") and len(w) > 3 else w
            for w in re.findall(r"\w{3,}", text.lower())}


def _size(text):
    return len(text.encode("utf-8"))


def _parts(text):
    """Split into ``(first line, last line, text)``, each about PART_BYTES or less."""
    parts, start, held = [], 1, []
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        if held and _size("\n".join(held + [line])) > PART_BYTES:
            parts.append((start, number - 1, "\n".join(held)))
            start, held = number, []
        # A character takes at most 4 bytes, so each piece of a long line fits.
        while _size(line) > PART_BYTES:
            parts.append((number, number, line[:PART_BYTES // 4]))
            line = line[PART_BYTES // 4:]
        held.append(line)
    parts.append((start, len(lines), "\n".join(held)))
    return [p for p in parts if p[2].strip()]


def select(text, question, budget):
    """Return ``(material, complete)``. The material is at most ``budget`` bytes."""
    if _size(text) <= budget:
        return text, True
    parts = _parts(text)
    words = [_words(p[2]) for p in parts]
    wanted = _words(question)
    worth = {w: math.log(len(parts) / n) for w in wanted
             for n in [sum(w in found for found in words)] if n}
    # Best score first, and the earlier part if two are equal.
    order = sorted(range(len(parts)),
                   key=lambda i: (-sum(worth.get(w, 0) for w in words[i]), i))
    chosen, left = [], budget
    for i in order:
        shown = "[lines {}-{}]\n{}\n".format(*parts[i])
        if _size(shown) <= left:
            chosen.append((i, shown))
            left -= _size(shown)
    return "".join(shown for _i, shown in sorted(chosen)), False
