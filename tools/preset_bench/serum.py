"""Reads Serum 2 presets: turns a preset file into a state the plugin accepts, and tells how the sound is built.

A file and a state share one container: a JSON header, then CBOR compressed with zstd. Serum 2 only loads the
second, and says nothing when a table or sample is missing, so `lost` compares what it kept with what was sent.
"""
import copy, hashlib, json, re, struct
from pathlib import Path

try:
    import cbor2, zstandard
except ImportError:  # only reading Serum's presets needs them
    cbor2 = zstandard = None

MAGIC = b"XferJson\0"
FACTORY = Path.home() / "Documents/Xfer/Serum 2 Presets/Presets/Factory"
DEFAULT_VOLUME = .5623  # of an oscillator; measured, as are the numbers of the modulation sources
SOURCES = {"wheel": {1}, "envelope": {2, 3, 4, 5}, "lfo": set(range(6, 16)), "velocity": {16}, "note": {17}, "aftertouch": {18},
           "random": {21, 22, 23, 24, 58, 59}, "macro": set(range(25, 33)), "bend": {33}}
EFFECTS = {"distortion": {"Distortion"}, "eq and compressor": {"EQ", "Comp"}, "space": {"Reverb", "Delay", "Conv"}, "chorus": {"Chorus", "HyperD", "Phaser", "Flanger"}}
TECHNIQUES = ["layers", "unison", "warp", "filter", "envelopes", "lfos", "macros", "expression", *EFFECTS]


# ---- Files

def unpack(data):
    """(header, contents) of a preset file or of a state."""
    if not data.startswith(MAGIC):
        raise ValueError("not a Serum 2 preset or state")
    start = len(MAGIC) + 8
    end = start + struct.unpack_from("<Q", data, len(MAGIC))[0]
    return json.loads(data[start:end]), cbor2.loads(zstandard.ZstdDecompressor().decompressobj().decompress(data[end + 8:]))


def pack(header, contents):
    raw = cbor2.dumps(contents)
    body = zstandard.ZstdCompressor().compress(raw)
    head = json.dumps({**header, "hash": hashlib.md5(body).hexdigest()}, separators=(",", ":")).encode()
    return MAGIC + struct.pack("<Q", len(head)) + head + struct.pack("<II", len(raw), 2) + body


def read(path):
    return unpack(Path(path).read_bytes())


def state(path, technique=None):
    """The preset as a plugin state, optionally with one technique switched off; None if it does not use it."""
    header, contents = read(path)
    if technique:
        contents = without(contents, technique)
        if contents is None:
            return None
    return pack({"component": "processor", **{k: header[k] for k in ("product", "productVersion", "url", "vendor", "version")}}, {**contents, "component": "processor"})


# ---- What the plugin did not keep

# Names, editor positions and a running phase do not sound. Serum 2.0.21 itself has no CurveOut any more: it drops it
# from every preset that has one. It also renumbers destinations, which it still names.
SILENT = re.compile(r"(^|/)(name|\w+DisplayName|displayName|tuningName)$|kUIParam|^MidiClip\d+/|ArpClip\d+/(grid|display|laneTabs)|lfophasor$|destModuleParamID$"
                    r"|kParamCurveOut$|kParamUseUltraOnRender$|numChannels$|sampleRate$")
CONVERTED = ("FXDistortion/plainParams/kParamFreq", .9357)  # older versions ran to a higher top frequency
DEFAULTS = {"kParamPolyCount": 8, "kParamDecay": 40}  # written in the files, left out of a state


def flat(value, path=""):
    if isinstance(value, (dict, list)):
        for k, v in value.items() if isinstance(value, dict) else enumerate(value):
            yield from flat(v, f"{path}/{k}" if path else str(k))
    else:
        yield path, value


def lost(sent, loaded):
    """Paths of the values that affect the sound and that the plugin dropped or changed."""
    kept, found = dict(flat(loaded)), []
    for path, value in flat({k: v for k, v in sent.items() if re.search(r"\d$", k)}):  # the sound is in the numbered modules; the others belong to the editor
        if value == "default" or SILENT.search(path) or "/files/" in path:
            continue
        other = kept.get(path)
        number = isinstance(value, (int, float)) and isinstance(other, (int, float))
        close = number and abs(value - other) <= 1e-4 * max(1, abs(value)) or number and path.endswith(CONVERTED[0]) and abs(value * CONVERTED[1] - other) < 1e-3
        if not (close or value == other or (other is None and DEFAULTS.get(path.split("/")[-1]) == value)):
            found.append(path)
    for oscillator in (k for k in sent if k.startswith("Oscillator")):
        count = lambda d: sum("numFrames" in f for f in (d.get(oscillator, {}).get("MultiSampleOsc0", {}).get("files") or {}).values())
        if count(loaded) < count(sent):
            found.append(f"{oscillator}/MultiSampleOsc0/files: {count(loaded)} of {count(sent)} samples")
    return found


# ---- How a sound is built

def parameters(module):
    values = (module or {}).get("plainParams")
    return values if isinstance(values, dict) else {}


def numbered(data, kind):
    return [data[k] for k in sorted((k for k in data if re.fullmatch(kind + r"\d+", k)), key=lambda k: int(k[len(kind):]))]


def layers(data):
    """{number: oscillator} of those that are on. The fourth is noise and the fifth sub."""
    return {i: o for i, o in enumerate(numbered(data, "Oscillator")) if parameters(o).get("kParamEnable", i == 0)}


def engine(oscillator, number=0):
    if number > 2:
        return ("Noise", "Sub")[number - 3]
    return {"kOsc_MultiSample": "Multisample"}.get(parameters(oscillator).get("kParamType"), parameters(oscillator).get("kParamType", "kOsc_Wavetable")[5:])


def warps(oscillator):
    return [(module, key) for name, module in oscillator.items() if re.fullmatch(r"\w+Osc0", name) and name.startswith({"Wavetable": "WT", "Multisample": "Multi"}.get(engine(oscillator), engine(oscillator)))
            for key in ("kParamWarpMenu", "kParamWarpMenu2") if key in parameters(module)]


def effects(data):
    """(name, module) of the effects that are on, in signal order."""
    return [(name[2:], module) for rack in numbered(data, "FXRack") for entry in rack.get("FX") or [] for name, module in entry.items()
            if name.startswith("FX") and parameters(module).get("kParamEnable", 1)]


def routes(data):
    return [m for m in numbered(data, "ModSlot") if m.get("source") and parameters(m).get("kParamAmount") and not parameters(m).get("kParamBypass")]


def uses(route, kind):
    return bool(SOURCES[kind] & set(route["source"]))


def purpose(route):
    """What a route changes, in musical terms."""
    module, name = route["destModuleTypeString"], route["destModuleParamName"]
    for answer, pattern in {"pitch": r"Fine|Pit|Tuning|Octave", "space": r"^FX(Reverb|Delay|Conv)", "chorus": r"^FX(Chorus|HyperD|Phaser|Flanger)", "drive": r"^FXDist|Filter/kParamDrive",
                            "filter": r"Filter", "movement": r"^(LFO|Env|Arp)", "timbre": r"Warp|TablePos|Osc/|Detune|Unison|Scan|Start", "level": r"Volume|Level|Amp|Pan|Bus"}.items():
        if re.search(pattern, f"{module}/{name}"):
            return answer
    return "other"


VALUES = [("EQ", "kParamFreq1", "EQ low, Hz"), ("EQ", "kParamGain1", "EQ low, dB"), ("EQ", "kParamFreq2", "EQ high, Hz"), ("EQ", "kParamGain2", "EQ high, dB"),
          ("Comp", "kParamRatio", "Compressor ratio"), ("Comp", "kParamAttack", "Compressor attack, ms"), ("Comp", "kParamRelease", "Compressor release, ms"),
          ("Reverb", "kParamPreDelay", "Reverb pre-delay, s"), ("Delay", "kParamFeedback", "Delay feedback, %"), ("Distortion", "kParamDrive", "Distortion drive, %")]


def traits(data):
    on, used, active = layers(data), routes(data), effects(data)
    pairs = [[kind, purpose(r), abs(parameters(r)["kParamAmount"])] for r in used for kind in SOURCES if uses(r, kind)]
    macros = [sorted({purpose(r) for r in used if number in r["source"]}) for number in sorted(SOURCES["macro"])]
    amp, shared = parameters(data.get("Env0")), parameters(data.get("Global0"))
    return {
        "layers": len(on), "engines": sorted({engine(o, i) for i, o in on.items()}), "unison": int(max((parameters(o).get("kParamUnison", 1) for o in on.values()), default=1)),
        "random_phase": any(parameters(o.get("WTOsc0")).get("kParamRandomPhase", 100) > 0 for i, o in on.items() if engine(o, i) == "Wavetable"),
        "warp": [parameters(m)[k][1:] for o in on.values() for m, k in warps(o)],
        "filters": sum(bool(parameters(f).get("kParamEnable")) for f in numbered(data, "VoiceFilter")),
        "filter_types": [parameters(f).get("kParamType", "default") for f in numbered(data, "VoiceFilter") if parameters(f).get("kParamEnable")],
        "pairs": pairs, "routes": len(used), **{f"routes_{kind}": sum(uses(r, kind) for r in used) for kind in SOURCES},
        "envelopes": len({s for r in used for s in r["source"]} & SOURCES["envelope"]), "lfos": len({s for r in used for s in r["source"]} & SOURCES["lfo"]),
        "macros": [m for m in macros if m], "wheel": sorted({purpose(r) for r in used if uses(r, "wheel")}),
        "velocity": sorted({purpose(r) for r in used if uses(r, "velocity")}),
        "effects": len(active), "effect_order": [name for name, _ in active], "mono": bool(shared.get("kParamMonoToggle")),
        "values": {**({"Unison voices": max(voices)} if (voices := [parameters(o)["kParamUnison"] for o in on.values() if parameters(o).get("kParamUnison", 1) > 1]) else {}),
                   **{f"Amp {k.lower()}, s": amp[f"kParam{k}"] for k in ("Attack", "Decay", "Release") if f"kParam{k}" in amp},
                   **{label: parameters(m)[key] for name, m in active for effect, key, label in VALUES if name == effect and key in parameters(m)}},
    }


def without(data, technique):
    """A copy with one technique switched off, or None if the sound does not use it."""
    data = copy.deepcopy(data)

    def change(module, **values):
        # None leaves the value out, which is how Serum writes its default: one written out would look lost after loading.
        module["plainParams"] = {k: v for k, v in {**parameters(module), **values}.items() if v is not None}

    def remove(found):
        for r in found:
            r.clear()
            r["plainParams"] = "default"
        return found

    if technique == "layers":
        # Silent rather than off, so that oscillators which modulate the one that stays go on doing so.
        on, macros = layers(data), numbered(data, "Macro")

        def volume_routes(number):
            return [r for r in routes(data) if (r["destModuleTypeString"], r["destModuleParamName"], r["destModuleID"]) == ("Oscillator", "kParamVolume", number)]

        def volume(number):
            scale = lambda s: parameters(macros[s - 25]).get("kParamValue", 0) / 100 if s in SOURCES["macro"] else 1
            return parameters(on[number]).get("kParamVolume", DEFAULT_VOLUME) + sum(
                parameters(r)["kParamAmount"] / 100 * scale(r["source"][0]) * scale(r["source"][1]) for r in volume_routes(number))

        used = sorted(on, key=volume)[:-1]
        for number in used:
            change(on[number], kParamVolume=0.0)
            remove(volume_routes(number))
    elif technique == "unison":
        used = [o for o in layers(data).values() if parameters(o).get("kParamUnison", 1) > 1]
        for o in used:
            change(o, kParamUnison=None)
    elif technique == "warp":
        used = [w for o in layers(data).values() for w in warps(o)]
        for module, key in used:
            del module["plainParams"][key]
    elif technique == "filter":
        used = [f for f in numbered(data, "VoiceFilter") if parameters(f).get("kParamEnable")]
        for f in used:
            change(f, kParamEnable=None)
    elif technique in EFFECTS:
        used = [module for name, module in effects(data) if name in EFFECTS[technique]]
        for module in used:
            change(module, kParamEnable=0.0)
    else:
        kinds = {"envelopes": ["envelope"], "lfos": ["lfo"], "macros": ["macro"], "expression": ["velocity", "note", "random"]}[technique]
        used = remove([r for r in routes(data) if any(uses(r, k) for k in kinds)])
    return data if used else None
