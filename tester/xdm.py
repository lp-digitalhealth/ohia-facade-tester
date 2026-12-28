"""360X packages (IHE XDM ZIP files) and their HL7 v2 messages: read them, give them another referral number, pack a letter.

A published package is never changed on disk. What is changed is a copy in memory, for one run.
"""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import re
import uuid
import zipfile
from dataclasses import dataclass

INDEX = "METADATA.XML"
SYSTEMS = {"2.16.840.1.113883.6.96": "http://snomed.info/sct", "2.16.840.1.113883.6.90": "http://hl7.org/fhir/sid/icd-10-cm",
           "2.16.840.1.113883.6.88": "http://www.nlm.nih.gov/research/umls/rxnorm"}       # how C-CDA and FHIR call them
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


def _new_ids(index: str, why: str) -> str:
    """New ids for the package, its files and the parts of its index, made from the old ones and `why`.

    IHE: an id stands for one content for ever. A package with other content must not have the ids of the published one.
    """
    for old in set(re.findall(r'\bid="urn:uuid:([^"]+)"', index)):
        index = index.replace(old, str(uuid.uuid5(uuid.NAMESPACE_OID, why + old)))
    return re.sub(r'value="2\.25\.(\d+)"', lambda m: f'value="2.25.{uuid.uuid5(uuid.NAMESPACE_OID, why + m[1]).int}"', index)


@dataclass
class Package:
    message: str                    # the HL7 v2 message
    documents: dict[str, bytes]     # name -> content, without the message
    recipient: str                  # for whom the index says it is
    referral: str                   # the referral number in the index
    patients: list[str]             # the numbers that the index gives for the patient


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
    named = re.findall(r'value="([^"]*)"[^>]*>\s*<(?:\w+:)?Name>\s*<(?:\w+:)?LocalizedString[^>]*value="XDS\w+\.patientId"', index)
    return Package(message, documents, _slot(index, "intendedRecipient"), _slot(index, REFERRAL_IDS), [html.unescape(n) for n in named])


def with_number(package: bytes, old: str, new: str) -> bytes:
    """The package with another referral number, and its index corrected to match. Nothing else changes.

    A letter (text or PDF) is the clinician's: it stays as it is, also where it names the number.
    """
    if len(old) != len(new):
        raise ValueError("a new referral number must be as long as the old one")
    files = files_of(package)
    at = _index_name(files)
    changed = {n: d if n.upper().endswith(".TXT") or n == at else d.replace(old.encode(), new.encode()) for n, d in files.items()}
    index = _new_ids(files[at].decode("utf-8").replace(old, new), new)
    for entry in _entries(index):
        index = index.replace(entry, _size_and_hash(entry, changed[at[:-len(INDEX)] + _slot(entry, "URI")]))
    changed[at] = index.encode("utf-8")
    return zip_of(changed)


def with_words(package: bytes, words: dict[str, str]) -> bytes:
    """The package with these words changed in its HL7 v2 message and in its index, which is corrected to match."""
    def change(text: str) -> str:
        for old, new in words.items():
            text = text.replace(old, new)
        return text
    files = {n: change(d.decode("utf-8")).encode("utf-8") if n.upper() == "INDEX.HTM" else d for n, d in files_of(package).items()}
    return with_message(zip_of(files), change, lambda index: _new_ids(change(index), json.dumps(words)))


def with_message(package: bytes, change, change_index=lambda index: index) -> bytes:
    """The package with `change` made to its HL7 v2 message, and the size and hash in its index corrected to match."""
    files = files_of(package)
    at = _index_name(files)
    index = change_index(files[at].decode("utf-8"))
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
        # Not a C-CDA any more: IHE's format code for "the MIME type says it all"
        changed = changed.replace("urn:hl7-org:sdwg:ccda-nonXMLBody:2.1", "urn:ihe:iti:xds:2017:mimeTypeSufficient")
        changed = changed.replace('value="C-CDA R2.1"', 'value="mimeType Sufficient"')
        index = index.replace(entry, changed)
        for other in files:
            if other.upper() == "INDEX.HTM":
                files[other] = files[other].replace(name.encode(), new.encode())
    files[at] = _new_ids(index, hashlib.sha256(message + letter).hexdigest()).encode("utf-8")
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

def plain(xml: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", xml))).strip()


def lines_of(document: bytes) -> list[str]:
    """What a person reads in a C-CDA: each item, paragraph and table row by itself, without the markup."""
    shown = " ".join(re.findall(r"<text\b[^>]*>.*?</text>", document.decode("utf-8"), re.S))
    return [plain(line) for line in re.findall(r"<(item|paragraph|tr)\b[^>]*>(.*?)</\1>", shown, re.S) for line in line[1:]]


def _coded(xml: str) -> set[tuple[str, str]]:
    """Each code with its system."""
    pairs = {(m[1], c[1]) for t in re.findall(r"<[^>]+>", xml) if (m := re.search(r'\bcodeSystem="([^"]*)"', t)) and (c := re.search(r'\bcode="([^"]*)"', t))}
    return {(SYSTEMS.get(system, f"urn:oid:{system}"), code) for system, code in pairs}


def items_of(document: bytes, title: str) -> dict[str, set[tuple[str, str]]]:
    """The items listed in the section with this title, in the clinician's words, and the codes that stand with each."""
    for section in re.findall(r"<section\b.*?</section>", document.decode("utf-8"), re.S):
        if f"<title>{title}</title>" not in section:
            continue
        shown = re.search(r"<text\b.*?</text>", section, re.S)
        found: dict[str, set[tuple[str, str]]] = {}
        for number, words in re.findall(r'<(?:item|paragraph) ID="([^"]*)"[^>]*>(.*?)</(?:item|paragraph)>', shown[0] if shown else "", re.S):
            # The code whose original text is this item; and the codes that translate it
            coded = [c for c in re.findall(r"<(value|code)\b([^>]*[^/])>((?:(?!</\1>).)*?)</\1>", section, re.S)
                     if f'<originalText><reference value="#{number}"/>' in c[2]]
            found[plain(words)] = _coded("".join(f"<{own}>{inside}" for _, own, inside in coded))
        return found
    return {}


def codes_in(document: bytes) -> set[tuple[str, str]]:
    """The code systems and codes in the entries of a C-CDA, without HL7's own and LOINC, which say what an entry is."""
    entries = " ".join(re.findall(r"<entry\b.*?</entry>", document.decode("utf-8"), re.S))
    return {(system, code) for system, code in _coded(entries) if not re.match(r"urn:oid:2\.16\.840\.1\.113883\.(5\.|6\.1$)", system)}


def patient_of(document: bytes) -> tuple[set[str], str, str]:
    """The patient that a C-CDA is about: numbers, name, date of birth."""
    who = re.search(r"<recordTarget\b.*?</recordTarget>", document.decode("utf-8"), re.S)
    text = who[0] if who else ""
    role = text.split("<providerOrganization")[0]
    name = re.search(r"<name\b.*?</name>", role, re.S)
    born = re.search(r'<birthTime\b[^>]*value="([^"]*)"', role)
    return set(re.findall(r'<id\b[^>]*extension="([^"]*)"', role)), plain(name[0]) if name else "", born[1] if born else ""


def letter_in(document: bytes) -> bytes | None:
    """The file that a C-CDA holds instead of sections, if it holds one."""
    found = re.search(rb"<nonXMLBody>\s*<text\b[^>]*>(.*?)</text>", document, re.S)
    return base64.b64decode(found[1]) if found else None
