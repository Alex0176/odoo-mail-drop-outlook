# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""View an HTML tree as the lines a reader sees, keeping the way back to the
tree so that single lines can be removed again."""
import re
import unicodedata

_BLOCKS = {
    "address", "article", "blockquote", "body", "caption", "center", "dd", "div",
    "dl", "dt", "fieldset", "figure", "footer", "h1", "h2", "h3", "h4", "h5",
    "h6", "header", "html", "li", "nav", "ol", "p", "pre", "section", "table",
    "tbody", "tfoot", "thead", "tr", "ul",
}
_VOID_KEEP = {"img", "hr", "br", "video", "audio", "iframe", "input"}


class Line:
    __slots__ = ("slots", "objects", "depth")

    def __init__(self):
        self.slots = []  # (element, "text" | "tail")
        self.objects = []  # br / hr / img elements belonging to the line
        self.depth = None

    @property
    def text(self):
        raw = "".join(getattr(el, attr) or "" for el, attr in self.slots)
        return " ".join(raw.replace("​", "").split())

    @property
    def images(self):
        return [el for el in self.objects if el.tag == "img"]


def prepare(root):
    """Turn new lines inside <pre> into <br> so they become lines."""
    for pre in root.iter("pre"):
        for el in [pre] + list(pre.iterdescendants()):
            for attr in ("text", "tail"):
                if el is pre and attr == "tail":
                    continue
                value = getattr(el, attr)
                if not value or "\n" not in value:
                    continue
                chunks = value.split("\n")
                setattr(el, attr, chunks[0])
                parent = el if attr == "text" else el.getparent()
                index = 0 if attr == "text" else parent.index(el) + 1
                for chunk in chunks[1:]:
                    br = parent.makeelement("br", {})
                    br.tail = chunk
                    parent.insert(index, br)
                    index += 1


def linearize(root):
    lines = []
    current = Line()

    def flush():
        nonlocal current
        if current.slots or current.objects:
            if current.depth is None:
                current.depth = 0
            lines.append(current)
        current = Line()

    def add_slot(el, attr, depth):
        value = getattr(el, attr)
        if not value or not value.strip():
            return
        if current.depth is None:
            current.depth = depth
        current.slots.append((el, attr))

    def add_object(el, depth):
        if current.depth is None:
            current.depth = depth
        current.objects.append(el)

    # iterative walk: deeply nested quote chains must not exhaust the stack
    stack = [(root, 0, False)]
    while stack:
        el, depth, closing = stack.pop()
        tag = el.tag if isinstance(el.tag, str) else None
        if closing:
            if tag in _BLOCKS:
                flush()
            if el is not root:
                add_slot(el, "tail", depth)
            continue
        stack.append((el, depth, True))
        if tag is None:  # comment
            continue
        inner = depth + 1 if tag == "blockquote" else depth
        if tag == "br":
            add_object(el, depth)
            flush()
        elif tag == "img":
            add_object(el, depth)
        elif tag == "hr":
            flush()
            add_object(el, depth)
        else:
            if tag in _BLOCKS:
                flush()
            add_slot(el, "text", inner)
            for child in reversed(el):
                stack.append((child, inner, False))
    flush()
    return lines


def remove_lines(root, lines):
    """Delete the content of ``lines`` and the elements emptied by it."""
    touched = []
    # first all text, then the elements: dropping an element moves its tail
    for line in lines:
        for el, attr in line.slots:
            setattr(el, attr, None)
            touched.append(el if attr == "text" else el.getparent())
    for line in lines:
        for el in line.objects:
            parent = el.getparent()
            if parent is not None:
                touched.append(parent)
                _drop(el)
    prune(root, touched)


def _drop(el):
    parent = el.getparent()
    if el.tail:
        previous = el.getprevious()
        if previous is not None:
            previous.tail = (previous.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)


def drop_element(root, el):
    parent = el.getparent()
    if parent is not None:
        _drop(el)
        prune(root, [parent])


def prune(root, touched):
    """Remove elements without visible content, bottom up from ``touched``."""
    for el in touched:
        while el is not None and el is not root:
            parent = el.getparent()
            if parent is None or (el.text and el.text.strip()):
                break
            if el.tag in _VOID_KEEP:
                break
            if any(
                child.tag != "br" or (child.tail and child.tail.strip())
                for child in el if isinstance(child.tag, str)
            ):
                break
            _drop(el)
            el = parent


# bounded repetitions: the input is untrusted
_NOISE = re.compile(
    r"\[cid:[^\]\n]{0,500}\]|<mailto:[^<>\n]{0,500}>|<https?://[^<>\n]{0,2000}>"
    r"|\[(?:mailto:|https?://)[^\[\]\n]{0,2000}\]",
    re.I,
)


def match_key(text):
    """Comparison form of a text: letters and digits only, case folded.

    White space, punctuation, quote markers and line wrapping differ between
    mail clients and after Odoo's HTML sanitiser, so they do not count.
    """
    text = unicodedata.normalize("NFKC", _NOISE.sub("", text)).casefold()
    return "".join(ch for ch in text if ch.isalnum())
