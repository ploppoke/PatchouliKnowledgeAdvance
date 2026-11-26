# PatchouliKnowledgeAdvance

PatchouliKnowledgeAdvance (PKA) stages guarded edits in a copy of a Git-pinned Pokémon GBA decomp checkout, compiles it, and verifies the rebuilt ROM. The Scarlet demo renames Littleroot, adds rain, changes a truck tile, and edits the moving-box dialogue. Treecko becomes Cirno in the species table; its sprites, moves, and evolutions are unchanged.

## Install and build

Use Python 3.10+ and Git. In a virtual environment, install PKA and [gba-tools](https://github.com/ploppoke/gba-tools) from sibling checkouts, or use the toolkit from GitHub:

```sh
python -m pip install -e ../gba-tools -e .
# or
python -m pip install 'gba-tools @ git+https://github.com/ploppoke/gba-tools.git' .
```

The [Scarlet manifest](manifests/scarlet.json) pins a clean fufufu revision. Set up the clang, picolibc, ARM builtins, and Wonderful binutils described in [fufufu's build notes](https://github.com/ploppoke/pokeemerald-fufufu/blob/main/OBFUSCATION.md). Use plain clang, not O-MVLL.

```sh
pka plan manifests/scarlet.json --base ../fufufu
pka proof manifests/scarlet.json --base ../fufufu --llvm-prefix ../toolchain/llvm \
  --out-dir out/scarlet --make gmake
pka verify manifests/scarlet.json "$(cat out/scarlet/checkout.txt)"
pka decode "$(cat out/scarlet/checkout.txt)/pokepka-demo.gba" 0x08317102 --length 128 \
  --charmap ../fufufu/charmap.txt  # box text in the recorded build; use verify to resolve a different link
python -m unittest discover -s tests
```

`proof` stages a fresh checkout under the temporary directory and runs `make USE_CLANG=1 OBFUSCATE=0 BUILD_NAME=pka-demo LLVM_PREFIX=… rom -j8` there, with Wonderful's bin directory prepended to `PATH`. It records the checkout path, build log, [source diff](proof/scarlet-source.diff), and [verification report](proof/scarlet-verification.txt). The ROM, ELF, and link map stay in that checkout. Use `pka stage MANIFEST --base BASE NEW_TREE` to stage without building; `python -m pka` is equivalent to `pka`.

## Manifest v1

- `base` identifies the full Git commit and checkout-relative `charmap`. The checkout must have no tracked changes.
- `edits` names tracked `path`s, exact `expect_before` values, and replacements. `replace` edits literal source; `game-text` additionally checks its encoded capacity; `script` accepts `.string` lines and requires final `$`. Text kinds support `anchor` and `end` to scope a replacement. `species` requires both markers, bounds all six stats and 13-byte name/category fields, and writes a `MON_TYPES(TYPE_…)` field. `tile` takes a layout ID/table and zero-based `[x,y]`; it guards the original 16-bit word and preserves collision/elevation bits.
- `verify.generated` checks generated files. `verify.rom` checks `text`, `u8`, `u16`, or `bytes` by rebuilt ELF `symbol` plus optional byte `delta` and ROM pointer indirection. Text checks include the encoded `FF` terminator. PKA reports the ROM SHA-256 and verifies its header complement. It never patches the built ROM.

## Emulator proof

Build the harness with `make build/boots.shot` (libmGBA headers and library required; use `MGBA_PREFIX` for a non-default installation). With just `--harness build/boots.shot`, `pka proof` captures title. The gameplay timelines require a matching local save; see the [measured frames](proof/scarlet-visual.txt).

```sh
rom="$(cat out/scarlet/checkout.txt)/pokepka-demo.gba"
mkdir -p out/captures
build/boots.shot "$rom" out/captures/box --keys scenarios/scarlet-box.keys \
  --sram /path/to/local-save.srm
```

PKA is not a GUI map editor or a generic source parser. It trusts the selected checkout and its Makefiles; do not build untrusted sources. Back up saves: one successful emulator session does not establish save compatibility or validate the rest of the game. Use ROMs you are entitled to modify and keep ROMs, ELFs, and saves out of the repository.
