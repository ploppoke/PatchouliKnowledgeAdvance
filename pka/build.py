"""Build the staged fufufu tree with clang and ARM GNU binutils."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


def _validate_name(name: str):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', name):
        raise ValueError('build name must contain only letters, digits, underscores and hyphens')


def build_command(make: str, name: str, jobs: int, llvm: Path):
    _validate_name(name)
    if not 1 <= jobs <= 256:
        raise ValueError('jobs must be 1..256')
    return [make, 'USE_CLANG=1', 'OBFUSCATE=0', f'BUILD_NAME={name}',
            f'LLVM_PREFIX={llvm.resolve()}', 'rom', f'-j{jobs}']


def artifacts(tree: Path, name: str):
    _validate_name(name)
    return tuple(tree / f'poke{name}.{extension}' for extension in ('gba', 'elf', 'map'))


def build(tree: Path, *, make: str, name: str, jobs: int, llvm: Path, arm_bin: Path, log: Path):
    command = build_command(make, name, jobs, llvm)
    env = os.environ | {'PATH': str(arm_bin.resolve()) + os.pathsep + os.environ.get('PATH', '')}
    with log.open('x', encoding='utf-8') as stream:
        subprocess.run(command, cwd=tree, env=env, stdout=stream, stderr=subprocess.STDOUT, check=True)
    files = artifacts(tree, name)
    for path in files:
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f'build completed without {path.name}; see {log}')
    return files
