"""Run an explicitly trusted boots.shot executable on a rebuilt ROM."""

import subprocess
from pathlib import Path


def capture(rom: Path, directory: Path, harness: Path, timeline: Path | None, sram: Path | None):
    directory.mkdir()
    keys = str(timeline.resolve(strict=True)) if timeline else '0,4500,title'
    command = [str(harness.resolve(strict=True)), str(rom), str(directory / 'shot'), '--keys', keys]
    if sram:
        command += ['--sram', str(sram.resolve(strict=True))]
    subprocess.run(command, check=True, timeout=60)
    images = sorted(directory.glob('shot.*.png'))
    if not images:
        raise ValueError('harness made no PNG captures')
    return images
