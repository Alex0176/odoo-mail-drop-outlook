# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Find quoted correspondence in a mail and decide what is already known.

A mail is cut into *segments*: its new text and one segment per quoted older
message (header lines + text). A quoted segment is removed only if its whole
text is found, contiguously, in one message already logged on the record.
Everything else stays.
"""
import re
from dataclasses import dataclass, field

from .lines import match_key

_FROM = r"(?:von|from|de|da|van|od|från|fra)"
_DATE = r"(?:gesendet|sent|datum|date|envoyé|enviado(?: el)?|inviato|verzonden|skickat|sendt|fecha|data)"
_OTHER = r"(?:an|to|à|a|para|aan|till|til|cc|bcc|kopie|betreff|subject|objet|asunto|oggetto|onderwerp|ämne|emne|wichtigkeit|importance|priorität|priority|anlagen|attachments)"
_SUBJECT = r"(?:betreff|subject|objet|asunto|oggetto|onderwerp|ämne|emne)"
_TO = r"(?:an|to|à|a|para|aan|till|til)"

_FROM_RE = re.compile(r"^[*> ]*%s\s*\*?\s*:" % _FROM, re.I)
_KEY_RE = re.compile(r"^[*> ]*(%s|%s)\s*\*?\s*:" % (_DATE, _OTHER), re.I)
_DATE_RE = re.compile(r"^[*> ]*%s\s*\*?\s*:" % _DATE, re.I)
_SUBJECT_RE = re.compile(r"^[*> ]*%s\s*\*?\s*:" % _SUBJECT, re.I)
_TOSUB_RE = re.compile(r"^[*> ]*(?:%s|%s)\s*\*?\s*:" % (_SUBJECT, _TO), re.I)
_ONE_LINE_RE = re.compile(r"^[*> ]*%s\s*:.+\b%s\s*:.+\b%s\s*:" % (_FROM, _DATE, _OTHER), re.I)
_SEPARATOR_RE = re.compile(
    r"^(?:-{2,}\s*(?:original(?:[- ]?(?:message|nachricht|appointment))?|ursprüngliche (?:nachricht|e-?mail)|"
    r"forwarded message|weitergeleitete (?:nachricht|e-?mail)|message d'origine|mensaje original|"
    r"messaggio originale|oorspronkelijk bericht)\s*-{2,}"
    r"|begin forwarded message\s*:|anfang der weitergeleiteten (?:nachricht|e-?mail)\s*:)$",
    re.I,
)
_RULE_RE = re.compile(r"^_{10,}$")
_WROTE_RE = re.compile(
    r"^(?:(?:am|on|le|el|il|op|den)\b.{3,250}\b(?:schrieb|wrote|a écrit|escribió|ha scritto|schreef|skrev)\b.{0,150}"
    r"|.{3,150}<[^<>@\s]+@[^<>\s]+>\s+(?:schrieb|wrote)\b.{0,100})\s*:$",
    re.I,
)


@dataclass
class Segment:
    quoted: bool
    depth: int
    header: list = field(default_factory=list)  # line indices
    body: list = field(default_factory=list)


def _next_texts(texts, start, count):
    """(index, text) of the next ``count`` non empty lines from ``start``."""
    found = []
    for index in range(start, len(texts)):
        if texts[index]:
            found.append((index, texts[index]))
            if len(found) == count:
                break
    return found


def header_runs(lines):
    """Return ``{first line index: last line index}`` of quote headers."""
    # header lines are short; the cap keeps the regular expressions cheap
    texts = [line.text[:1000] for line in lines]
    runs = {}
    index = 0
    total = len(texts)
    while index < total:
        text = texts[index]
        end = None
        if not text:
            index += 1
            continue
        if _SEPARATOR_RE.match(text) or _RULE_RE.match(text):
            following = _next_texts(texts, index + 1, 1)
            block = _outlook_block(texts, following[0][0]) if following else None
            if block is not None:
                end = block
            elif not _RULE_RE.match(text):
                end = index
        elif _ONE_LINE_RE.match(text):
            end = index
        elif _FROM_RE.match(text):
            end = _outlook_block(texts, index)
        elif _WROTE_RE.match(text):
            end = index
        elif text.endswith((",", ">", "<")) or re.match(r"^(?:am|on|le)\b", text, re.I):
            # "On ... <x@y>\nwrote:" wrapped by the sending client
            following = _next_texts(texts, index + 1, 1)
            if following and following[0][0] == index + 1 and _WROTE_RE.match(text + " " + following[0][1]):
                end = following[0][0]
        if end is None:
            index += 1
        else:
            runs[index] = end
            index = end + 1
    return runs


def _outlook_block(texts, start):
    """Last line of a ``From: / Sent: / To: / Subject:`` block at ``start``."""
    if not _FROM_RE.match(texts[start]):
        return None
    last = start
    seen_date = seen_other = False
    misses = 0
    for index, text in _next_texts(texts, start + 1, 14):
        if _KEY_RE.match(text):
            seen_date = seen_date or bool(_DATE_RE.match(text))
            seen_other = seen_other or bool(_TOSUB_RE.match(text))
            last = index
            misses = 0
            if _SUBJECT_RE.match(text):
                break
        else:
            misses += 1  # wrapped recipient lists, values in the next line
            if misses > 3:
                break
    if seen_date and seen_other:
        return last
    return None


def segments(lines):
    runs = header_runs(lines)
    result = [Segment(False, 0)]
    flat_depth = None  # quote depth from which on everything is quoted
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        if index in runs:
            end = runs[index]
            current = Segment(True, line.depth, header=list(range(index, end + 1)))
            result.append(current)
            flat_depth = line.depth if flat_depth is None else min(flat_depth, line.depth)
            index = end + 1
            continue
        current = result[-1]
        if line.text and line.depth != current.depth:
            if current.body and any(lines[i].text for i in current.body):
                quoted = line.depth > 0 or (flat_depth is not None and line.depth >= flat_depth)
                current = Segment(quoted, line.depth)
                result.append(current)
            else:
                current.depth = line.depth
                current.quoted = current.quoted or line.depth > 0
        current.body.append(index)
        index += 1
    return result


def known_segments(lines, history, min_chars):
    """Quoted segments of ``lines`` that are already in ``history``.

    :param history: comparison keys (see ``match_key``), one per message
    """
    known = []
    for segment in segments(lines):
        if not segment.quoted:
            continue
        key = match_key("\n".join(lines[i].text for i in segment.body))
        if len(key) >= min_chars and any(key in doc for doc in history):
            known.append(segment)
    return known
