# Preset bench

Plays Borato Waves and Serum 2 with the same MIDI through their VST3s, measures the results and serves blind listening sessions. It is a local tool: off in the default build, absent from CI and from the installer. Serum is only needed for the references.

Build it once, and again after changing a preset:

```
cmake -S . -B build -DBORATOWAVE_BUILD_BENCH=ON
cmake --build build --config Release --target BoratoWave_VST3 preset_bench_host preset_bench_export
python -m venv build/bench_venv
build/bench_venv/Scripts/python -m pip install -r tools/preset_bench/requirements.txt
```

| Command (`build/bench_venv/Scripts/python tools/preset_bench/bench.py ...`) | What it does |
|---|---|
| `render borato [--category Bass] [--name "Rubber Floor"] [--take bass-v2]` | Renders factory presets. `--take` keeps a version under its own name |
| `study` | Measures Serum's factory Bass, Lead, Pad, Pluck and Keys presets, reads how each is built, and switches one technique off at a time to weigh it. Takes about an hour; an interrupted run continues |
| `render serum` | Renders the references that `study` chose for listening |
| `report [take] [--category Bass]` | Measures a take against the ranges found by `study` |
| `listen [--take borato --take serum] [--category Bass]` | Blind session in the browser; `--resume <file>` continues one |
| `results` | Scores by preset and session, and which measurements follow them |

- Renders are kept while the plugin, state, performance and settings stay the same. A plugin that hangs or crashes costs only its own render, which is logged as an error.
- Each render writes `<performance>.wav` as played, `<performance>.matched.wav` at -23 LUFS and `<performance>.json` with versions, hashes and settings.
- Everything goes to `.scratch/preset-quality/bench`, which Git ignores. Never commit states, presets or audio from Serum. `references.json` may be committed: it holds names and categories only. `study` deletes the audio it has measured.
- Serum says nothing when a preset names a table or sample it cannot find. The bench reads the state back and turns every value that was lost into an error.
- A third of the presets in each category, fixed by a hash of the name, is held back from ranges, statistics and listening. Only `--final` uses it.
- Scores belong to a preset and the exact state it was heard with. To compare an old version with a new one, render each under its own `--take`.
- Plugins do not say when they finish loading. Renders wait `--settle` seconds (2 by default); raise it for large samples.

Tests: `build/bench_venv/Scripts/python tools/preset_bench/test_bench.py`. The parts that need a plugin are skipped when it is not there.
