import json
import struct
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from gba_tools.image import ROM_BASE
from gba_tools.patch import HEADER_COMPLEMENT, header_complement

from pka.build import artifacts, build_command
from pka.source import load_manifest, plan_edits, stage
from pka.verify import verify


def git(tree, *args):
    return subprocess.run(['git', '-C', str(tree), *args], check=True, capture_output=True, text=True).stdout.strip()


class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.base = self.root / 'base'
        self.base.mkdir()
        self.staged = self.root / 'staged'
        self.originals = {
            'charmap.txt': b"'A' = BB\n'B' = BC\n'\\p' = FB\nPLAYER = FD 01\n",
            'names.json': b'{ "entry": "A" }\n',
            'weather.json': b'{ "weather": "SUNNY" }\n',
            'layouts.json': b'{"layouts":[{"id":"ROOM","width":2,"height":2,"blockdata_filepath":"room.bin"}]}',
            'room.bin': bytes.fromhex('01 00 02 00 03 00 13 32'),
            'scripts.inc': b'Text:\n\t.string "A$"\n',
            'species.h': (b'[TREECKO] = {\n    .baseHP = 1,\n    .baseAttack = 2,\n    .baseDefense = 3,\n'
                          b'    .baseSpeed = 4,\n    .baseSpAttack = 5,\n    .baseSpDefense = 6,\n'
                          b'    .types = MON_TYPES(TYPE_GRASS),\n    .speciesName = _("A"),\n'
                          b'    .categoryName = _("A"),\n},\n[NEXT] = {\n    .baseHP = 1,\n},\n'),
        }
        for path, data in self.originals.items():
            (self.base / path).write_bytes(data)
        git(self.base, 'init', '--quiet')
        git(self.base, 'add', '.')
        git(self.base, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', '-c',
            'commit.gpgsign=false', 'commit', '--quiet', '-m', 'Fixture')
        before = dict(zip(('baseHP', 'baseAttack', 'baseDefense', 'baseSpeed', 'baseSpAttack', 'baseSpDefense'), range(1, 7)))
        before.update(types='TYPE_GRASS', speciesName='A', categoryName='A')
        self.manifest = {
            'version': 1,
            'base': {'commit': git(self.base, 'rev-parse', 'HEAD'), 'charmap': 'charmap.txt'},
            'edits': [
                {'kind': 'game-text', 'path': 'names.json', 'anchor': '"entry"', 'expect_before': 'A', 'value': 'B', 'capacity': 2},
                {'kind': 'replace', 'path': 'weather.json', 'expect_before': '"SUNNY"', 'value': '"RAIN"'},
                {'kind': 'tile', 'path': 'room.bin', 'layout': 'ROOM', 'layout_table': 'layouts.json', 'cell': [1, 1],
                 'expect_before': 0x3213, 'value': 0x3202},
                {'kind': 'species', 'path': 'species.h', 'anchor': '[TREECKO]', 'end': '[NEXT]', 'expect_before': before,
                 'value': before | {'baseHP': 45, 'types': 'TYPE_ICE', 'speciesName': 'B', 'categoryName': 'B'}},
                {'kind': 'script', 'path': 'scripts.inc', 'anchor': 'Text:', 'expect_before': '\t.string "A$"',
                 'value': '\t.string "B{PLAYER}\\p$"', 'capacity': 5},
            ],
        }

    def test_stage(self):
        edits = stage(self.base, self.staged, self.manifest)
        self.assertEqual(len(edits), 5)
        self.assertEqual((self.staged / 'room.bin').read_bytes(), bytes.fromhex('01 00 02 00 03 00 02 32'))
        self.assertEqual((self.staged / 'scripts.inc').read_text(), 'Text:\n\t.string "B{PLAYER}\\p$"\n')
        self.assertEqual((self.staged / 'names.json').read_text(), '{ "entry": "B" }\n')
        self.assertEqual((self.staged / 'weather.json').read_text(), '{ "weather": "RAIN" }\n')
        species = (self.staged / 'species.h').read_text()
        self.assertIn('.types = MON_TYPES(TYPE_ICE)', species)
        self.assertIn('.baseHP = 45,', species)
        self.assertTrue(species.endswith('[NEXT] = {\n    .baseHP = 1,\n},\n'))
        self.assertIn('--- a/room.bin', edits[2].diff())
        for name, expected in self.originals.items():
            self.assertEqual((self.base / name).read_bytes(), expected)
        with self.assertRaisesRegex(ValueError, 'new directory'):
            stage(self.base, self.base / 'child', self.manifest)

    def test_provenance_mismatch(self):
        base = self.manifest['base']
        wrong = self.manifest | {'base': base | {'commit': '0' * 40}}
        with self.assertRaisesRegex(ValueError, 'commit mismatch'):
            stage(self.base, self.staged, wrong)
        self.assertFalse(self.staged.exists())
        (self.base / 'names.json').write_text('changed\n')
        with self.assertRaisesRegex(ValueError, 'tracked changes'):
            plan_edits(self.base, self.manifest)

    def test_guards_and_constraints(self):
        for index, changes, reason in [
            (0, {'value': 'BBB'}, 'exceeds 2 bytes'),
            (1, {'expect_before': 'SNOW'}, 'exactly one occurrence'),
            (2, {'value': 0x3602}, 'collision or elevation'),
            (2, {'expect_before': 0x3202}, 'found 0x3213'),
            (2, {'cell': [2, 1]}, 'expected an integer'),
            (3, {'value': self.manifest['edits'][3]['value'] | {'speciesName': 'B' * 13}}, 'exceeds 13 bytes'),
            (4, {'capacity': 4}, 'exceeds 4 bytes'),
            (4, {'value': '\t.string "B"'}, r'one \$ terminator'),
        ]:
            edits = self.manifest['edits'].copy()
            edits[index] = edits[index] | changes
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                plan_edits(self.base, self.manifest | {'edits': edits})

    def test_manifest_and_build_command(self):
        path = self.root / 'manifest.json'
        path.write_text(json.dumps(self.manifest))
        self.assertEqual(load_manifest(path), self.manifest)
        path.write_text('{"version":1,"version":2}')
        with self.assertRaisesRegex(ValueError, 'duplicate manifest key'):
            load_manifest(path)
        llvm = self.root / 'llvm'
        self.assertEqual(build_command('gmake', 'pka-demo', 8, llvm),
                         ['gmake', 'USE_CLANG=1', 'OBFUSCATE=0', 'BUILD_NAME=pka-demo', f'LLVM_PREFIX={llvm}', 'rom', '-j8'])
        self.assertEqual(artifacts(self.staged, 'pka-demo')[0].name, 'pokepka-demo.gba')
        with self.assertRaisesRegex(ValueError, 'build name'):
            build_command('make', '../escape', 8, llvm)

    def test_verify_rebuilt_rom_data_and_elf(self):
        rom = bytearray(0x100)
        rom[0xC0:0xC4] = (ROM_BASE + 0xD0).to_bytes(4, 'little')
        rom[0xD0:0xD5] = bytes.fromhex('bc fd 01 fb ff')
        rom[HEADER_COMPLEMENT] = header_complement(rom)
        strings = b'\0entry\0'
        symbols = bytes(16) + struct.pack('<IIIBBH', 1, ROM_BASE + 0xC0, 4, 0x11, 0, 1)
        strs = 52 + len(rom)
        syms = strs + len(strings)
        shoff = syms + len(symbols)
        header = b'\x7fELF\x01\x01\x01' + bytes(9) + struct.pack(
            '<HHIIIIIHHHHHH', 2, 40, 1, 0, 0, shoff, 0, 52, 0, 0, 40, 4, 0)
        sections = (
            (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
            (0, 1, 2, ROM_BASE, 52, len(rom), 0, 0, 4, 0),
            (0, 3, 0, 0, strs, len(strings), 0, 0, 1, 0),
            (0, 2, 0, 0, syms, len(symbols), 2, 1, 4, 16),
        )
        rom_path, elf_path, _ = artifacts(self.root, 'pka-demo')
        rom_path.write_bytes(rom)
        elf_path.write_bytes(header + rom + strings + symbols + b''.join(struct.pack('<10I', *s) for s in sections))
        checks = {'rom': [{'label': 'Script', 'symbol': 'entry', 'pointer': True, 'kind': 'text',
                           'capacity': 5, 'value': r'B{PLAYER}\p'}]}
        manifest = self.manifest | {'verify': checks}
        report = verify(self.base, rom_path, elf_path, manifest)
        self.assertIn(repr(r'B{PLAYER}\p'), report)
        self.assertIn('SHA-256', report)
        rom[0xD0] = 0xBB
        rom_path.write_bytes(rom)
        with self.assertRaisesRegex(ValueError, 'ROM and ELF data disagree'):
            verify(self.base, rom_path, elf_path, manifest)


if __name__ == '__main__':
    unittest.main()
