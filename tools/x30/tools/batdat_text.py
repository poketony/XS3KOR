"""Validated batdat text rebuilds with an optional bounded section relayout."""

import json
import struct


ENCODING = 'euc_jis_2004'
# Header index, existing editor label, record size, name-pointer field offset, has description.
PROFILES = (
    (0, '\ud30c\ud2f0\uc6d0 \uc774\ub984', 56, 22, False),
    (1, '\uc5d0\ub108\ubbf8 \uc774\ub984', 56, 22, False),
    (4, '\uc5d0\ud14c\ub974 1', 32, 0, False),
    (5, '\uc5d0\ud14c\ub974 2', 32, 0, False),
    (6, '\uc5d0\ud14c\ub974 3', 32, 0, True),
    (7, '\uacf5\uaca9\uae30 1', 40, 0, True),
    (8, '\uacf5\uaca9\uae30 2', 40, 0, True),
    (9, '\ub3c4\uad6c', 40, 0, True),
    (10, '\ucf64\ubcf4', 8, 0, True),
    (11, '\uc124\uba85 1', 8, 0, True),
    (12, '\uc124\uba85 2', 20, 0, True),
    (13, 'TEC 1', 20, 0, True),
    (14, 'TEC 2', 28, 0, True),
    (15, 'KAP', 24, 0, True),
    (16, 'AF', 20, 0, True),
    (17, 'G', 20, 0, True),
    (18, '\uc2ac\ub86f 1', 20, 0, True),
    (19, '\uc2ac\ub86f 2', 24, 0, True),
    (23, '\uc804\ud22c \uba54\ub274', 4, 0, True),
    (27, '\uc138\uadf8\uba3c\ud2b8', 8, 0, True),
)


class PoolOverflow(ValueError):
    """The encoded document is valid but cannot fit the original sections."""


def parse_json(content):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate JSON key: {key}')
            result[key] = value
        return result
    return json.loads(content.removeprefix('\ufeff'), object_pairs_hook=unique_object)


def read_sections(data):
    """Read canonical originals. Repacked/deduplicated outputs are not new originals."""
    data = bytes(data)
    if len(data) < 120 or struct.unpack_from('<2I', data) != (28, len(data)):
        raise ValueError('Invalid batdat section count or file size')
    bases = struct.unpack_from('<28I', data, 8)
    if (bases[0] != 120 or list(bases) != sorted(set(bases)) or
            bases[-1] >= len(data) or any(base % 4 for base in bases)):
        raise ValueError('Invalid batdat section boundaries')
    sections = []
    for index, label, stride, pointer_offset, has_desc in PROFILES:
        base = bases[index]
        end = bases[index + 1] if index + 1 < len(bases) else len(data)
        if base + pointer_offset + 2 > end:
            raise ValueError(f'{label}: truncated record table')
        first = struct.unpack_from('<h', data, base + pointer_offset)[0]
        if first <= 0 or first % stride or first >= end - base:
            raise ValueError(f'{label}: invalid record table length')
        # The pointer offset is inside each record, not a header preceding the table.
        count = first // stride
        fields = ('name', 'desc') if has_desc else ('name',)
        cursor, records = base + first, []
        for entry_index in range(count):
            record = []
            for field_index, field in enumerate(fields):
                ptr_pos = base + entry_index * stride + pointer_offset + field_index * 2
                relative = struct.unpack_from('<h', data, ptr_pos)[0]
                address = base + relative
                if address != cursor or not base + first <= address < end:
                    raise ValueError(f'{label} [{entry_index}] {field}: invalid original string pointer')
                stop = data.find(b'\0', address, end)
                if stop < 0:
                    raise ValueError(f'{label} [{entry_index}] {field}: unterminated string')
                raw = data[address:stop]
                record.append({'field': field, 'ptr_pos': ptr_pos, 'relative': relative,
                               'raw': raw, 'text': raw.decode(ENCODING)})
                cursor = stop + 1
            records.append(record)
        if end - cursor > 3 or any(data[cursor:end]):
            raise ValueError(f'{label}: unaccounted data in the original string pool')
        sections.append({'label': label, 'base': base, 'end': end, 'pool_start': base + first,
                         'stride': stride, 'hdr_off': pointer_offset, 'records': records,
                         'sec_type': 'name_desc_pair' if index == 23 else ('name_desc' if has_desc else 'name_only')})
    return sections


def section_document(data, section):
    entries = []
    for index, fields in enumerate(section['records']):
        entry = {'idx': index, 'ptr_pos': fields[0]['ptr_pos'], 'name_ptr': fields[0]['relative']}
        if len(fields) == 1:
            # Legacy metadata name only: this word is a scalar, not an end pointer.
            entry['end_ptr'] = struct.unpack_from('<H', data, fields[0]['ptr_pos'] + 2)[0]
            entry.update({'jp': fields[0]['text'], 'ko': fields[0]['text']})
        else:
            entry['desc_ptr'] = fields[1]['relative']
            for field in fields:
                entry['jp_' + field['field']] = field['text']
                entry['ko_' + field['field']] = field['text']
        entries.append(entry)
    return {'base': section['base'], 'end_sec': section['end'] - 1,
            'stride': section['stride'], 'hdr_off': section['hdr_off'],
            'sec_type': section['sec_type'], 'entries': entries}


def extract_document(data):
    return {section['label']: section_document(data, section) for section in read_sections(data)}


def validate_document(data, sections, document):
    if not isinstance(document, dict) or set(document) != {section['label'] for section in sections}:
        raise ValueError('batdat JSON must contain every expected section, with no unknown sections')
    values = {}
    for section in sections:
        label = section['label']
        expected = section_document(data, section)
        actual = document[label]
        if not isinstance(actual, dict) or set(actual) != set(expected):
            raise ValueError(f'{label}: invalid section keys')
        for key in expected.keys() - {'entries'}:
            if type(actual[key]) is not type(expected[key]) or actual[key] != expected[key]:
                raise ValueError(f'{label}: read-only metadata mismatch: {key}')
        if not isinstance(actual['entries'], list):
            raise ValueError(f'{label}: entries must be a list')
        by_id = {}
        for entry in actual['entries']:
            if not isinstance(entry, dict) or type(entry.get('idx')) is not int:
                raise ValueError(f'{label}: entry idx must be an integer')
            index = entry['idx']
            if index in by_id:
                raise ValueError(f'{label}: duplicate entry idx {index}')
            by_id[index] = entry
        if set(by_id) != set(range(len(expected['entries']))):
            raise ValueError(f'{label}: missing or unknown entry idx')
        for original in expected['entries']:
            index = original['idx']
            actual_entry = by_id[index]
            if set(actual_entry) != set(original):
                raise ValueError(f'{label} [{index}]: missing or unknown field')
            for key, value in original.items():
                if key == 'ko' or key.startswith('ko_'):
                    if not isinstance(actual_entry[key], str):
                        raise ValueError(f'{label} [{index}] {key}: text must be a string')
                    values[(label, index, key)] = actual_entry[key]
                elif type(actual_entry[key]) is not type(value) or actual_entry[key] != value:
                    raise ValueError(f'{label} [{index}]: read-only source field mismatch: {key}')
    return values


def encode_text(text, charmap):
    text = ''.join(charmap.get(char, char) for char in text)
    tag = '[menu_sita]'
    if text.endswith(tag):
        text = text[:-len(tag)].replace(' ', '\u3001').replace('@', ' ')
    raw = text.encode(ENCODING)
    if b'\0' in raw:
        raise ValueError('Embedded NUL is not allowed')
    return raw


def pack_pool(records, first_relative, share_pairs):
    pool, pointers, known = bytearray(), [], {}
    shared = 0
    for record in records:
        key = tuple(record)
        if share_pairs and key in known:
            pointers.append(known[key])
            shared += 1
            continue
        offsets = []
        for raw in record:
            relative = first_relative + len(pool)
            if not 0 <= relative <= 0x7fff:
                raise ValueError('batdat string pointer exceeds signed 16-bit range')
            offsets.append(relative)
            pool.extend(raw + b'\0')
        pointers.append(offsets)
        known[key] = offsets
    return bytes(pool), pointers, shared


def _borrow_ether_pool(bases, pools):
    donor, first, stop = 5, 6, 10
    receivers = [pools[bases[i]] for i in range(first, stop)]
    capacities = [section['end'] - section['pool_start'] for section, *_ in receivers]
    unshared_sizes = [size for _, _, _, size, _ in receivers]
    minimum_sizes = [size for _, _, _, _, size in receivers]
    if all(size <= cap for size, cap in zip(minimum_sizes, capacities)):
        return bases
    source, _, _, unshared, _ = pools[bases[donor]]
    available = source['end'] - source['pool_start'] - unshared

    # Prefer separate records. Move by multiples of 16 to retain each base's alignment.
    for sizes in (unshared_sizes, minimum_sizes):
        growth = [max(0, (size - cap + 15) & ~15) for size, cap in zip(sizes, capacities)]
        spare = available - sum(growth)
        if spare < 0:
            continue
        growing = sum(extra > 0 for extra in growth)
        reserve = min(64, (spare // (growing + 1)) & ~15)
        planned = list(bases)
        for i in range(stop - 1, first - 1, -1):
            extra = growth[i - first]
            planned[i] = planned[i + 1] - (bases[i + 1] - bases[i]) - extra - (reserve if extra else 0)
        return tuple(planned)
    return bases


def rebuild(data, document, charmap, *, relayout=False):
    data = bytes(data)
    sections = read_sections(data)
    values = validate_document(data, sections, document)
    original_bases = struct.unpack_from('<28I', data, 8) + (len(data),)
    pools = {}
    for section in sections:
        label, encoded, changed = section['label'], [], 0
        for index, fields in enumerate(section['records']):
            record = []
            for field in fields:
                key = 'ko' if len(fields) == 1 else 'ko_' + field['field']
                text = values[(label, index, key)]
                try:
                    raw = field['raw'] if text == field['text'] else encode_text(text, charmap)
                except (ValueError, UnicodeError) as exc:
                    raise ValueError(f'{label} [{index}] {key}: {exc}') from exc
                changed += raw != field['raw']
                record.append(raw)
            encoded.append(record)
        unshared_size = sum(len(raw) + 1 for record in encoded for raw in record)
        minimum_size = sum(len(raw) + 1 for record in set(map(tuple, encoded)) for raw in record)
        pools[section['base']] = (section, encoded, changed, unshared_size, minimum_size)

    bases = _borrow_ether_pool(original_bases, pools) if relayout else original_bases
    if any(start % 4 or start >= end for start, end in zip(bases, bases[1:])):
        raise ValueError('Invalid rebuilt section boundaries')

    prepared, details, overflows = [], [], []
    for i, original_base in enumerate(original_bases[:-1]):
        if original_base not in pools:
            continue
        section, encoded, changed, unshared_size, minimum_size = pools[original_base]
        label = section['label']
        base, end = bases[i:i + 2]
        first_relative = section['pool_start'] - original_base
        capacity = end - base - first_relative
        # Keep name/description adjacency; share only complete, byte-identical records.
        share_pairs = unshared_size > capacity
        if share_pairs:
            required = minimum_size
            if required > capacity:
                # Measure first so oversized input cannot fail with a generic pointer error.
                growth = []
                for index, (fields, record) in enumerate(zip(section['records'], encoded)):
                    for field, raw in zip(fields, record):
                        delta = len(raw) - len(field['raw'])
                        if delta > 0:
                            key = 'ko' if len(fields) == 1 else 'ko_' + field['field']
                            growth.append((delta, index, key))
                largest = ', '.join(f'[{i}] {key} +{delta}B' for delta, i, key in
                                    sorted(growth, key=lambda item: (-item[0], item[1], item[2]))[:5])
                overflows.append(f'{label}: pool overflow by {required - capacity} bytes '
                                 f'({required} > {capacity}; {unshared_size - required}B saved by sharing)'
                                 f'; largest increases vs original: {largest}')
                continue
        pool, pointers, shared = pack_pool(encoded, first_relative, share_pairs)
        prepared.append((section, base, end, encoded, changed, pool, pointers))
        details.append({'section': label, 'entries': len(encoded), 'fields': sum(map(len, encoded)),
                        'base': base, 'original_base': original_base,
                        'original_pool_capacity': section['end'] - section['pool_start'],
                        'changed_fields': changed, 'pool_capacity': capacity, 'pool_bytes': len(pool),
                        'free_bytes': capacity - len(pool), 'shared_records': shared,
                        'sharing_saved_bytes': unshared_size - len(pool)})
    if overflows:
        raise PoolOverflow('\n'.join(overflows))
    result = bytearray(data)
    struct.pack_into('<28I', result, 8, *bases[:-1])
    for section, base, end, _, changed, pool, pointers in prepared:
        old_base, old_pool = section['base'], section['pool_start']
        if not changed and (base, end) == (old_base, section['end']):
            continue
        delta = base - old_base
        pool_start = old_pool + delta
        result[base:pool_start] = data[old_base:old_pool]
        result[pool_start:end] = pool.ljust(end - pool_start, b'\0')
        for fields, offsets in zip(section['records'], pointers):
            for field, relative in zip(fields, offsets):
                struct.pack_into('<h', result, field['ptr_pos'] + delta, relative)
    if len(result) != len(data) or result[:8] != data[:8] or struct.unpack_from('<28I', result, 8) != bases[:-1]:
        raise ValueError('Unexpected batdat size or header')
    for i, start in enumerate(original_bases[:-1]):
        if start not in pools:
            end = original_bases[i + 1]
            if bases[i:i + 2] != (start, end) or result[start:end] != data[start:end]:
                raise ValueError('Unrecognized section moved or changed')
    for section, base, end, encoded, _, _, _ in prepared:
        delta = base - section['base']
        pool_start = section['pool_start'] + delta
        metadata = bytearray(result[base:pool_start])
        for fields, record in zip(section['records'], encoded):
            cursor = None
            for field, expected in zip(fields, record):
                pos = field['ptr_pos'] - section['base']
                address = base + struct.unpack_from('<h', metadata, pos)[0]
                stop = result.find(b'\0', address, end)
                if not pool_start <= address <= stop < end or result[address:stop] != expected:
                    raise ValueError('batdat: rebuilt reference verification failed')
                if cursor is not None and cursor != address:
                    raise ValueError('batdat: rebuilt name and description are not adjacent')
                cursor = stop + 1
                metadata[pos:pos + 2] = data[field['ptr_pos']:field['ptr_pos'] + 2]
        if metadata != data[section['base']:section['pool_start']]:
            raise ValueError('batdat: non-text record data changed')
    return bytes(result), details
