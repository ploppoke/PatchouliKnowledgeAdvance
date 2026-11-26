"""Plan and stage exact source edits against a pinned decomp checkout."""

from __future__ import annotations

import difflib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from gba_tools.charmap import Charmap


@dataclass(frozen=True)
class FileEdit:
    path: Path
    before: bytes
    after: bytes
    binary: bool

    def diff(self):
        if self.binary:
            before = [self.before.hex(' ') + '\n']
            after = [self.after.hex(' ') + '\n']
        else:
            before = self.before.decode().splitlines(keepends=True)
            after = self.after.decode().splitlines(keepends=True)
        return ''.join(difflib.unified_diff(before, after, f'a/{self.path}', f'b/{self.path}'))


def fields(obj, required, optional=()):
    if not isinstance(obj, dict) or set(required) - obj.keys() or obj.keys() - set(required) - set(optional):
        raise ValueError(f"expected keys {', '.join(required)} (optional: {', '.join(optional) or 'none'})")


def string(value):
    if not isinstance(value, str) or not value:
        raise ValueError('expected a nonempty string')
    return value


def number(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f'expected an integer in {minimum}..{maximum}: {value!r}')
    return value


def unique(text, marker):
    index = text.find(marker)
    if index < 0 or text.find(marker, index + 1) >= 0:
        raise ValueError(f'expected exactly one occurrence of {marker!r}')
    return index


def inside(tree: Path, value):
    rel = Path(string(value))
    if rel.is_absolute() or '..' in rel.parts or not rel.parts or '.git' in rel.parts:
        raise ValueError(f'invalid checkout path: {rel}')
    path = tree / rel
    if path.resolve() != path or not path.is_file():
        raise ValueError(f'expected a regular, non-symlink checkout file: {rel}')
    return rel


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate manifest key: {key}')
        result[key] = value
    return result


def load_manifest(path: Path):
    manifest = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_keys)
    fields(manifest, ('version', 'base', 'edits'), ('verify',))
    if type(manifest['version']) is not int or manifest['version'] != 1:
        raise ValueError('manifest version must be 1')
    base = manifest['base']
    fields(base, ('commit', 'charmap'))
    if not re.fullmatch(r'[0-9a-f]{40}', string(base['commit'])):
        raise ValueError('base.commit must be a full Git commit hash')
    string(base['charmap'])
    if not isinstance(manifest['edits'], list) or not manifest['edits']:
        raise ValueError('edits must be nonempty')
    return manifest


def _git(tree, *args):
    return subprocess.run(['git', '--no-optional-locks', '-C', str(tree), *args],
                          check=True, text=True, stdout=subprocess.PIPE).stdout.strip()


def check_base(tree: Path, commit: str, *, clean=True):
    if Path(_git(tree, 'rev-parse', '--show-toplevel')).resolve() != tree:
        raise ValueError('base must be the root of a Git checkout')
    actual = _git(tree, 'rev-parse', 'HEAD')
    if actual != commit:
        raise ValueError(f'base commit mismatch: expected {commit}, found {actual}')
    if clean and _git(tree, 'status', '--porcelain', '--untracked-files=no'):
        raise ValueError('base has tracked changes; use a clean checkout of the pinned commit')


def _tiles(tree, data, op):
    fields(op, ('kind', 'path', 'layout_table', 'layout', 'cell', 'expect_before', 'value'))
    layouts = json.loads((tree / inside(tree, op['layout_table'])).read_text(encoding='utf-8'))['layouts']
    matches = [layout for layout in layouts if layout['id'] == op['layout']]
    if len(matches) != 1 or Path(matches[0]['blockdata_filepath']) != Path(op['path']):
        raise ValueError('layout ID must uniquely point at the edited blockdata')
    width, height = matches[0]['width'], matches[0]['height']
    if len(data) != 2 * width * height:
        raise ValueError('blockdata size does not match the layout dimensions')
    cell = op['cell']
    if not isinstance(cell, list) or len(cell) != 2:
        raise ValueError('cell must be [x, y]')
    x, y = number(cell[0], 0, width - 1), number(cell[1], 0, height - 1)
    offset = 2 * (y * width + x)
    before = number(op['expect_before'], 0, 0xFFFF)
    after = number(op['value'], 0, 0xFFFF)
    found = int.from_bytes(data[offset:offset + 2], 'little')
    if found != before:
        raise ValueError(f'cell ({x},{y}) expected {before:#06x}, found {found:#06x}')
    if (before ^ after) & ~0x03FF:
        raise ValueError('tile edit changes collision or elevation')
    return data[:offset] + after.to_bytes(2, 'little') + data[offset + 2:]


def encode_text(codec: Charmap, text: str, capacity: int) -> bytes:
    data = codec.encode(text) + b'\xff'
    if len(data) > capacity:
        raise ValueError(f'encoded text plus EOS exceeds {capacity} bytes')
    decoded = codec.decode(data, 0, len(data), (0xFF,))
    if decoded.terminator != 0xFF or decoded.byte_length != len(data) - 1 or decoded.unknown:
        raise ValueError('text has an early EOS or invalid encoding')
    return data


def _replace(source, before, after):
    offset = unique(source, before)
    return source[:offset] + after + source[offset + len(before):]


_SPECIES_FIELDS = ('baseHP', 'baseAttack', 'baseDefense', 'baseSpeed', 'baseSpAttack', 'baseSpDefense',
                   'types', 'speciesName', 'categoryName')


def _species(scope, op, codec):
    before, after = op['expect_before'], op['value']
    fields(before, _SPECIES_FIELDS)
    fields(after, _SPECIES_FIELDS)
    for field in _SPECIES_FIELDS:
        pattern = re.compile(r'^([ \t]*\.' + field + r'[ \t]*=[ \t]*)([^,\r\n]+)(,)', re.M)
        matches = list(pattern.finditer(scope))
        if len(matches) != 1:
            raise ValueError(f'expected exactly one .{field} assignment')
        match = matches[0]
        if field.startswith('base'):
            old, new = (str(number(values[field], 1, 255)) for values in (before, after))
        elif field == 'types':
            old, new = (string(values[field]) for values in (before, after))
            if not all(re.fullmatch(r'TYPE_[A-Z_]+', typ) for typ in (old, new)):
                raise ValueError('species type must be a TYPE_* constant')
            old, new = f'MON_TYPES({old})', f'MON_TYPES({new})'
        else:
            old, new = string(before[field]), string(after[field])
            if any(ch in old + new for ch in '\n\r"\\'):
                raise ValueError('species text must be a plain C string')
            encode_text(codec, new, 13)
            old, new = f'_("{old}")', f'_("{new}")'
        if match[2] != old:
            raise ValueError(f'.{field}: expected {old!r}, found {match[2]!r}')
        scope = scope[:match.start(2)] + new + scope[match.end(2):]
    return scope


def _text(data, op, codec):
    kind = op['kind']
    extras = ('capacity',) if kind in ('game-text', 'script') else ()
    fields(op, ('kind', 'path', 'expect_before', 'value', *extras), ('anchor', 'end'))
    source = data.decode('utf-8')
    start = unique(source, string(op['anchor'])) if 'anchor' in op else 0
    end = source.index(string(op['end']), start + 1) if 'end' in op else len(source)
    scope = source[start:end]
    if kind == 'species':
        if 'anchor' not in op or 'end' not in op:
            raise ValueError('species edits require entry bounds')
        changed = _species(scope, op, codec)
    else:
        before, after = string(op['expect_before']), string(op['value'])
        if kind == 'game-text':
            encode_text(codec, after, number(op['capacity'], 2, 4096))
        elif kind == 'script':
            lines = [re.fullmatch(r'\s*\.string "([^"\r\n]*)"\s*', line) for line in after.splitlines()]
            if not lines or not all(lines):
                raise ValueError('script value must contain only .string directives')
            text = ''.join(line[1] for line in lines)
            if not text.endswith('$') or '$' in text[:-1]:
                raise ValueError('script must end in one $ terminator')
            encode_text(codec, text[:-1], number(op['capacity'], 2, 4096))
        changed = _replace(scope, before, after)
    return (source[:start] + changed + source[end:]).encode('utf-8')


def plan_edits(tree: Path, manifest):
    tree = tree.resolve()
    check_base(tree, manifest['base']['commit'])
    codec = Charmap.load(tree / inside(tree, manifest['base']['charmap']))
    edits = {}
    for op in manifest['edits']:
        try:
            path = inside(tree, op['path'])
            if not _git(tree, 'ls-files', '--error-unmatch', '--', str(path)):
                raise ValueError('edits must target tracked source')
            kind = op['kind']
            binary = kind == 'tile'
            prev = edits.get(path)
            current = prev.after if prev else (tree / path).read_bytes()
            if prev and prev.binary != binary:
                raise ValueError('cannot mix text edits and blockdata edits of the same file')
            if binary:
                after = _tiles(tree, current, op)
            elif kind in ('replace', 'game-text', 'script', 'species'):
                after = _text(current, op, codec)
            else:
                raise ValueError(f'unknown source edit {kind!r}')
            if current == after:
                raise ValueError('edit does not change the file')
            edits[path] = FileEdit(path, prev.before if prev else current, after, binary)
        except (KeyError, TypeError, subprocess.CalledProcessError, ValueError) as exc:
            raise ValueError(f"{op.get('path', 'edit') if isinstance(op, dict) else 'edit'}: {exc}") from exc
    return tuple(edits.values())


def stage(base: Path, target: Path, manifest):
    base, target = base.resolve(), target.resolve()
    if target.is_relative_to(base) or target.exists():
        raise ValueError('staging requires a new directory outside the base checkout')
    edits = plan_edits(base, manifest)
    subprocess.run(['git', 'clone', '--quiet', '--shared', '--no-checkout', str(base), str(target)], check=True)
    subprocess.run(['git', '-C', str(target), 'checkout', '--quiet', '--detach', manifest['base']['commit']], check=True)
    for edit in edits:
        target_path = target / edit.path
        if target_path.read_bytes() != edit.before:
            raise ValueError(f'staged source changed: {edit.path}')
    for edit in edits:
        (target / edit.path).write_bytes(edit.after)
    return edits
