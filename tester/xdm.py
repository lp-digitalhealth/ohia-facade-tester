"""360X packages (IHE XDM ZIP files) and their HL7 v2 messages: read them, give them another referral number, pack a letter.

A published package is never changed on disk. What is changed is a copy in memory, for one run.
"""

from __future__ import annotations

import base64
import hashlib
import html
import io
import re
import uuid
import zipfile
from dataclasses import dataclass

INDEX = "METADATA.XML"
REFERRAL_IDS = "urn:ihe:iti:xds:2013:referenceIdList"


class PackageError(Exception):
    """The package can not be read, or its index does not fit its files."""


def files_of(package: bytes) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(package)) as z:
            return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
    except (zipfile.BadZipFile, ValueError, OSError) as e:
        raise PackageError(f"it is not a ZIP file that can be read: {e}") from e


def zip_of(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def _index_name(files: dict[str, bytes]) -> str:
    names = [n for n in files if n.upper().endswith("/" + INDEX)]
    if len(names) != 1:
        raise PackageError(f"it has {len(names)} index files ({INDEX}), not one")
    return names[0]


def _entries(index: str) -> list[str]:
    return re.findall(r"<(?:\w+:)?ExtrinsicObject\b.*?</(?:\w+:)?ExtrinsicObject>", index, re.S)


def _slot(xml: str, name: str) -> str:
    found = re.search(rf'<(?:\w+:)?Slot name="{re.escape(name)}">.*?<(?:\w+:)?Value>(.*?)</', xml, re.S)
    return html.unescape(found[1]) if found else ""


def _size_and_hash(entry: str, data: bytes) -> str:
    for slot, value in (("size", str(len(data))), ("hash", hashlib.sha1(data).hexdigest())):
        entry, n = re.subn(rf'(<(?:\w+:)?Slot name="{slot}">.*?<(?:\w+:)?Value>)[^<]*', lambda m, v=value: m[1] + v, entry, count=1, flags=re.S)
        if n != 1:
            raise PackageError(f"its index gives no {slot} for a file")
    return entry


@dataclass
class Package:
    message: str                    # the HL7 v2 message
    documents: dict[str, bytes]     # name -> content, without the message
    recipient: str                  # for whom the index says it is
    referral: str                   # the referral number in the index


def read(package: bytes) -> Package:
    """Its content. The index must name each file, with the right size and hash."""
    files = files_of(package)
    at = _index_name(files)
    folder, index = at[:-len(INDEX)], files[at].decode("utf-8")
    message, documents = None, {}
    for entry in _entries(index):
        name = _slot(entry, "URI")
        data = files.get(folder + name)
        if data is None:
            raise PackageError(f"its index names {name}, which is not there")
        if _slot(entry, "size") != str(len(data)) or _slot(entry, "hash").lower() != hashlib.sha1(data).hexdigest():
            raise PackageError(f"the size or hash of {name} is not the one in its index")
        if data.startswith(b"MSH|"):
            message = data.decode("utf-8")
        else:
            documents[name] = data
    if message is None:
        raise PackageError("it holds no HL7 v2 message")
    return Package(message, documents, _slot(index, "intendedRecipient"), _slot(index, REFERRAL_IDS))


def with_number(package: bytes, old: str, new: str) -> bytes:
    """The package with another referral number, and its index corrected to match. Nothing else changes.

    A letter (text or PDF) is the clinician's: it stays as it is, also where it names the number.
    """
    if len(old) != len(new):
        raise ValueError("a new referral number must be as long as the old one")
    files = files_of(package)
    at = _index_name(files)
    changed = {n: d if n.upper().endswith(".TXT") or n == at else d.replace(old.encode(), new.encode()) for n, d in files.items()}
    index = files[at].decode("utf-8").replace(old, new)
    for entry in _entries(index):
        index = index.replace(entry, _size_and_hash(entry, changed[at[:-len(INDEX)] + _slot(entry, "URI")]))
    changed[at] = index.encode("utf-8")
    return zip_of(changed)


def with_message(package: bytes, change) -> bytes:
    """The package with `change` made to its HL7 v2 message, and its index corrected to match."""
    files = files_of(package)
    at = _index_name(files)
    index = files[at].decode("utf-8")
    for entry in _entries(index):
        name = at[:-len(INDEX)] + _slot(entry, "URI")
        if files[name].startswith(b"MSH|"):
            files[name] = change(files[name].decode("utf-8")).encode("utf-8")
            index = index.replace(entry, _size_and_hash(entry, files[name]))
    files[at] = index.encode("utf-8")
    return zip_of(files)


def with_letter(package: bytes, message: bytes, letter: bytes) -> bytes:
    """A package around an order and a plain letter, which are published without one.

    `package` holds the same order with a clinical document. The order and the letter take the places of its two files.
    """
    files = files_of(package)
    at = _index_name(files)
    folder, index = at[:-len(INDEX)], files[at].decode("utf-8")
    for entry in _entries(index):
        name = _slot(entry, "URI")
        if files[folder + name].startswith(b"MSH|"):
            files[folder + name] = message
            index = index.replace(entry, _size_and_hash(entry, message))
            continue
        new = name.rsplit(".", 1)[0] + ".TXT"
        del files[folder + name]
        files[folder + new] = letter
        changed = _size_and_hash(entry.replace(f">{name}<", f">{new}<"), letter)
        changed = re.sub(r'mimeType="[^"]*"', 'mimeType="text/plain"', changed, count=1)
        # Not a C-CDA any more: IHE's format code for "the MIME type says it all". And another document has another id.
        changed = changed.replace("urn:hl7-org:sdwg:ccda-nonXMLBody:2.1", "urn:ihe:iti:xds:2017:mimeTypeSufficient")
        changed = changed.replace('value="C-CDA R2.1"', 'value="mimeType Sufficient"')
        changed = re.sub(r'value="2\.25\.\d+"', f'value="2.25.{uuid.uuid5(uuid.NAMESPACE_OID, hashlib.sha256(letter).hexdigest()).int}"', changed, count=1)
        index = index.replace(entry, changed)
        for other in files:
            if other.upper() == "INDEX.HTM":
                files[other] = files[other].replace(name.encode(), new.encode())
    files[at] = index.encode("utf-8")
    return zip_of(files)


# ---- HL7 v2 --------------------------------------------------------------------------------------

def rows(message: str, segment: str) -> list[list[str]]:
    """The segments of this name; field n is at index n, as HL7 counts them."""
    found = [line.split("|") for line in re.split(r"[\r\n]+", message) if line.split("|")[0] == segment]
    return [[row[0], "|", *row[1:]] for row in found] if segment == "MSH" else found


def field(message: str, segment: str, number: int, part: int | None = None) -> str:
    """A field of the first segment of this name, or one component of it. Of a repeated field, the first."""
    found = rows(message, segment)
    value = found[0][number].split("~")[0] if found and len(found[0]) > number else ""
    if part is None:
        return value
    parts = value.split("^")
    return parts[part - 1] if len(parts) >= part else ""


# ---- clinical documents --------------------------------------------------------------------------

def text_of(document: bytes) -> str:
    """The words a person reads in a C-CDA, without the markup."""
    words = re.sub(r"<[^>]+>", " ", document.decode("utf-8"))
    return re.sub(r"\s+", " ", html.unescape(words))


def items_of(document: bytes, title: str) -> list[str]:
    """The items listed in the section with this title, in the clinician's words."""
    for section in re.findall(r"<section\b.*?</section>", document.decode("utf-8"), re.S):
        if f"<title>{title}</title>" in section:
            shown = re.search(r"<text\b.*?</text>", section, re.S)
            return [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", i))).strip()
                    for i in re.findall(r"<(?:item|paragraph)\b[^>]*>(.*?)</(?:item|paragraph)>", shown[0] if shown else "", re.S)]
    return []


def letter_in(document: bytes) -> bytes | None:
    """The file that a C-CDA holds instead of sections, if it holds one."""
    found = re.search(rb"<nonXMLBody>\s*<text\b[^>]*>(.*?)</text>", document, re.S)
    return base64.b64decode(found[1]) if found else None
