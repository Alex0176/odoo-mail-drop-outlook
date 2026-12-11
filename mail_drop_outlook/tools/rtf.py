# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Compressed RTF (MS-OXRTFCP) and HTML de-encapsulation (MS-OXRTFEX).

Outlook often stores the HTML body of a message only as RTF which wraps the
original HTML. Independent implementation from the Microsoft Open
Specifications.
"""
import codecs
import re
import struct

_PREBUF = (
    b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman "
    b"\\fswiss \\fmodern \\fscript \\fdecor MS Sans SerifSymbolArialTimes New "
    b"RomanCourier{\\colortbl\\red0\\green0\\blue0\r\n\\par \\pard\\plain\\f0"
    b"\\fs20\\b\\i\\u\\tab\\tx"
)


def decompress(data, max_size=16 * 1024 * 1024):
    if len(data) < 16:
        raise ValueError("RTF header too short")
    comp_size, raw_size, comp_type = struct.unpack_from("<III", data, 0)
    if raw_size > max_size:
        raise ValueError("RTF body too large")
    payload = data[16:comp_size + 4]
    if comp_type == 0x414C454D:  # "MELA": stored uncompressed
        return payload[:raw_size]
    if comp_type != 0x75465A4C:  # "LZFu"
        raise ValueError("unknown RTF compression")
    window = bytearray(4096)
    window[: len(_PREBUF)] = _PREBUF
    write = len(_PREBUF)
    out = bytearray()
    pos, end = 0, len(payload)
    while pos < end and len(out) <= max_size:
        control = payload[pos]
        pos += 1
        for bit in range(8):
            if pos >= end:
                break
            if control & (1 << bit):
                if pos + 1 >= end:
                    return bytes(out)
                ref = (payload[pos] << 8) | payload[pos + 1]
                pos += 2
                offset, length = ref >> 4, (ref & 0xF) + 2
                if offset == write:
                    return bytes(out)
                for i in range(length):
                    byte = window[(offset + i) % 4096]
                    out.append(byte)
                    window[write] = byte
                    write = (write + 1) % 4096
            else:
                byte = payload[pos]
                pos += 1
                out.append(byte)
                window[write] = byte
                write = (write + 1) % 4096
    return bytes(out)


_TOKEN = re.compile(
    rb"\\'([0-9a-fA-F]{2})"            # 1 hex byte
    rb"|\\([a-zA-Z]+)(-?\d+)? ?"       # 2 word, 3 argument
    rb"|\\([^a-zA-Z'])"                # 4 control symbol
    rb"|([{}])"                        # 5 group
    rb"|([\r\n]+)"                     # 6 ignored line breaks
    rb"|([^\\{}\r\n]+)",               # 7 literal text
    re.S,
)

_SKIP_DESTINATIONS = {
    b"fonttbl", b"colortbl", b"stylesheet", b"info", b"pict", b"object",
    b"header", b"footer", b"listtable", b"listoverridetable",
}

_SYMBOL_WORDS = {
    b"par": "\r\n", b"line": "\r\n", b"tab": "\t",
    b"lquote": "‘", b"rquote": "’", b"ldblquote": "“",
    b"rdblquote": "”", b"bullet": "•", b"endash": "–",
    b"emdash": "—", b"emspace": " ", b"enspace": " ",
}


def _codec(codepage):
    for name in ("cp%d" % codepage, "utf-8" if codepage == 65001 else "cp1252"):
        try:
            return codecs.lookup(name).name
        except LookupError:
            continue
    return "cp1252"


# \fcharsetN of the font table -> code page
_CHARSETS = {128: "cp932", 129: "cp949", 134: "gb18030", 136: "cp950", 161: "cp1253",
             162: "cp1254", 163: "cp1258", 177: "cp1255", 178: "cp1256", 186: "cp1257",
             204: "cp1251", 222: "cp874", 238: "cp1250"}
_FONT = re.compile(rb"\\f(\d+)(?:\\f[a-z]+)*\\fcharset(\d+)")


def deencapsulate(rtf):
    """Return ``("html"|"text", str)`` or ``(None, "")`` if the RTF does not
    encapsulate an HTML or plain text body."""
    head = rtf[:2048]
    if b"\\fromhtml" in head:
        kind = "html"
    elif b"\\fromtext" in head:
        kind = "text"
    else:
        return None, ""
    fonts = {int(f): _CHARSETS.get(int(c)) for f, c in _FONT.findall(rtf)}
    codec = "cp1252"
    pending_codec = codec
    out = []
    pending = bytearray()  # code page bytes waiting to be decoded together
    # group state: (skip, in_htmltag, suppressed by \htmlrtf, \ucN, font codec)
    state = (False, False, False, 1, None)
    stack = []
    star = False
    skip_chars = 0

    def flush():
        if pending:
            out.append(pending.decode(pending_codec, "replace"))
            pending.clear()

    def emit_bytes(raw):
        nonlocal pending_codec
        skip, htmltag, suppressed, _uc, font = state
        if not skip and (htmltag or not suppressed):
            # markup is in the document code page, text in that of its font
            wanted = codec if htmltag or not font else font
            if wanted != pending_codec:
                flush()
                pending_codec = wanted
            pending.extend(raw)

    def emit_text(text):
        skip, htmltag, suppressed = state[:3]
        if not skip and (htmltag or not suppressed):
            flush()
            out.append(text)

    for match in _TOKEN.finditer(rtf):
        hexbyte, word, arg, symbol, brace, _eol, literal = match.groups()
        if brace == b"{":
            stack.append(state)
            star = False
            skip_chars = 0
            continue
        if brace == b"}":
            if stack:
                state = stack.pop()
            star = False
            skip_chars = 0
            continue
        skip, htmltag, suppressed, uc, font = state
        if symbol is not None:
            if symbol == b"*":
                star = True
            elif symbol in (b"{", b"}", b"\\"):
                emit_bytes(symbol)
            elif symbol == b"~":
                emit_text("\xa0")
            elif symbol == b"_":
                emit_text("-")
            continue
        if word is not None:
            if star:
                star = False
                if word == b"htmltag":
                    state = (skip, True, suppressed, uc, font)
                else:
                    state = (True, htmltag, suppressed, uc, font)
                continue
            number = int(arg) if arg is not None else None
            if word == b"ansicpg" and number:
                codec = _codec(number)
            elif word in _SKIP_DESTINATIONS:
                state = (True, htmltag, suppressed, uc, font)
            elif word == b"htmlrtf":
                state = (skip, htmltag, number != 0, uc, font)
            elif word == b"uc" and number is not None:
                state = (skip, htmltag, suppressed, number, font)
            elif word == b"f" and number is not None:
                state = (skip, htmltag, suppressed, uc, fonts.get(number))
            elif word == b"u" and number is not None:
                emit_text(chr(number % 0x10000))
                skip_chars = uc
            elif word in _SYMBOL_WORDS:
                emit_text(_SYMBOL_WORDS[word])
            continue
        if hexbyte is not None:
            if skip_chars:
                skip_chars -= 1
            else:
                emit_bytes(bytes([int(hexbyte, 16)]))
            continue
        if literal is not None:
            if skip_chars:
                dropped = min(skip_chars, len(literal))
                literal = literal[dropped:]
                skip_chars -= dropped
            emit_bytes(literal)
    flush()
    text = "".join(out)
    # \uN delivers UTF-16 code units; join surrogate pairs
    text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return kind, text
