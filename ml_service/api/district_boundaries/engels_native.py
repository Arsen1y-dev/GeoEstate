"""Reproduce the official Engels settlement geometry in its native CRS only."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
import struct
import zlib

PUBLISHER = ('https://g-64.ru/docs/ministerstvo-stroitelstva-i-zhilishchno-kommunalnogo-khozyaystva-oblasti/'
             'prikaz-ministerstva-stroitelstva-i-zhilishchno-kommunalnogo-khozyaystva-saratovskoy-oblasti-ot-9-iyulya-2026-goda-421/')
ARCHIVE = 'https://g-64.ru/upload/iblock/fea/kktzbazf9u4wuc4gk5fpntb2xcrbevay.zip'
MEMBER_RANGE = (127448594, 137246511)
PDF_HASH = '806c4e3bb9752d7e76546cbcc86f216fb37b1e39f87981560be4b6c65fe475e9'
OFFICIAL_AREA = 81_920_874
POINT = re.compile(r'^\s*(\d+)\s+(?:-|\d+\.\d+)\s+(?:-|\d+\.\d+)\s+'
                   r'(\d+\.\d+)\s+(\d+\.\d+)\s+(?:Картометрический|Аналитический)\b')


def verify_pdf(data: bytes):
    if hashlib.sha256(data).hexdigest() != PDF_HASH:
        raise ValueError('the document is not the pinned official appendix 11')


def unpack_member(data: bytes):
    """Extract the single approved ZIP entry from a previously downloaded byte range."""
    if len(data) != MEMBER_RANGE[1] - MEMBER_RANGE[0] + 1:
        raise ValueError('not the complete approved ZIP entry range')
    flags, method = struct.unpack_from('<HH', data, 6)
    name_size, extra_size = struct.unpack_from('<HH', data, 26)
    name = data[30:30 + name_size].decode('utf-8' if flags & 0x800 else 'cp866')
    if data[:4] != b'PK\3\4' or name != 'Приложения/Приложение 11.pdf' or method != 8:
        raise ValueError('wrong official ZIP entry')
    first = 30 + name_size + extra_size
    pdf = zlib.decompressobj(-15).decompress(data[first:first + 9_797_792], 12_187_411)
    verify_pdf(pdf)
    return pdf


def signed_area(ring):
    east, north = ring[0][1:]
    return sum((x0-east)*(y1-north) - (y0-north)*(x1-east)
               for (_, x0, y0), (_, x1, y1) in zip(ring, ring[1:])) / 2


def contains(ring, x, y):
    inside = False
    for (_, a, b), (_, c, d) in zip(ring, ring[1:]):
        if (b > y) != (d > y) and x < a + (c-a)*(y-b)/(d-b):
            inside = not inside
    return inside


def artifact(text: str):
    """Use only the corrected columns for the city proper; never ingest the other six settlements."""
    if '---PAGE 3---' not in text or '---PAGE 479---' not in text:
        raise ValueError('page boundaries are missing')
    city = text.split('---PAGE 3---', 1)[1].split('---PAGE 479---', 1)[0]
    if ('Граница населенного пункта – город Энгельс' not in city
            or 'Система координат МСК-64, зона 2' not in city or f'{OFFICIAL_AREA} ± 31679' not in city):
        raise ValueError('wrong settlement, document revision or CRS')
    sections = defaultdict(list)
    part = None
    for line in city.splitlines():
        heading = re.fullmatch(r'Часть N (\d+)', line)
        if heading:
            part = int(heading[1])
            continue
        row = POINT.match(line) if part is not None else None
        if row:
            sections[part].append((int(row[1]), float(row[3]), float(row[2])))
    if tuple(sections) != tuple(range(1, 54)):
        raise ValueError('expected 53 distinct official parts')
    closed = []
    for part, vertices in sections.items():
        ring = []
        for point in vertices:
            ring.append(point)
            if len(ring) > 1 and ring[0] == point:
                if len(ring) < 4:
                    raise ValueError('degenerate official ring')
                closed.append((part, ring))
                ring = []
        if ring:
            raise ValueError(f'part {part} contains an unclosed ring')
    if len(closed) != 63 or sum(len(ring) for _, ring in closed) != 12_548:
        raise ValueError('missing or duplicated official vertices')
    closed.sort(key=lambda item: abs(signed_area(item[1])), reverse=True)
    records, area = [], 0.0
    for i, (part, ring) in enumerate(closed):
        parents = [j for j, (_, outer) in enumerate(closed[:i]) if contains(outer, *ring[0][1:])]
        depth = len(parents)
        area += abs(signed_area(ring)) * (-1 if depth % 2 else 1)
        records.append({'part': part, 'parent': parents[-1] if parents else None, 'depth': depth, 'vertices': ring})
    if abs(area - OFFICIAL_AREA) >= 1:
        raise ValueError('native ring area does not independently reproduce the official total')
    return {
        'status': 'exact_source_crs_not_wgs84', 'subject': 'Населённый пункт город Энгельс', 'city': 'engels',
        'source_url': PUBLISHER, 'source_date': '2026-07-09', 'source_order': '421', 'appendix': 11,
        'source_pages': [3, 478], 'source_sha256': PDF_HASH, 'crs': 'МСК-64 зона 2',
        'axis_order': ['source vertex id', 'easting Y (metres)', 'northing X (metres)'],
        'official_area_m2': OFFICIAL_AREA, 'verified_native_ring_area_m2': area, 'rings': records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='official single-entry ZIP byte range or appendix PDF')
    parser.add_argument('output', type=Path)
    parser.add_argument('--pdf-text', type=Path, help='PDFKit extraction with ---PAGE n--- markers')
    args = parser.parse_args()
    data = args.source.read_bytes()
    if args.pdf_text is None:
        args.output.write_bytes(unpack_member(data))
        return
    verify_pdf(data)
    result = artifact(args.pdf_text.read_text(encoding='utf-8'))
    args.output.write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
