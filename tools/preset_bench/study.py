"""Learns from Serum's factory presets: renders and measures them, reads how they are built, and switches one
technique off at a time to see what it is worth. Keeps numbers, never audio."""
import hashlib, inspect, json, re, shutil, statistics
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

import bench, measure, performances, serum

FOLDERS = {"Bass": ["Bass"], "Lead": ["Lead"], "Pad": ["Pad"], "Pluck": ["Pluck"], "Keys": ["Keyboard", "E Piano", "Piano"]}
LISTENED, FINAL = 10, 4  # references per category for listening, and those kept for the final check


@dataclass(frozen=True)
class Preset:
    category: str
    name: str
    path: Path


def factory():
    """Names without the spaces some end in, which Windows drops from folders."""
    found = [Preset(category, p.stem.strip(), p) for category, folders in FOLDERS.items() for f in folders for p in (serum.FACTORY / f).rglob("*.SerumPreset")]
    return sorted(found, key=lambda p: (p.category, p.name))


def reserved(names):
    """The third of each category, by hash of the name, that no range, statistic or guide may use."""
    held = set()
    for category in {c for c, _ in names}:
        ordered = sorted((n for c, n in set(names) if c == category), key=lambda n: hashlib.sha256(f"{category}/{n}".encode()).digest())
        held |= {(category, n) for n in ordered[:len(ordered) // 3]}
    return held


def vectors(rows):
    """Measurements on one scale: a unit is the distance from the 10th to the 90th percentile."""
    names = list(rows)
    keys = sorted(set.intersection(*(set(v) for v in rows.values())))
    table = np.array([[rows[n][k] for k in keys] for n in names])
    low, high = np.percentile(table, (10, 90), axis=0)
    return names, np.clip((table - low) / np.maximum(high - low, 1e-3), -1, 2)


def varied(rows, count):
    """The presets that together lie nearest to all the others: variety without the oddities."""
    names, table = vectors(rows)
    apart = np.abs(table[:, None] - table[None]).mean(axis=2)
    nearest, chosen = np.full(len(names), np.inf), []
    for _ in range(min(count, len(names))):
        cost = np.minimum(nearest[:, None], apart).sum(axis=0)
        cost[chosen] = np.inf
        chosen.append(int(cost.argmin()))
        nearest = np.minimum(nearest, apart[:, chosen[-1]])
    return [names[i] for i in chosen]


def measured_folder(folder, rate):
    logs = [json.loads(f.read_text(encoding="utf-8")) for f in Path(folder).glob("*.json")]
    audio = {r["performance"]: bench.read_wav(Path(folder) / f"{r['performance']}.wav")[0] for r in logs}
    values = measure.measure(audio, {r["performance"]: r["marks"] for r in logs}, rate)
    bands = measure.thirds(measure.matched(audio["phrase"], rate, -23), rate)
    return values, bands.tolist()


def measured(presets, folder, technique=None, what=("notes", "phrase", "repeat", "wheel"), workers=10, again=""):
    """One row per preset with its measurements and how it is built. Finished rows are kept; audio is deleted."""
    made_by = hashlib.sha256(b"".join(Path(m.__file__).read_bytes() for m in (measure, performances)) + inspect.getsource(serum.lost).encode()
                             + serum.SILENT.pattern.encode() + json.dumps(bench.SETTINGS).encode()
                             + bench.sha256(bench.HOST).encode() + bench.sha256(bench.PLUGINS["serum"]).encode() + " ".join(what).encode()).hexdigest()
    label = technique or "intact" + again
    rows, missing = [], []
    for p in presets:
        file, data = folder / label / p.category / f"{p.name}.json", serum.state(p.path, technique)
        row = {"category": p.category, "preset": p.name, "technique": technique, "made_by": made_by, "status": "measured", "error": None, "values": None,
               "state": hashlib.sha256(data).hexdigest() if data else None}
        old = bench.read_log(file)
        if data is None:
            row["status"] = "unused"
        elif old and old["status"] in ("measured", "silent") and all(old[k] == row[k] for k in ("made_by", "state")):
            row = old
        else:
            missing.append((p, file, data, row))
        row["traits"] = serum.traits(serum.read(p.path)[1])
        rows.append(row)
    temporary = folder / "temporary"
    with ProcessPoolExecutor(min(workers, 8)) as pool:
        for i in range(0, len(missing), 20):
            jobs, batch = {}, missing[i:i + 20]
            for p, file, data, row in batch:
                state = temporary / "states" / p.category / f"{p.name}.serum"
                state.parent.mkdir(parents=True, exist_ok=True)
                state.write_bytes(data)
                jobs[p] = bench.Job("serum", p.category, p.name, bench.PLUGINS["serum"], state)
            records = bench.render(list(jobs.values()), temporary, only=what, workers=workers)
            errors = {}
            for r in records:
                if r["error"]:
                    errors.setdefault((r["category"], r["preset"]), r["error"])
            results = {p: pool.submit(measured_folder, temporary / "serum" / p.category / p.name, bench.SETTINGS["rate"])
                       for p in jobs if (p.category, p.name) not in errors}
            for p, file, _, row in batch:
                if p in results:
                    row["values"], row["bands"] = results[p].result()
                else:
                    row["error"] = errors[p.category, p.name]
                    row["status"] = next((s for s, start in (("silent", "silent"), ("incomplete", "not loaded as written")) if row["error"].startswith(start)), "failed")
                file.parent.mkdir(parents=True, exist_ok=True)
                bench.write_json(file, row)
            shutil.rmtree(temporary)
            print(f"{label}: {min(i + 20, len(missing))}/{len(missing)}", flush=True)
    return rows


def ranges(rows, category, final=False):
    values = [r["values"] for r in rows if r["category"] == category and r["status"] == "measured" and r["reserved"] == final]
    return measure.expected(values, 3 if final else 5)


def rows(work):
    """What `run` learned about every preset, with the third that is held back marked."""
    found = bench.read_log(work / "study/presets.json")
    if found is None:
        raise SystemExit("study Serum's presets first: bench.py study")
    return found


# ---- The same reading of a Borato preset

def borato_traits(state):
    text = Path(state).read_bytes()[8:].split(b"\0")[0].decode("utf-8", "replace")
    p = {k: float(v) for k, v in re.findall(r'<PARAM id="([^"]+)" value="([-+.\de]+)"', text)}
    on = lambda key: p.get(key, 0) > .5
    kinds = {1: "lfo", 2: "lfo", 3: "macro", 4: "macro", 5: "macro", 6: "macro", 7: "envelope", 8: "velocity", 9: "envelope", 10: "wheel"}
    destinations = {**dict.fromkeys((3, 9, 26, 30, 33), "pitch"), **dict.fromkeys((12, 13, 16, 17), "filter"), 18: "drive", 19: "space", 20: "space",
                    **dict.fromkeys((1, 2, 7, 8, 14, 15, 24, 25), "level")}
    used = [(int(p[f"mod{i}Source"]), int(p[f"mod{i}Destination"]), 100 * abs(p[f"mod{i}Amount"])) for i in range(1, 17) if on(f"mod{i}Enabled") and p[f"mod{i}Source"] and p[f"mod{i}Amount"]]
    purpose = lambda number: sorted({destinations.get(d, "timbre") for s, d, _ in used if s == number})
    sampler = ("Sample", "Granular", "Spectral")[int(p["sampleMode"])]
    oscillators = [o for o in ("oscA", "oscB") if on(o + "On")]
    order = [name for name, key in (("Distortion", "distOn"), ("Chorus", "chorusOn"), ("Delay", "delayOn"), ("Reverb", "reverbOn"), ("EQ", "eqOn"), ("Comp", "compOn")) if on(key)]
    return {
        "layers": len(oscillators) + on("subOn") + on("noiseOn") + on("sampleOn"), "engines": ["Wavetable"] * bool(oscillators) + ["Noise"] * on("noiseOn") + [sampler] * on("sampleOn") + ["Sub"] * on("subOn"),
        "unison": int(max((p[o + "Unison"] for o in oscillators), default=1)), "random_phase": any(p[o + "Random"] > 0 for o in oscillators),
        "warp": ["Bend"] * any(on(o + "WarpOn") for o in oscillators) + ["FM"] * (p["fmDepth"] > 0 or any(d == 23 for _, d, _ in used)), "filters": 1 + on("filter2On"), "routes": len(used), "pairs": [[kinds[s], destinations.get(d, "timbre"), amount] for s, d, amount in used],
        **{f"routes_{kind}": sum(kinds[s] == kind for s, _, _ in used) for kind in serum.SOURCES}, "envelopes": len({s for s, _, _ in used} & {7, 9}), "lfos": len({s for s, _, _ in used} & {1, 2}),
        "macros": [m for m in map(purpose, (3, 4, 5, 6)) if m], "wheel": sorted({*purpose(10), *(["pitch"] if p["modWheelVibrato"] else [])}), "velocity": purpose(8),
        "effects": len(order), "effect_order": order, "mono": p["voiceMode"] > 0, "values": {**({"Unison voices": max(voices)} if (voices := [p[o + "Unison"] for o in oscillators if p[o + "Unison"] > 1]) else {}),
                   **{f"Amp {k}, s": p[k] for k in ("attack", "decay", "release")}},
    }


# ---- What was learned

def weight(intact, again, off, span):
    """How much a technique matters: the change in every measurement without it, in widths of the category's range and
    whatever its direction, next to the change between two renders of the same sound. Silence counts as a whole width."""
    change = lambda a, b: {k: max(-1, min(1, (b["values"][k] - a["values"][k]) / max(high - low, 1e-3))) for k, (low, high) in span.items() if k in a["values"] and k in b["values"]}
    size = lambda moved: statistics.mean(map(abs, moved.values()))
    middle = lambda values: statistics.median(values) if values else None
    heard = [n for n, row in off.items() if row["status"] == "measured"]
    silenced = sum(row["status"] == "silent" for row in off.values())
    moved = [change(intact[n], off[n]) for n in heard]
    steady = lambda values: round(statistics.median(values), 2) if abs(sum(np.sign(values))) >= .6 * len(values) else 0  # 0: no common direction
    return {"presets": len(heard) + silenced, "silenced": silenced, "failed": len(off) - len(heard) - silenced,
            "impact": middle([size(m) for m in moved] + [1] * silenced),
            "own": middle([size(change(intact[n], again[n])) for n in off if n in again and again[n]["status"] == "measured"]),
            "change_db": middle([measure.band_distance(np.array(intact[n]["bands"]), np.array(off[n]["bands"])) for n in heard]),
            "moves": sorted(((k, round(statistics.median(abs(m[k]) for m in moved), 2), steady([m[k] for m in moved])) for k in (moved[0] if moved else {}) if statistics.median(abs(m[k]) for m in moved) >= .05), key=lambda m: -m[1])[:4]}


def users(techniques, technique, first, count):
    """Presets that use a technique: those chosen for listening, then others in an order that does not change."""
    others = sorted(techniques, key=lambda n: hashlib.sha256(f"{technique}/{n}".encode()).digest())
    return [n for n in dict.fromkeys([*first, *others]) if technique in techniques[n]][:count]


def share(rows, test):
    return f"{100 * sum(map(bool, map(test, rows))) / len(rows):.0f}%"


def construction(rows):
    """Lines of (what, value) that describe how a set of presets is built."""
    middle = lambda key: statistics.median(r[key] for r in rows if key in r)
    common = lambda lists, n=6: ", ".join(f"{k} {100 * v / len(rows):.0f}%" for k, v in Counter(x for items in lists for x in set(items)).most_common(n)) or "none"
    places = {}
    for r in rows:
        for i, name in enumerate(r["effect_order"]):
            places.setdefault(name, []).append(i / max(1, len(r["effect_order"]) - 1))
    order = sorted((k for k, v in places.items() if len(v) >= len(rows) * .2), key=lambda k: statistics.mean(places[k]))
    return [("Layers", f"{middle('layers'):g}"), ("Engines", common(r["engines"] for r in rows)), ("Unison", share(rows, lambda r: r["unison"] > 1)),
            ("Random phase", share(rows, lambda r: r["random_phase"])), ("Warp or FM", share(rows, lambda r: r["warp"])), ("Warp modes", common((r["warp"] for r in rows), 5)),
            ("Filters on", f"{middle('filters'):g}"), ("Filter types", common((r.get("filter_types", []) for r in rows), 6)), ("Modulation routes", f"{middle('routes'):g}"),
            *((f"Routes from {kind}", f"{middle('routes_' + kind):g}, in {share(rows, lambda r: r['routes_' + kind])}") for kind in ("envelope", "lfo", "velocity", "note", "random", "macro")),
            ("Envelopes and LFOs used", f"{middle('envelopes'):g} and {middle('lfos'):g}"), ("Macros used", f"{statistics.median(len(r['macros']) for r in rows):g}"),
            ("Uses changed by one macro", f"{statistics.median([len(m) for r in rows for m in r['macros']] or [0]):g}"), ("Macros change", common((x for m in r["macros"] for x in m) for r in rows)),
            ("Mod wheel changes", common(r["wheel"] for r in rows)), ("Velocity changes", common(r["velocity"] for r in rows)),
            ("Effects on", f"{middle('effects'):g}"), ("Effects", common((r["effect_order"] for r in rows), 10)), ("Usual order", " > ".join(order)),
            ("Mono", share(rows, lambda r: r["mono"]))]


def value_lines(rows):
    """Typical settings: the middle half of the presets that set the value themselves."""
    lines = []
    for label in dict.fromkeys(k for r in rows for k in r["values"]):
        found = [r["values"][label] for r in rows if label in r["values"]]
        if len(found) >= 5:
            low, middle, high = np.percentile(found, (25, 50, 75))
            lines.append(f"| {label} | {middle:.3g} | {low:.3g} to {high:.3g} | {len(found)} |")
    return lines


def route_lines(rows, count=12):
    amounts = {}
    for i, r in enumerate(rows):
        for kind, purpose, amount in r["pairs"]:
            amounts.setdefault((kind, purpose), {}).setdefault(i, []).append(amount)
    common = sorted(amounts.items(), key=lambda a: -len(a[1]))[:count]
    return [f"| {kind} to {purpose} | {100 * len(by) / len(rows):.0f}% | {statistics.median(x for v in by.values() for x in v):.0f} |" for (kind, purpose), by in common]


def choose(good):
    """The references for listening, and those for the final check."""
    known = []
    for category in FOLDERS:
        for final, count in ((False, LISTENED), (True, FINAL)):
            names = varied({r["preset"]: r["values"] for r in good if r["category"] == category and r["reserved"] == final}, count)
            known += [{"name": n, "category": category, "reserved": final} for n in sorted(names)]
    return known


def weigh(presets, found, references, folder, workers):
    """{category: {technique: weight}}, on at least ten presets that use the technique where there are as many."""
    short, paths = ("notes", "phrase"), {(p.category, p.name): p for p in presets}
    techniques = {(r["category"], r["preset"]): {t for t in serum.TECHNIQUES if serum.without(serum.read(paths[r["category"], r["preset"]].path)[1], t) is not None}
                  for r in found if r["status"] == "measured" and not r["reserved"]}
    picked = {t: [n for c in FOLDERS for n in users({k: v for k, v in techniques.items() if k[0] == c}, t, [(r["category"], r["name"]) for r in references if r["category"] == c and not r["reserved"]], LISTENED)]
              for t in serum.TECHNIQUES}
    index = lambda rows: {(r["category"], r["preset"]): r for r in rows}
    again = index(measured([paths[n] for n in sorted({n for names in picked.values() for n in names})], folder, what=short, workers=workers, again=" again"))
    intact, weights = index(found), {c: {} for c in FOLDERS}
    for t, names in picked.items():
        off = index(measured([paths[n] for n in names], folder, t, short, workers))
        for c in FOLDERS:
            own = {n: r for n, r in off.items() if n[0] == c}
            if own:
                weights[c][t] = weight(intact, again, own, ranges(found, c))
    return weights


def run(work, workers=10):
    folder, presets = work / "study", factory()
    if not presets:
        raise SystemExit(f"no Serum 2 factory presets in {serum.FACTORY}")
    held = reserved([(p.category, p.name) for p in presets])
    found = [{**r, "reserved": (r["category"], r["preset"]) in held} for r in measured(presets, folder, workers=workers)]
    bench.write_json(folder / "presets.json", found)
    good = [r for r in found if r["status"] == "measured"]
    references = choose(good)
    bench.write_json(bench.REFERENCES, references)
    weights = weigh(presets, found, references, folder, workers)
    bench.write_json(folder / "weights.json", weights)

    ours = [{"category": e["category"].title(), **borato_traits(e["state"])} for e in bench.export(work / "states/borato")]
    left_out = Counter(r["status"] for r in found if r["status"] != "measured")
    lines = ["# How Serum's factory presets are built", "", f"{len(found)} presets read. Left out: {', '.join(f'{n} {k}' for k, n in left_out.items()) or 'none'}. The held-back third is not in these numbers.", "",
             *(f"- {r['category']} / {r['preset']}: {r['error']}" for r in found if r["status"] != "measured"), ""]
    for category in FOLDERS:
        theirs = [r["traits"] for r in good if r["category"] == category and not r["reserved"]]
        mine = [r for r in ours if r["category"] == category]
        lines += [f"## {category}", "", f"| | Serum, {len(theirs)} presets | Borato, {len(mine)} presets |", "|---|---|---|"]
        lines += [f"| {name} | {a} | {b} |" for (name, a), (_, b) in zip(construction(theirs), construction(mine))]
        lines += ["", "Impact is the mean change of all measurements, in widths of the category's range.", "",
                  "| Without | Presets | Failed | Impact | Same sound twice | Spectrum, dB | Falls silent | What moves most (size, usual direction) |", "|---|---:|---:|---:|---:|---:|---:|---|"]
        for t, w in sorted(weights[category].items(), key=lambda x: -(x[1]["impact"] or 0)):
            number = lambda key, digits=2: "-" if w[key] is None else f"{w[key]:.{digits}f}"
            lines += [f"| {t} | {w['presets']} | {w['failed']} | {number('impact')} | {number('own')} | {number('change_db', 1)} | {w['silenced']} | "
                      + ", ".join(f"{k} {size:.2f}{' up' if way > 0 else ' down' if way < 0 else ''}" for k, size, way in w["moves"]) + " |"]
        for title, rows_of in (("Serum", theirs), ("Borato", mine)):
            lines += ["", f"| {title}: route | Presets | Usual amount, % |", "|---|---:|---:|", *route_lines(rows_of)]
        lines += ["", "| Serum: setting | Median | Middle half | Presets that set it |", "|---|---:|---:|---:|", *value_lines(theirs), ""]
    (folder / "study.md").write_text("\n".join(lines), encoding="utf-8")
    print(folder / "study.md")
