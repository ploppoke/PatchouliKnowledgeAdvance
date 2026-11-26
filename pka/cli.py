"""Source-first command line for planning, staging and proving a decomp edit."""

from __future__ import annotations

import argparse
import shlex
import subprocess
from pathlib import Path
from tempfile import mkdtemp

from gba_tools.cli import main as gba_tools_main

from .build import artifacts, build, build_command
from .source import load_manifest, plan_edits, stage
from .verify import verify
from .visual import capture


def main(argv=None):
    parser = argparse.ArgumentParser(prog='pka', description='Edit and recompile a pinned Pokémon GBA decomp checkout')
    sub = parser.add_subparsers(dest='action', required=True)
    for action, help_text in (
        ('plan', 'validate and print the source diff'),
        ('stage', 'apply source edits to a new checkout'),
        ('verify', 'verify generated files and rebuilt ROM data'),
        ('proof', 'stage, rebuild and record source and ROM proof'),
    ):
        cmd = sub.add_parser(action, help=help_text)
        cmd.add_argument('manifest', type=Path)
        if action in ('plan', 'stage', 'proof'):
            cmd.add_argument('--base', type=Path, required=True, help='original decomp checkout')
        if action in ('stage', 'verify'):
            cmd.add_argument('tree', type=Path, help='staged decomp checkout')
        if action in ('proof', 'verify'):
            cmd.add_argument('--build-name', default='pka-demo')
        if action == 'proof':
            cmd.add_argument('--out-dir', type=Path, required=True)
            cmd.add_argument('--llvm-prefix', type=Path, required=True)
            cmd.add_argument('--arm-bin', type=Path, default=Path('/opt/wonderful/toolchain/gcc-arm-none-eabi/bin'))
            cmd.add_argument('--make', default='make')
            cmd.add_argument('--jobs', type=int, default=8)
            cmd.add_argument('--harness', type=Path, help='trusted boots.shot executable (optional)')
            cmd.add_argument('--timeline', type=Path, help='mGBA input timeline; default captures title')
            cmd.add_argument('--sram', type=Path, help='starting save for the timeline')
    decode = sub.add_parser('decode', help='decode charmap text using gba-tools')
    decode.add_argument('rom')
    decode.add_argument('address')
    decode.add_argument('--charmap', required=True)
    decode.add_argument('--length', default='32')
    args = parser.parse_args(argv)
    try:
        if args.action == 'decode':
            return gba_tools_main(['text', 'decode', args.rom, args.address, '--charmap', args.charmap, '--length', args.length])
        manifest = load_manifest(args.manifest)
        if args.action == 'plan':
            print(''.join(edit.diff() for edit in plan_edits(args.base, manifest)), end='')
        elif args.action == 'stage':
            for edit in stage(args.base, args.tree, manifest):
                print(edit.path)
        elif args.action == 'verify':
            rom, elf, _ = artifacts(args.tree, args.build_name)
            print(verify(args.tree, rom, elf, manifest), end='')
        else:
            _proof(args, manifest)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(2, f'pka: error: {error}\n')
    return 0


def _proof(args, manifest):
    if (args.timeline or args.sram) and not args.harness:
        raise ValueError('--timeline and --sram require --harness')
    command = build_command(args.make, args.build_name, args.jobs, args.llvm_prefix)
    out = args.out_dir.resolve()
    if out.is_relative_to(args.base.resolve()):
        raise ValueError('proof output must be outside the base checkout')
    out.mkdir(parents=True)
    tree = Path(mkdtemp(prefix='pka-')) / 'decomp'
    (out / 'checkout.txt').write_text(f'{tree}\n', encoding='utf-8')
    edits = stage(args.base, tree, manifest)
    (out / 'source.diff').write_text(''.join(edit.diff() for edit in edits), encoding='utf-8')
    log = out / 'build.log'
    print(f'{tree}: {shlex.join(command)}\nBuild log: {log}', flush=True)
    rom, elf, linkmap = build(tree, make=args.make, name=args.build_name, jobs=args.jobs,
                              llvm=args.llvm_prefix, arm_bin=args.arm_bin, log=log)
    report = verify(tree, rom, elf, manifest)
    (out / 'verification.txt').write_text(report, encoding='utf-8')
    print(report, end='')
    print(f'Rebuilt ROM: {rom}\nELF: {elf}\nMap: {linkmap}', flush=True)
    if args.harness:
        for image in capture(rom, out / 'captures', args.harness, args.timeline, args.sram):
            print(image)
