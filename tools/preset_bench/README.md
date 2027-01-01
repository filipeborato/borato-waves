# Preset bench

Plays Borato Waves and Serum 2 with the same MIDI through their VST3s, measures the results and serves blind listening sessions. It is a local tool: off in the default build, absent from CI and from the installer. It needs Python with NumPy; Serum is only needed for the references.

Build it once, and again after changing a preset:

```
cmake -S . -B build -DBORATOWAVE_BUILD_BENCH=ON
cmake --build build --config Release --target BoratoWave_VST3 preset_bench_host preset_bench_export
```

| Command (`python tools/preset_bench/bench.py ...`) | What it does |
|---|---|
| `render borato [--category Bass] [--name "Rubber Floor"] [--take bass-v2]` | Renders factory presets. `--take` keeps a version under its own name |
| `capture "Preset name" --category Bass` | Opens Serum's editor, keeps the preset you choose and checks that it restores |
| `render serum` | Renders every captured reference |
| `report [take] [--category Bass]` | Measures a take against the references |
| `listen [--take borato --take serum] [--category Bass]` | Blind session in the browser; `--resume <file>` continues one |
| `results` | Scores by preset and session, and which measurements follow them |

- Renders are kept while the plugin, state, performance and settings stay the same. A plugin that hangs or crashes costs only its own render, which is logged as an error.
- Each render writes `<performance>.wav` as played, `<performance>.matched.wav` at -23 LUFS and `<performance>.json` with versions, hashes and settings.
- Everything goes to `.scratch/preset-quality/bench`, which Git ignores. Never commit states, presets or audio from Serum. `references.json` may be committed: it holds names and categories only.
- A third of the references in each category is held back from reports and listening. Only `--final` uses it.
- Scores belong to a preset and the exact state it was heard with. To compare an old version with a new one, render each under its own `--take`.
- Plugins do not say when they finish loading. Renders wait `--settle` seconds (2 by default); raise it for large samples.

Tests: `python tools/preset_bench/test_bench.py`. The parts that need a plugin are skipped when it is not there.
