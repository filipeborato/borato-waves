"""Plays factory presets and captured references through their VST3s, and compares the results.

See README.md. Everything it writes stays under --work, which Git ignores.
"""
import argparse, hashlib, json, os, struct, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

import listen, measure
from performances import RANGE, performances

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / ".scratch/preset-quality/bench"
REFERENCES = Path(__file__).with_name("references.json")  # names and categories only
SUFFIX = ".exe" if os.name == "nt" else ""
TOOLS = ROOT / "build"
HOST = TOOLS / f"preset_bench_host_artefacts/Release/preset_bench_host{SUFFIX}"
EXPORT = TOOLS / f"preset_bench_export_artefacts/Release/preset_bench_export{SUFFIX}"
VST3 = Path(os.environ.get("COMMONPROGRAMFILES", "/usr/lib")) / "VST3"
PLUGINS = {"borato": TOOLS / "BoratoWave_artefacts/Release/VST3/Borato Waves.vst3", "serum": VST3 / "Serum2.vst3"}
TARGET_LUFS = -23.0
SETTINGS = {"rate": 48000, "block": 256, "bpm": 120, "settle": 2, "tail": 12}


@dataclass(frozen=True)
class Job:
    take: str        # where the renders go: "borato", "serum" or a name given to a version
    category: str
    preset: str
    plugin: Path
    state: Path | None


# ---- Files

def read_wav(path):
    data, position, rate, channels, bits = Path(path).read_bytes(), 12, 0, 0, 0
    while position + 8 <= len(data):
        name, size = struct.unpack_from("<4sI", data, position)
        if name == b"fmt ":
            _, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", data, position + 8)
        elif name == b"data":
            kind, scale = {32: ("<f4", 1), 16: ("<i2", 32768)}[bits]
            samples = np.frombuffer(data, kind, min(size, len(data) - position - 8) // (bits // 8), position + 8)
            return samples.reshape(-1, channels).astype(float) / scale, rate
        position += 8 + size + size % 2
    raise ValueError(f"no audio in {path}")


def wav_bytes(audio, rate, bits=32):
    body = audio.astype("<f4").tobytes() if bits == 32 else np.round(np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
    size = bits // 8
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(body), b"WAVE", b"fmt ", 16, 3 if bits == 32 else 1, 2, rate,
                       rate * 2 * size, 2 * size, bits, b"data", len(body)) + body


def write_wav(path, audio, rate):
    Path(path).write_bytes(wav_bytes(audio, rate))


def write_json(path, value):
    """Whole or not at all: an interrupted run must not leave half a file."""
    part = path.with_suffix(".part")
    part.write_text(json.dumps(value, indent=1, ensure_ascii=False), encoding="utf-8")
    part.replace(path)


def read_log(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def sha256(path):
    """Of a file, or of everything in a plugin bundle."""
    path, digest = Path(path), hashlib.sha256()
    for file in sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]:
        digest.update(file.read_bytes())
    return digest.hexdigest()


# ---- Rendering

def run_host(host, mode, plugin, state, events, out, settings, timeout):
    command = [*(host or [str(HOST)]), mode, f"--plugin={plugin}", f"--events={events}", f"--out={out}", *(f"--{k}={v}" for k, v in settings.items())]
    if state:
        command.append(f"--state={state}")
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {}, f"timed out after {timeout} s"
    except OSError as e:
        return {}, f"could not start the host: {e}"
    if done.returncode:
        return {}, f"host exited with {done.returncode}: {done.stderr.strip()[-300:]}"
    try:
        return json.loads(done.stdout.strip().splitlines()[-1]), None  # plugins may print lines of their own
    except (ValueError, IndexError):
        return {}, "the host did not report what it loaded"


def render(jobs, renders, host=None, timeout=180, only=None, settings=None, workers=4):
    """Renders each job's performances in processes of their own. Returns one record per performance; failures are
    recorded and the rest goes on. Renders that are already up to date are kept."""
    settings = {**SETTINGS, **(settings or {})}
    hashes = {p: sha256(p) for p in {j.plugin for j in jobs}}
    host_hash = sha256(HOST) if host is None else "test"

    def one(job, name, performance):
        folder = renders / job.take / job.category / job.preset
        folder.mkdir(parents=True, exist_ok=True)
        wav, log = folder / f"{name}.wav", folder / f"{name}.json"
        record = {"take": job.take, "category": job.category, "preset": job.preset, "performance": name, **settings,
                  "plugin_sha256": hashes[job.plugin], "state_sha256": sha256(job.state) if job.state else None,
                  "events_sha256": hashlib.sha256(performance["events"].encode()).hexdigest(), "host_sha256": host_hash}
        old = read_log(log)
        if old and wav.exists() and not old["error"] and all(old.get(k) == v for k, v in record.items()):
            return old
        for stale in (wav, log, folder / f"{name}.matched.wav"):
            stale.unlink(missing_ok=True)
        events = folder / f"{name}.txt"
        events.write_text(performance["events"], encoding="utf-8")
        loaded, error = run_host(host, "render", job.plugin, job.state, events, wav, settings, timeout)
        try:
            audio, rate = read_wav(wav) if not error else (None, 0)
        except (OSError, ValueError, KeyError, struct.error) as e:
            error = f"unreadable output: {e}"
        if not error:
            loud = measure.loudness(audio, rate)
            if loud < -70:
                error = "silent: the preset may need a longer --settle"
            else:
                write_wav(folder / f"{name}.matched.wav", measure.matched(audio, rate, TARGET_LUFS), rate)
            record.update(loaded, loudness_lufs=loud, peak=float(np.abs(audio).max()))
        record.update(error=error, marks=performance["marks"])
        write_json(log, record)
        return record

    def refusal(job, record):
        """A plugin that rejects a state says nothing and keeps its opening sound."""
        opening = openings.get((job.plugin, job.category))
        if record["error"] or not opening:
            return None
        if opening["error"]:
            return f"could not check for a refused state: the opening sound failed, {opening['error']}"
        folder = renders / job.take / job.category / job.preset
        a, _ = read_wav(folder / "notes.wav")
        b, _ = read_wav(renders / opening["take"] / job.category / opening["preset"] / "notes.wav")
        size = min(len(a), len(b))
        if measure.distance(a[:size], b[:size], settings["rate"]) < .1 and abs(measure.loudness(a, settings["rate"]) - measure.loudness(b, settings["rate"])) < .1:
            return "sounds like the plugin's opening sound: the state was probably refused"
        return None

    with ThreadPoolExecutor(workers) as pool:
        plans = {j: {k: v for k, v in performances(j.category, macros=j.plugin != PLUGINS["serum"]).items() if not only or k in only} for j in jobs}
        pairs = {(j.plugin, j.category) for j, plan in plans.items() if j.state and "notes" in plan}
        openings = {pair: pool.submit(one, Job("opening " + pair[0].stem, pair[1], "opening", pair[0], None), "notes", performances(pair[1])["notes"]) for pair in pairs}
        openings = {pair: future.result() for pair, future in openings.items()}
        running = [(j, name, pool.submit(one, j, name, p)) for j, plan in plans.items() for name, p in plan.items()]
        records = []
        for job, name, future in running:
            records.append(future.result())
            if len(running) > 20 and len(records) % 20 == 0:
                print(f"{len(records)}/{len(running)}", flush=True)
    for (job, name, _), notes in list(zip(running, records)):
        if name == "notes" and (error := refusal(job, notes)):
            for (other, part, _), record in zip(running, records):
                if other == job:  # none of its performances is the preset
                    record["error"] = record["error"] or error
                    write_json(renders / job.take / job.category / job.preset / f"{part}.json", record)
    return records


def export(directory):
    """Writes the state of every factory preset of the current build and returns the index."""
    subprocess.run([str(EXPORT), str(directory)], check=True)
    return [{**e, "state": Path(directory) / e["file"]} for e in json.loads((Path(directory) / "index.json").read_text(encoding="utf-8"))]


def borato_jobs(states, take="borato", names=None, categories=None):
    title = lambda c: "SFX" if c == "SFX" else c.title()
    return [Job(take, title(e["category"]), e["name"].replace("/", "-"), PLUGINS["borato"], e["state"]) for e in states
            if e["category"] != "INIT" and (not names or e["name"] in names) and (not categories or title(e["category"]) in categories)]


def references(work):
    return [{**r, "state": work / "states/serum" / r["category"] / f"{r['name']}.state"} for r in
            (json.loads(REFERENCES.read_text(encoding="utf-8")) if REFERENCES.exists() else [])]


def held_back(work):
    return {(r["category"], r["name"]) for r in references(work) if r["reserved"]}


# ---- Capturing a reference

def with_reference(known, name, category):
    """Adds a reference. A third of each category waits for the final check, and stays so when captured again."""
    if any((r["name"], r["category"]) == (name, category) for r in known):
        return known
    count = sum(r["category"] == category for r in known)
    return sorted([*known, {"name": name, "category": category, "reserved": count % 3 == 1}], key=lambda r: (r["category"], r["name"]))


def capture(work, name, category):
    """Opens Serum's editor, keeps the chosen preset's state, and accepts it only if a fresh process sounds the same."""
    folder = work / "capture"
    folder.mkdir(parents=True, exist_ok=True)
    state, events, heard = folder / "new.state", folder / "notes.txt", folder / "heard.wav"
    state.unlink(missing_ok=True)
    events.write_text(performances(category)["notes"]["events"], encoding="utf-8")
    print(f"Choose the preset in Serum and press 'Keep this preset'. It will be stored as {category} / {name}.")
    _, error = run_host(None, "capture", PLUGINS["serum"], state, events, heard, SETTINGS, None)
    if error:
        return error
    checks = [render([Job(f"check {i}", category, name, PLUGINS["serum"], state)], folder, only=["notes"])[0] for i in (1, 2)]
    for record in checks:
        if record["error"]:
            return record["error"]
    original, rate = read_wav(heard)
    first, second = (read_wav(folder / f"check {i}" / category / name / "notes.wav")[0] for i in (1, 2))
    own, moved = measure.distance(first, second, rate), measure.distance(original, first, rate)
    # Fresh processes can match exactly while free LFOs had already moved on in the editor, hence the 1 dB.
    if moved > max(1.0, 2 * own):
        return f"the restored sound differs by {moved:.1f} dB, while two renders of it differ by {own:.1f} dB"
    target = work / "states/serum" / category / f"{name}.state"
    target.parent.mkdir(parents=True, exist_ok=True)
    state.replace(target)
    write_json(REFERENCES, with_reference([{k: r[k] for k in ("name", "category", "reserved")} for r in references(work)], name, category))
    print(f"Kept. The restored sound differs by {moved:.2f} dB; two renders of it differ by {own:.2f} dB.")
    return None


# ---- Report

def load_presets(renders, take, categories=None):
    """{(category, preset): (audio, marks, rate, state)} of the complete renders of a take."""
    found = {}
    for folder in sorted((renders / take).glob("*/*")):
        if categories and folder.parent.name not in categories:
            continue
        logs = [json.loads(f.read_text(encoding="utf-8")) for f in folder.glob("*.json")]
        names = {r["performance"] for r in logs if not r["error"]}
        if any(r["error"] for r in logs) or not {"notes", "phrase", "repeat"} <= names:
            print(f"left out, incomplete or failed: {take} / {folder.parent.name} / {folder.name}")
            continue
        audio = {r["performance"]: read_wav(folder / f"{r['performance']}.wav")[0] for r in logs}
        found[folder.parent.name, folder.name] = audio, {r["performance"]: r["marks"] for r in logs}, logs[0]["rate"], logs[0]["state_sha256"]
    return found


def report(work, take, reference, categories=None, final=False):
    renders = work / "renders"
    presets = load_presets(renders, take, categories)
    if not presets:
        sys.exit(f"nothing rendered for '{take}'")
    reserved = held_back(work)
    measured = {key: measure.measure(*value[:3]) for key, value in presets.items()}
    ranges, counts = {}, {}
    for category in sorted({c for c, _ in presets}):
        values = [measure.measure(*v[:3]) for key, v in load_presets(renders, reference, [category]).items() if (key in reserved) == final]
        ranges[category], counts[category] = measure.expected(values, 3 if final else 5), len(values)
    near, rate = {}, next(iter(presets.values()))[2]
    for category in ranges:  # a phrase is only comparable within its category
        near.update({(category, a): b for a, b in measure.nearest({p: v[0]["phrase"] for (c, p), v in presets.items() if c == category}, rate).items()})

    lines = [f"# {take}, against {reference}", "", "Values outside the references' 10th to 90th percentile are a diagnosis, not a verdict.", ""]
    for category, span in ranges.items():
        lines += [f"## {category}", "", f"{counts[category]} references." + ("" if span else f" At least {3 if final else 5} are needed for a range."), ""]
        for (c, preset), values in measured.items():
            if c != category:
                continue
            other, gap = near[c, preset]
            lines += [f"### {preset}", "", f"Most similar preset: {other} ({gap:.1f} dB)." if other else "", ""]
            away = measure.outside(values, span)
            if away:
                lines += ["| Measurement | Value | References | |", "|---|---:|---:|---|"]
                lines += [f"| {f['metric']} | {f['value']:.2f} | {f['low']:.2f} to {f['high']:.2f} | {f['side']} |" for f in away] + [""]
            shown = {f["metric"] for f in away}
            lines += ["Within or without a range: " + ", ".join(f"{k} {v:.2f}" for k, v in values.items() if k not in shown) + ".", ""]
    folder = work / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{take}.md").write_text("\n".join(lines), encoding="utf-8")
    (folder / f"{take}.json").write_text(json.dumps([{"take": take, "category": c, "preset": p, "state": presets[c, p][3], "values": v} for (c, p), v in measured.items()], indent=1), encoding="utf-8")
    print(folder / f"{take}.md")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work", type=Path, default=WORK)
    commands = parser.add_subparsers(dest="command", required=True)
    category = {"choices": list(RANGE), "metavar": "CATEGORY"}
    c = commands.add_parser("render", help="render the factory bank or the captured references")
    c.add_argument("what", choices=list(PLUGINS))
    c.add_argument("--name", action="append")
    c.add_argument("--category", action="append", **category)
    c.add_argument("--take", help="keep this version of the bank under its own name")
    c.add_argument("--workers", type=int, default=4)
    c.add_argument("--timeout", type=float, default=180)
    for key, value in SETTINGS.items():
        c.add_argument(f"--{key}", type=type(value), default=value)
    c = commands.add_parser("capture", help="keep a Serum preset as a reference")
    c.add_argument("name")
    c.add_argument("--category", required=True, **category)
    c = commands.add_parser("report", help="measure a take against the references")
    c.add_argument("take", nargs="?", default="borato")
    c.add_argument("--against", default="serum")
    c.add_argument("--category", action="append", **category)
    c.add_argument("--final", action="store_true", help="use the references held back for the final check")
    c = commands.add_parser("listen", help="blind listening in the browser")
    c.add_argument("--take", action="append", help="default: borato and serum")
    c.add_argument("--category", action="append", **category)
    c.add_argument("--name", action="append")
    c.add_argument("--performance", default="phrase")
    c.add_argument("--final", action="store_true", help="include the references held back for the final check")
    c.add_argument("--resume", type=Path)
    commands.add_parser("results", help="scores by preset and session, and which measurements follow them")
    a = parser.parse_args()
    a.work = a.work.resolve()

    if a.command == "render":
        if a.what == "borato":
            jobs = borato_jobs(export(a.work / "states/borato"), a.take or "borato", a.name, a.category)
        else:
            jobs = [Job(a.take or "serum", r["category"], r["name"], PLUGINS["serum"], r["state"]) for r in references(a.work)
                    if (not a.name or r["name"] in a.name) and (not a.category or r["category"] in a.category)]
        if not jobs:
            sys.exit("no preset matches")
        records = render(jobs, a.work / "renders", timeout=a.timeout, workers=a.workers, settings={k: getattr(a, k) for k in SETTINGS})
        failed = [r for r in records if r["error"]]
        for r in records:
            if r.get("truncated"):
                print(f"still sounding when cut, use a longer --tail: {r['category']} / {r['preset']} / {r['performance']}")
        for r in failed:
            print(f"FAILED {r['category']} / {r['preset']} / {r['performance']}: {r['error']}")
        print(f"{len(jobs)} presets, {len(failed)} failed renders")
        sys.exit(bool(failed))
    if a.command == "capture":
        if set(a.name) & set('<>:"/\\|?*'):
            sys.exit('the name cannot contain < > : " / \\ | ? *')
        error = capture(a.work, a.name, a.category)
        sys.exit(f"Not kept: {error}" if error else 0)
    if a.command == "report":
        report(a.work, a.take, a.against, a.category, a.final)
    if a.command == "listen":
        listen.start(a.work, a.take or ["borato", "serum"], a.category, a.name, a.performance, a.resume, () if a.final else held_back(a.work))
    if a.command == "results":
        listen.results(a.work)


if __name__ == "__main__":
    main()
