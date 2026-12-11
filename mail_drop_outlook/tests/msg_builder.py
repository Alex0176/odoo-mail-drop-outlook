# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Create Outlook ``.msg`` files for tests: compound file (MS-CFB, version 3)
with the storages and property streams of MS-OXMSG. All data is invented."""
import struct
from datetime import datetime

SECTOR, MINI, CUTOFF = 512, 64, 4096
END, FREE, FATSECT, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF


def write_cfb(tree):
    """``tree``: {name: bytes (stream) or dict (storage)}"""
    entries = [{"name": "Root Entry", "type": 5, "data": b"", "child": NOSTREAM,
                "left": NOSTREAM, "right": NOSTREAM}]

    def balanced(ids):
        if not ids:
            return NOSTREAM
        middle = len(ids) // 2
        entries[ids[middle]]["left"] = balanced(ids[:middle])
        entries[ids[middle]]["right"] = balanced(ids[middle + 1:])
        return ids[middle]

    def add(parent, children):
        ids = []
        for name in sorted(children, key=lambda n: (len(n), n.upper())):
            value = children[name]
            storage = isinstance(value, dict)
            ids.append(len(entries))
            entries.append({"name": name, "type": 1 if storage else 2,
                            "data": b"" if storage else value, "child": NOSTREAM,
                            "left": NOSTREAM, "right": NOSTREAM})
            if storage:
                add(ids[-1], value)
        entries[parent]["child"] = balanced(ids)

    add(0, tree)

    fat, sectors, minifat, ministream = [], [], [], bytearray()

    def chain(data):
        count = (len(data) + SECTOR - 1) // SECTOR
        if not count:
            return END
        start = len(sectors)
        for i in range(count):
            sectors.append(data[i * SECTOR:(i + 1) * SECTOR].ljust(SECTOR, b"\0"))
            fat.append(start + i + 1 if i + 1 < count else END)
        return start

    for entry in entries[1:]:
        data = entry["data"]
        entry["start"], entry["size"] = 0, len(data)
        if entry["type"] != 2:
            continue
        if len(data) >= CUTOFF:
            entry["start"] = chain(data)
        elif data:
            count = (len(data) + MINI - 1) // MINI
            start = len(minifat)
            minifat.extend([start + i + 1 for i in range(count - 1)] + [END])
            ministream += data.ljust(count * MINI, b"\0")
            entry["start"] = start
        else:
            entry["start"] = END
    entries[0]["start"] = chain(bytes(ministream))
    entries[0]["size"] = len(ministream)

    minifat_data = b"".join(struct.pack("<I", v) for v in minifat)
    minifat_data += b"\xff" * (-len(minifat_data) % SECTOR)
    minifat_start = chain(minifat_data)

    directory = bytearray()
    for entry in entries:
        name = entry["name"].encode("utf-16-le")
        directory += name.ljust(64, b"\0")
        directory += struct.pack("<HBB", len(name) + 2, entry["type"], 1)
        directory += struct.pack("<III", entry["left"], entry["right"], entry["child"])
        directory += b"\0" * (16 + 4 + 16)
        directory += struct.pack("<IQ", entry.get("start", 0), entry.get("size", 0))
    while len(directory) % SECTOR:
        directory += (b"\0" * 68 + struct.pack("<III", NOSTREAM, NOSTREAM, NOSTREAM)
                      + b"\0" * 48)
    dir_start = chain(bytes(directory))

    fat_sectors = 1
    while (len(sectors) + fat_sectors) > fat_sectors * 128:
        fat_sectors += 1
    assert fat_sectors <= 109, "test files only"
    fat_start = len(sectors)
    fat += [FATSECT] * fat_sectors
    fat += [FREE] * (fat_sectors * 128 - len(fat))
    sectors.extend(
        b"".join(struct.pack("<I", v) for v in fat[i * 128:(i + 1) * 128])
        for i in range(fat_sectors))

    difat = [fat_start + i for i in range(fat_sectors)]
    difat += [FREE] * (109 - len(difat))
    header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 16
    header += struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6
    header += struct.pack("<IIIIIIIII", 0, fat_sectors, dir_start, 0, CUTOFF,
                          minifat_start, len(minifat_data) // SECTOR, END, 0)
    header += b"".join(struct.pack("<I", v) for v in difat)
    return header + b"".join(sectors)


def _props(values, header_len):
    """``values``: {property id: str | bytes | int | bool | datetime}"""
    streams, fixed = {}, b""
    for prop, value in sorted(values.items()):
        if value is None:
            continue
        if isinstance(value, bool):
            ptype, raw = 0x000B, struct.pack("<Q", int(value))
        elif isinstance(value, int):
            ptype, raw = 0x0003, struct.pack("<Q", value)
        elif isinstance(value, datetime):
            ticks = int((value - datetime(1601, 1, 1)).total_seconds()) * 10_000_000
            ptype, raw = 0x0040, struct.pack("<Q", ticks)
        else:
            if isinstance(value, str):
                ptype, data, extra = 0x001F, value.encode("utf-16-le"), 2
            else:
                ptype, data, extra = 0x0102, value, 0
            streams["__substg1.0_%04X%04X" % (prop, ptype)] = data
            raw = struct.pack("<II", len(data) + extra, 0)
        fixed += struct.pack("<II", prop << 16 | ptype, 6) + raw
    streams["__properties_version1.0"] = b"\0" * header_len + fixed
    return streams


def attachment(name, data, mime=None, cid=None, hidden=False):
    return {"name": name, "data": data, "mime": mime, "cid": cid, "hidden": hidden}


def message_tree(subject="Test", sender=("Alice Example", "alice@example.com"),
                 to=(("Bob Example", "bob@example.org"),), cc=(), date=None,
                 message_id=None, body=None, html=None, rtf=None, headers=None,
                 attachments=(), sender_ex=False, extra=None, header_len=32):
    values = {
        0x001A: "IPM.Note", 0x0037: subject, 0x0C1A: sender[0],
        0x0C1E: "EX" if sender_ex else "SMTP",
        0x0C1F: "/O=EXAMPLE/CN=ALICE" if sender_ex else sender[1],
        0x5D01: sender[1], 0x0039: date or datetime(2026, 3, 2, 9, 15),
        0x1035: message_id, 0x1000: body, 0x1013: html, 0x1009: rtf,
        0x007D: headers, 0x3FDE: 65001,
    }
    values.update(extra or {})
    tree = _props(values, header_len)
    recipients = [(1, r) for r in to] + [(2, r) for r in cc]
    for index, (kind, (name, address)) in enumerate(recipients):
        tree["__recip_version1.0_#%08X" % index] = _props(
            {0x0C15: kind, 0x3001: name, 0x3002: "SMTP", 0x39FE: address}, 8)
    for index, att in enumerate(attachments):
        embedded = isinstance(att["data"], dict)
        storage = _props({
            0x3704: att["name"], 0x3707: att["name"], 0x370E: att["mime"],
            0x3712: att["cid"], 0x3705: 5 if embedded else 1,
            0x7FFE: att["hidden"] or None,
            0x3701: None if embedded else att["data"],
        }, 8)
        if embedded:
            storage["__substg1.0_3701000D"] = att["data"]
        tree["__attach_version1.0_#%08X" % index] = storage
    return tree


def build_msg(**kwargs):
    tree = message_tree(**kwargs)
    # named property mapping, present in every file Outlook writes
    tree["__nameid_version1.0"] = {
        "__substg1.0_%s0102" % tag: b"" for tag in ("0002", "0003", "0004")}
    return write_cfb(tree)


def embedded(name, **kwargs):
    """An Outlook item attached to a message."""
    return attachment(name, message_tree(header_len=24, **kwargs))


def mela_rtf(rtf):
    """"Compressed" RTF container with stored (uncompressed) content."""
    return struct.pack("<IIII", len(rtf) + 12, len(rtf), 0x414C454D, 0) + rtf


def html_rtf(html):
    """Encapsulate ``html`` the way Outlook does (MS-OXRTFEX)."""
    def esc(text):
        out = ""
        for ch in text:
            if ch in "\\{}":
                out += "\\" + ch
            elif ch == "\n":
                out += "\\par "
            elif ord(ch) > 127:
                try:
                    out += "\\'%02x" % ch.encode("cp1252")[0]
                except UnicodeEncodeError:
                    out += "\\u%d?" % ord(ch)
            else:
                out += ch
        return out

    parts = ["{\\rtf1\\ansi\\ansicpg1252\\fromhtml1 \\deff0{\\fonttbl{\\f0\\fswiss\\fcharset0 Arial;}}"
             "{\\colortbl;\\red0\\green0\\blue0;}"]
    for index, chunk in enumerate(html.replace(">", ">\0").replace("<", "\0<").split("\0")):
        if chunk.startswith("<"):
            parts.append("{\\*\\htmltag%d %s}" % (index, esc(chunk)))
            parts.append("\\htmlrtf {\\f0 \\htmlrtf0 \\htmlrtf }\\htmlrtf0 ")
        else:
            parts.append(esc(chunk))
    parts.append("}")
    return "".join(parts).encode("ascii")
