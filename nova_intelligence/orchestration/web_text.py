"""Turns a web page into plain text. Nothing in the page is run or fetched.

NOVA runs this file as a process of its own (see web.py), because a hostile page of only
60,000 bytes can keep Python's parser busy for hours, and a process can be ended.

Text the page marks as hidden is left out, because people don't see it and it is a
common place for instructions aimed at a model. A page can hide text in other ways,
such as a style sheet or tiny letters, which this can't notice.
"""

import codecs
import re
import sys
from html.parser import HTMLParser

SKIPPED = frozenset("script style noscript template svg math iframe object canvas audio video "
                    "select button nav".split())
# These never have an end, so nothing can be inside them.
SINGLE = frozenset("area base br col embed hr img input link meta source track wbr".split())
BLOCKS = frozenset("address article aside blockquote body br caption dd div dl dt fieldset "
                   "figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main ol p pre "
                   "section table title tr ul".split())
HIDDEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
INVISIBLE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069"
                       "\ufeff\U000e0000-\U000e007f]")


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found = []
        self._inside = None  # the kind of tag being left out, and how deep in it
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        if self._inside:
            self._depth += tag == self._inside
            return
        given = dict(attrs)
        if tag not in SINGLE and (tag in SKIPPED or "hidden" in given
                                  or HIDDEN.search(given.get("style") or "")):
            self._inside, self._depth = tag, 1
        elif tag in BLOCKS:
            self.found.append("\n")
        elif tag in ("td", "th"):
            self.found.append(" | ")

    def handle_startendtag(self, tag, attrs):
        # Browsers ignore the slash in <div/>, except inside drawings.
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self._inside:
            self._depth -= tag == self._inside
            if not self._depth:
                self._inside = None
        elif tag in BLOCKS:
            self.found.append("\n")

    def handle_data(self, data):
        if not self._inside:
            self.found.append(data)


def decode(data, named=None):
    """Decode a page as its header, its own first lines or, failing both, UTF-8 says."""
    if data.startswith(codecs.BOM_UTF8):
        named = "utf-8"
    if not named:
        found = re.search(rb"<meta[^>]{0,200}?charset\s*=\s*[\"']?([\w-]{1,40})", data[:2048], re.I)
        named = found[1].decode("ascii", "replace") if found else "utf-8"
    try:
        return data.decode(named, "replace")
    except (LookupError, ValueError):
        return data.decode("utf-8", "replace")


def page_text(html):
    page = _Page()
    page.feed(html)
    page.close()
    text = INVISIBLE.sub("", "".join(page.found).replace("\r", "\n"))
    lines = (" ".join(line.split()).strip("| ") for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


if __name__ == "__main__":  # web_text.py KIND CHARSET MOST, with the page as input
    _text = decode(sys.stdin.buffer.read(), sys.argv[2])
    _text = page_text(_text) if sys.argv[1] == "html" else INVISIBLE.sub("", _text)
    sys.stdout.buffer.write(_text[:int(sys.argv[3])].encode("utf-8", "replace"))
