"""Build the private Engels exact-house index from reviewed local FNS files."""

import argparse
from collections import Counter, defaultdict
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from .registry import (GUID, MAX_BYTES, MAX_HOUSES, NUMBER, PUBLISHER, SHA256, SOURCES,
                       STREET, address_key, address_label, norm, private_output_parent)

SUBUNITS = {"мкр", "микрорайон", "кв-л", "квартал"}
ADDITIONS = {"корпус", "строение"}


def records(path, tag):
    with path.open("rb") as stream:
        iterator = iter(ET.iterparse(stream, events=("start", "end")))
        _, root = next(iterator)
        count = 0
        for event, elem in iterator:
            if event == "end" and elem.tag.rsplit("}", 1)[-1] == tag:
                count += 1
                yield elem.attrib
                root.clear()
        if not count:
            raise ValueError(f"missing expected {tag} records")


def interval(row):
    return date.fromisoformat(row["STARTDATE"]), date.fromisoformat(row["ENDDATE"])


def active(row, day, *, actual=True):
    if row.get("ISACTIVE") not in {"1", "true"} or actual and row.get("ISACTUAL") != "1":
        return False
    start, end = interval(row)
    return start <= day < end


def type_names(path, day):
    types = defaultdict(list)
    for row in records(path, "HOUSETYPE"):
        if active(row, day, actual=False):
            types[row["ID"]].append(norm(row["NAME"]))
    return {key: values[0] for key, values in types.items() if len(values) == 1}


def exact_houses(files, snapshot):
    addresses = defaultdict(list)
    for row in records(files["addr_obj.xml"], "OBJECT"):
        if active(row, snapshot):
            addresses[row["OBJECTID"]].append((norm(row["TYPENAME"]).rstrip("."), norm(row["NAME"]), interval(row)))
    cities = {oid for oid, versions in addresses.items() for kind, name, _ in versions
              if kind in {"г", "город"} and name == "энгельс"}
    if len(cities) != 1 or len(addresses[next(iter(cities))]) != 1:
        raise ValueError("ambiguous_engels_city")
    city = cities.pop()
    links, link_counts = {}, Counter()
    for row in records(files["adm_hierarchy.xml"], "ITEM"):
        if row.get("REGIONCODE") != "64" or not active(row, snapshot, actual=False):
            continue
        oid, parent = row["OBJECTID"], row.get("PARENTOBJID")
        link_counts[oid] += 1
        path = tuple(row.get("PATH", "").split("."))
        if len(path) >= 2 and path[-2:] == (parent, oid) and city in path:
            links[oid] = (parent, path, interval(row))
    if city not in links or link_counts[city] != 1:
        raise ValueError("ambiguous_engels_administrative_link")
    streets = {}
    for street in addresses.keys() & links.keys():
        if len(addresses[street]) != 1:
            continue
        kind, name, _ = addresses[street][0]
        if kind not in STREET or not name:
            continue
        oid, bounds = street, []
        for depth in range(12):
            if len(addresses.get(oid, ())) != 1 or link_counts[oid] != 1 or oid not in links:
                break
            typ, _, addr_bounds = addresses[oid][0]
            parent, path, link_bounds = links[oid]
            bounds += (addr_bounds, link_bounds)
            if oid == city:
                streets[street] = (STREET[kind], name, tuple(bounds), links[street][1])
                break
            if (depth and typ not in SUBUNITS) or parent not in links or links[parent][1] != path[:-1]:
                break  # Other settlements and inconsistent hierarchy are not inherited.
            oid = parent

    house_types = {k for k, v in type_names(files["house_types.xml"], snapshot).items() if v == "дом"}
    add_types = {k: v for k, v in type_names(files["addhouse_types.xml"], snapshot).items() if v in ADDITIONS}
    if not house_types or set(add_types.values()) != ADDITIONS or not streets:
        raise ValueError("bad_types_or_empty_street_index")
    houses, versions, guids = defaultdict(list), Counter(), Counter()
    for row in records(files["houses.xml"], "HOUSE"):
        oid = row.get("OBJECTID")
        if oid not in links or not active(row, snapshot):
            continue
        versions[oid] += 1
        guid = (row.get("OBJECTGUID") or "").lower()
        guids[guid] += 1
        if row.get("HOUSETYPE") not in house_types or not GUID.fullmatch(guid) or link_counts[oid] != 1:
            continue
        parent, path, link_bounds = links[oid]
        if parent not in streets:
            continue
        kind, name, street_bounds, street_path = streets[parent]
        main = norm(row.get("HOUSENUM", ""))
        additional = norm(row.get("ADDNUM1", ""))
        extension = add_types.get(row.get("ADDTYPE1"))
        if (path[:-1] != street_path or not re.fullmatch(NUMBER, main)
                or row.get("ADDTYPE2") not in (None, "", "0") or row.get("ADDNUM2")
                or bool(additional) != bool(extension)
                or additional and not re.fullmatch(NUMBER, additional)
                or not additional and row.get("ADDTYPE1") not in (None, "", "0")):
            continue
        key = (kind, name, main, extension, additional or None)
        if address_key(address_label(key), "Энгельс") != key:
            continue
        bounds = [link_bounds, interval(row), *street_bounds]
        begin, end = max(a for a, _ in bounds), min(b for _, b in bounds)
        houses[(kind, name, main, extension or "", additional)].append((oid, guid, begin, end))
    result = []
    for (kind, name, main, extension, additional), choices in sorted(houses.items()):
        if len(choices) != 1:
            continue
        oid, guid, start, end = choices[0]
        if versions[oid] == 1 and guids[guid] == 1 and start <= snapshot < end:
            result.append([kind, name, main, extension or None, additional or None,
                           guid, start.isoformat(), end.isoformat()])
    if not 1 <= len(result) <= MAX_HOUSES:
        raise ValueError("implausible_house_count")
    return result


def checksum(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing_regular_registry_file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprints(files):
    return {key: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            for key, path in files.items() if (s := path.stat())}


def build(source_root: Path, proof_path: Path, output: Path):
    private_output_parent(output)
    proof = json.loads(proof_path.read_text(encoding="utf-8"))
    snapshot = date.fromisoformat(proof["snapshot"])
    if proof.get("publisher") != PUBLISHER or proof.get("region") != "64":
        raise ValueError("wrong_registry_region_or_publisher")
    source_hashes = proof["source_sha256"]
    if set(source_hashes) != SOURCES or not all(SHA256.fullmatch(v) for v in source_hashes.values()):
        raise ValueError("wrong_registry_input_set")
    files = {f: source_root / f for f in SOURCES}
    before = fingerprints(files)
    if {f: checksum(path) for f, path in files.items()} != source_hashes:
        raise ValueError("xml_differs_from_reviewed_source")
    rows = exact_houses(files, snapshot)
    if fingerprints(files) != before:
        raise ValueError("xml_changed_during_index_build")
    doc = {**{k: proof[k] for k in ("snapshot", "publisher", "region", "source_sha256")},
           "city": "engels", "schema": 1, "houses": rows}
    raw = (json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("index_too_large")
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return {"city": "engels", "snapshot": snapshot.isoformat(), "houses": len(rows),
            "sha256": hashlib.sha256(raw).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--proof", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.source_root, args.proof, args.out), ensure_ascii=False))


if __name__ == "__main__":
    main()
