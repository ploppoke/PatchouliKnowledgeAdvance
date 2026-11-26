"""Verify regenerated sources and ELF-resolved data in the rebuilt GBA ROM."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from gba_tools.charmap import Charmap
from gba_tools.image import ROM_BASE, ROM_LIMIT, Image
from gba_tools.patch import HEADER_COMPLEMENT, HEADER_SIZE, header_complement

from .source import check_base, encode_text, fields, inside, number, string


def _rom_span(rom, elf, address, size):
    if not ROM_BASE <= address < address + size <= ROM_LIMIT:
        raise ValueError(f'invalid GBA ROM address {address:#x}')
    start = rom.resolve(address, address=True)
    end = start + size
    if end > len(rom.data):
        raise ValueError(f'ROM read at {address:#x} extends past the image')
    elf_start = elf.resolve(address, address=True)
    region = elf.region_at_address(address)
    actual = rom.data[start:end]
    if elf_start + size > region.end or elf.data[elf_start:elf_start + size] != actual:
        raise ValueError(f'ROM and ELF data disagree at {address:#x}')
    return actual


def _expect(entry, codec):
    kind = entry['kind']
    value = entry['value']
    if kind == 'text':
        return encode_text(codec, string(value), number(entry.get('capacity'), 1, 4096))
    if 'capacity' in entry:
        raise ValueError('capacity is only allowed for text checks')
    if kind == 'u8':
        return number(value, 0, 255).to_bytes(1, 'little')
    if kind == 'u16':
        return number(value, 0, 65535).to_bytes(2, 'little')
    if kind == 'bytes' and isinstance(value, list) and value:
        return bytes(number(byte, 0, 255) for byte in value)
    raise ValueError(f'invalid ROM check kind or value: {kind!r}')


def verify(tree: Path, rom_path: Path, elf_path: Path, manifest):
    tree = tree.resolve()
    check_base(tree, manifest['base']['commit'], clean=False)
    checks = manifest.get('verify')
    fields(checks, ('rom',), ('generated',))
    if not isinstance(checks['rom'], list) or not checks['rom']:
        raise ValueError('verify.rom must be a nonempty list')
    codec = Charmap.load(tree / inside(tree, manifest['base']['charmap']))
    report = []
    for entry in checks.get('generated', []):
        fields(entry, ('path', 'contains'))
        rel = inside(tree, entry['path'])
        if string(entry['contains']) not in (tree / rel).read_text(encoding='utf-8'):
            raise ValueError(f'{rel}: regenerated source is missing {entry["contains"]!r}')
        report.append(f'Generated {rel}: {entry["contains"]}')

    rom, elf = Image.read(rom_path), Image.read(elf_path)
    if rom.is_elf or not elf.is_elf or not HEADER_SIZE <= len(rom.data) <= ROM_LIMIT - ROM_BASE:
        raise ValueError('expected a GBA ROM and a companion ARM ELF')
    if rom.data[HEADER_COMPLEMENT] != header_complement(rom.data):
        raise ValueError('rebuilt ROM has an invalid GBA header complement')
    for entry in checks['rom']:
        fields(entry, ('label', 'symbol', 'kind', 'value'), ('delta', 'pointer', 'capacity', 'symbol_size'))
    names = {string(entry['symbol']) for entry in checks['rom']}
    symbols = {}
    for symbol in elf.symbols():
        if symbol.name in names and elf.region_at_address(symbol.start) is not None:
            symbols.setdefault(symbol.name, set()).add((symbol.start, symbol.size))
    for entry in checks['rom']:
        label = string(entry['label'])
        matches = symbols.get(entry['symbol'], ())
        if len(matches) != 1:
            raise ValueError(f'{label}: ELF symbol {entry["symbol"]!r} missing or ambiguous')
        base, size = next(iter(matches))
        if 'symbol_size' in entry and size != number(entry['symbol_size'], 1, ROM_LIMIT - ROM_BASE):
            raise ValueError(f'{label}: unexpected ELF symbol size {size:#x}')
        delta = number(entry.get('delta', 0), 0, ROM_LIMIT - ROM_BASE - 1)
        expected = _expect(entry, codec)
        pointer = entry.get('pointer', False)
        if type(pointer) is not bool:
            raise ValueError(f'{label}: pointer must be true or false')
        if size and delta + (4 if pointer else len(expected)) > size:
            raise ValueError(f'{label}: read extends past the ELF symbol')
        address = base + delta
        if pointer:
            address = int.from_bytes(_rom_span(rom, elf, address, 4), 'little')
        actual = _rom_span(rom, elf, address, len(expected))
        if actual != expected:
            raise ValueError(f'{label} at {address:#010x}: expected {expected.hex(" ")}, got {actual.hex(" ")}')
        if entry['kind'] == 'text':
            decoded = codec.decode(actual, 0, len(actual), (0xFF,))
            if decoded.terminator != 0xFF or decoded.byte_length != len(actual) - 1 or decoded.unknown:
                raise ValueError(f'{label}: invalid terminated text')
            value = f'{decoded.text!r} [{actual.hex(" ")}]'
        else:
            value = actual.hex(' ')
        report.append(f'{label} @ {address:#010x} (ROM {address - ROM_BASE:#09x}): {value}')
    digest = sha256(rom.data).hexdigest()
    report.append(f'SHA-256 {digest}  {rom_path.name}')
    return '\n'.join(report) + '\n'
