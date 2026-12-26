"""Arithmetic for the Analyst, done by code because small models get it wrong."""

import csv
import re
from decimal import ROUND_HALF_UP, Decimal

NUMERIC = re.compile(r"[£$€]?-?\d+(?:,\d{3})*(?:\.\d+)?%?")
NUMBER = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?")
MAX_GROUPS = 8


def _value(cell):
    return Decimal(re.sub(r"[£$€,%]", "", cell))


def _show(number):
    text = "{:f}".format(number.quantize(Decimal("0.01"), ROUND_HALF_UP))
    return text.rstrip("0").rstrip(".")


def read_table(text):
    """Return ``(header, rows)`` if the text is a CSV or tab-separated table, or None."""
    lines = text.strip("\r\n").splitlines()  # a tab at the end is an empty cell
    try:
        table = [[cell.strip() for cell in row] for row in csv.reader(
            lines, delimiter="\t" if lines and "\t" in lines[0] else ",",
            skipinitialspace=True, strict=True) if row]
    except csv.Error:
        return None
    if (len(table) < 3 or len(table[0]) < 2 or len({len(row) for row in table}) != 1
            or any(map(NUMERIC.fullmatch, table[0]))):
        return None
    return table[0], table[1:]


def facts(text):
    """Return totals, averages and so on as lines of text. Empty if it isn't a table."""
    table = read_table(text)
    if table is None:
        return []
    header, rows = table
    columns = list(zip(*rows))
    numeric = [i for i, cells in enumerate(columns)
               if any(cells) and all(NUMERIC.fullmatch(c) for c in cells if c)]
    found = ["rows: {}".format(len(rows))]
    for i in numeric:
        values = [(_value(row[i]), row) for row in rows if row[i]]
        low, high = min(v for v, _ in values), max(v for v, _ in values)
        total = sum(v for v, _ in values)

        def where(wanted):
            return " and ".join(row[0] for v, row in values if v == wanted) if i else ""

        found.append("{}: total {}, average {}, lowest {}{}, highest {}{}".format(
            header[i], _show(total), _show(total / len(values)),
            _show(low), where(low) and " (" + where(low) + ")",
            _show(high), where(high) and " (" + where(high) + ")"))
    for g in range(len(header)):
        groups = list(dict.fromkeys(columns[g]))
        if g in numeric or not 1 < len(groups) <= MAX_GROUPS or len(groups) == len(rows):
            continue
        for i in numeric:
            totals = sorted(((sum((_value(r[i]) for r in rows if r[g] == name and r[i]),
                                  Decimal(0)), name) for name in groups), reverse=True)
            # Said outright, because a model given only the totals picked the wrong one.
            for word, wanted in (("highest", totals[0][0]), ("lowest", totals[-1][0])):
                found.append("{} with the {} total {}: {}".format(
                    header[g], word, header[i],
                    " and ".join(name for total, name in totals if total == wanted)))
            found.append("total {} by {}, highest first: {}".format(
                header[i], header[g],
                ", ".join("{} {}".format(name, _show(total)) for total, name in totals)))
    return found


def numbers(text):
    # Numbers that only label the items of a list are not claims.
    text = re.sub(r"(?m)^\s*\d+[.)]\s", "", text)
    return [Decimal(n.replace(",", "")) for n in NUMBER.findall(text)]


def unknown_numbers(answer, *sources):
    """Numbers in the answer that are in none of the sources, allowing for rounding."""
    known = {n for source in sources for n in numbers(source)}
    return sorted({"{:f}".format(n) for n in numbers(answer) if not any(
        k == n or k.quantize(Decimal(1).scaleb(n.as_tuple().exponent), ROUND_HALF_UP) == n
        for k in known)})
