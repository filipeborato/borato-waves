"""Checks for the bench: known signals for every measurement, misbehaving plugins, and the real VST3s when present.

Run: build/bench_venv/Scripts/python tools/preset_bench/test_bench.py
"""
import copy, json, shutil, sys, tempfile, threading, time, urllib.request
from pathlib import Path

import numpy as np

import bench, listen, measure, serum, study
from performances import performances

RATE = 48000
TEMP = Path(tempfile.mkdtemp(prefix="preset_bench_"))


def close(a, b, tolerance):
    assert abs(a - b) <= tolerance, f"{a} is not within {tolerance} of {b}"


def errors(records):
    return [r["error"] for r in records if r["error"]]


def sine(hz, seconds, gain=1.0):
    return gain * np.sin(2 * np.pi * hz * np.arange(int(RATE * seconds)) / RATE)


def stereo(left, right=None):
    return np.stack([left, left if right is None else right], axis=1)


def note(length=1.0, start=0.0, velocity=80, key=69):
    return {"kind": "note", "note": key, "velocity": velocity, "start": start, "end": start + length, "until": start + length}


def test_loudness():
    # ITU-R BS.1770: a full-scale 997 Hz sine in one front channel reads -3.01 LKFS.
    close(measure.loudness(stereo(sine(997, 5), np.zeros(RATE * 5)), RATE), -3.01, .05)
    close(measure.loudness(stereo(sine(997, 5, .1)), RATE), -20.0, .05)
    # Gating: silence after the sound does not lower the result.
    gapped = np.concatenate([sine(997, 5, .1), np.zeros(RATE * 20)])
    close(measure.loudness(stereo(gapped), RATE), -20.0, .2)
    low = sine(997, 5, .02)
    close(measure.loudness(measure.matched(stereo(low), RATE, -23), RATE), -23, .05)


def test_level_and_space():
    values = measure.level(stereo(sine(1000, 2, .5)), RATE)
    close(values["peak_db"], -6.02, .05)
    close(values["crest_db"], 3.01, .05)
    same = measure.space(stereo(sine(1000, 2)), RATE)
    close(same["mono_loss_db"], 0, .01)
    assert same["width_mid_db"] == -60
    close(measure.space(stereo(sine(1000, 2), np.zeros(RATE * 2)), RATE)["mono_loss_db"], -3.01, .05)
    wide_top = measure.space(stereo(sine(100, 2) + sine(5000, 2), sine(100, 2) - sine(5000, 2)), RATE)
    assert wide_top["width_low_db"] < -50 and wide_top["width_high_db"] == 20
    opposite = measure.space(stereo(sine(60, 2), -sine(60, 2)), RATE)
    assert opposite["mono_loss_low_db"] < -50


def test_spectrum_and_articulation():
    close(measure.brightness(stereo(sine(440, 1)), RATE, 440), 0, .05)      # octaves above the fundamental
    close(measure.brightness(stereo(sine(1760, 1)), RATE, 440), 2, .05)
    bands = measure.bands(stereo(sine(120, 2) + sine(4000, 2)), RATE)
    close(bands["low_db"], -3.01, .1)
    close(bands["high_db"], -3.01, .1)
    t = np.arange(RATE) / RATE
    slow = sine(1000, 1) * np.minimum(1, t / .2)                              # 10 to 90 % of a 200 ms ramp is 160 ms
    close(measure.articulation(stereo(slow), RATE, [note()])["attack_ms"], 160, 15)
    falling = sine(1000, 1) * 10 ** (-20 * t / 20)                            # 20 dB over the note
    close(measure.articulation(stereo(falling), RATE, [note()])["sustain_drop_db"], -20, 1)
    ringing = np.concatenate([sine(1000, 1), sine(1000, 2) * 10 ** (-60 * np.arange(RATE * 2) / RATE / 20)])
    close(measure.tail(stereo(ringing), RATE, 1.0), 1.0, .05)                 # 60 dB in one second


def test_movement_expression_and_repetition():
    still = stereo(sine(440, 3) + sine(3000, 3, .5))
    lfo = .5 + .5 * np.sin(2 * np.pi * 1 * np.arange(RATE * 3) / RATE)
    moving = stereo(sine(440, 3) + sine(3000, 3, .5) * lfo)
    assert measure.movement(still, RATE, note(3)) < .2
    assert measure.movement(moving, RATE, note(3)) > 2
    low = stereo(sum(sine(41.2 * h, 3, 1 / h) for h in range(1, 30)))         # a static low E is not moving
    assert measure.movement(low, RATE, note(3)) < .3, measure.movement(low, RATE, note(3))

    hit = sine(440, .5) * np.linspace(1, 0, RATE // 2)
    marks = [note(.5, i * .5) for i in range(4)]
    assert measure.repetition(stereo(np.tile(hit, 4)), RATE, marks) == -120
    close(measure.repetition(stereo(np.concatenate([hit, hit * .9, hit, hit * .9])), RATE, marks), -20, .6)

    soft_loud = np.concatenate([sine(440, 1, .1), sine(440, 1, .4) + sine(1760, 1, .4)])
    values = measure.velocity(stereo(soft_loud), RATE, [note(1, 0, 30), note(1, 1, 120)])
    close(values["velocity_level_db"], 15.05, .2)                              # twice the power of a 12.04 dB step
    close(values["velocity_brightness_oct"], 1.32, .05)                       # equal parts of 440 and 1760 Hz centre on 1100 Hz

    assert measure.distance(still, still, RATE) == 0
    assert measure.distance(still, moving, RATE) > .3
    plateau = [dict(note(1, i), control="wheel", value=i / 2) for i in range(3)]
    dead = stereo(np.tile(sine(440, 1), 3))
    assert measure.controls(dead, RATE, plateau)["wheel_change_db"] < .05
    alive = stereo(np.concatenate([sine(440, 1), sine(440, 1) + sine(3000, 1, .3), sine(440, 1) + sine(3000, 1)]))
    assert measure.controls(alive, RATE, plateau)["wheel_change_db"] > 1
    # 25 cents of vibrato stays inside a third-octave band, so it has a measurement of its own.
    phase = np.cumsum(880 * 2 ** (25 / 1200 * np.sin(2 * np.pi * 5.5 * np.arange(RATE) / RATE))) / RATE
    vibrato = stereo(np.concatenate([sine(880, 1), sine(880, 1), np.sin(2 * np.pi * phase)]))
    assert measure.controls(vibrato, RATE, plateau)["wheel_fine_change"] > .3
    assert measure.controls(dead, RATE, plateau)["wheel_fine_change"] < .01


def test_bank_diversity():
    sounds = {"a": stereo(sine(440, 1)), "a louder": stereo(sine(440, 1, .3)), "b": stereo(sine(440, 1) + sine(3000, 1))}
    near = measure.nearest(sounds, RATE)
    assert near["a"][0] == "a louder" and near["a"][1] < .1                   # level alone is not variety
    assert near["b"][1] > 3


def patch(bright=1.0, attack=.005, seed=0):
    """A stand-in instrument: renders every performance of a category from simple harmonics."""
    rng = np.random.default_rng(seed)
    audio = {}
    for name, p in performances("Keys").items():
        out = np.zeros(int(RATE * (p["marks"][-1]["until"] + 2)))
        for m in p["marks"]:
            n = int(RATE * (m["end"] - m["start"] + .3))
            t = np.arange(n) / RATE
            f0 = 440 * 2 ** ((m["note"] - 69) / 12)
            wave = sum(bright ** h / (h + 1) * np.sin(2 * np.pi * f0 * (h + 1) * t + rng.uniform(0, 6)) for h in range(8) if f0 * (h + 1) < 20000)
            i = int(RATE * m["start"])
            out[i:i + n] += .1 * m["velocity"] / 127 * wave * np.minimum(1, t / attack) * np.minimum(1, (t[-1] - t) / .2)
        audio[name] = stereo(out)
    return audio


def test_report_finds_a_degraded_preset():
    marks = {k: v["marks"] for k, v in performances("Keys").items()}
    references = [measure.measure(patch(.8 + .02 * i, .004 + .001 * i, i), marks, RATE) for i in range(6)]
    ranges = measure.expected(references)
    good = {f["metric"] for f in measure.outside(measure.measure(patch(.85, .006, 9), marks, RATE), ranges)}
    dull = {f["metric"]: f["side"] for f in measure.outside(measure.measure(patch(.2, .006, 9), marks, RATE), ranges)}
    slow = {f["metric"]: f["side"] for f in measure.outside(measure.measure(patch(.85, .3, 9), marks, RATE), ranges)}
    assert "brightness_start_oct" not in good and "attack_ms" not in good, good
    assert dull["brightness_start_oct"] == "below"
    assert slow["attack_ms"] == "above"
    assert measure.expected(references[:4]) == {}                              # too few references to call it a range
    few = measure.expected(references[:3], fewest=3)["attack_ms"]             # the held-back third: all of it counts
    assert few == (min(r["attack_ms"] for r in references[:3]), max(r["attack_ms"] for r in references[:3]))


def fake_host(body):
    script = TEMP / f"fake_{abs(hash(body))}.py"
    script.write_text("import sys, time, os\n" + body, encoding="utf-8")
    return [sys.executable, str(script)]


def test_misbehaving_plugins_become_errors():
    plugin = TEMP / "fake.vst3"
    plugin.write_bytes(b"plugin")
    jobs = [bench.Job("fake", "Keys", str(i), plugin, None) for i in range(2)]
    start = time.time()
    hung = bench.render(jobs, TEMP / "hung", host=fake_host("time.sleep(60)"), timeout=1, only=["repeat"])
    assert time.time() - start < 20 and len(hung) == 2 and all("timed out" in r["error"] for r in hung)
    crashed = bench.render(jobs, TEMP / "crashed", host=fake_host("os._exit(7)"), only=["repeat"])
    assert len(crashed) == 2 and all("7" in r["error"] for r in crashed)
    garbage = bench.render(jobs, TEMP / "garbage", host=fake_host("""out = next(a for a in sys.argv if a.startswith('--out='))[6:]
open(out, 'wb').write(b'not audio'); print('{}')"""), only=["repeat"])
    assert len(garbage) == 2 and all(r["error"] for r in garbage)
    log = TEMP / "crashed/fake/Keys/0/repeat.json"
    log.write_text('{"cut', encoding="utf-8")                                  # left by an interrupted run
    assert all("7" in r["error"] for r in bench.render(jobs, TEMP / "crashed", host=fake_host("os._exit(7)"), only=["repeat"]))
    assert json.loads((TEMP / "crashed/fake/Keys/0/repeat.json").read_text())["error"]


def test_listening_session():
    renders = TEMP / "listening"
    for take, gain in (("old", .5), ("new", .05)):
        for preset in ("A", "B", "C"):
            folder = renders / take / "Keys" / preset
            folder.mkdir(parents=True)
            bench.write_wav(folder / "phrase.wav", stereo(sine(440, 3, gain)), RATE)
            (folder / "phrase.json").write_text(json.dumps({"take": take, "category": "Keys", "preset": preset, "error": None, "state_sha256": gain and f"{take}{preset}"}))
    for name in ("Refused", "Reserved"):
        shutil.copytree(renders / "new/Keys/A", renders / "new/Keys" / name)
        log = renders / "new/Keys" / name / "phrase.json"
        log.write_text(log.read_text().replace('"A"', f'"{name}"'))
    (renders / "new/Keys/Refused/notes.json").write_text('{"error": "refused"}')
    path = listen.create(renders, TEMP / "sessions", ["old", "new"], ["Keys"], seed=1, hidden={("Keys", "Reserved")})
    session = json.loads(path.read_text(encoding="utf-8"))
    assert len(session["clips"]) == 8 and sum(c["repeat"] for c in session["clips"]) == 2  # 6 sounds, a quarter repeated
    for i, c in enumerate(session["clips"]):
        if c["repeat"]:
            original = next(j for j, o in enumerate(session["clips"]) if {**o, "repeat": True} == c)
            assert i - original > 1                                            # not straight after the original
    try:
        listen.create(renders, TEMP / "sessions", ["old", "missing"])
        raise AssertionError("made a session without one of its takes")
    except SystemExit:
        pass
    levels = []
    server = listen.serve(path, renders, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    get = lambda url: urllib.request.urlopen(base + url).read()

    def post(body):
        return json.loads(urllib.request.urlopen(urllib.request.Request(base + "/score", json.dumps(body).encode(), {"Content-Type": "application/json"})).read())

    public = json.loads(get("/session"))
    assert "old" not in json.dumps(public) and '"A"' not in json.dumps(public)     # nothing gives the origin away
    for i in range(8):
        wav = TEMP / "clip.wav"
        wav.write_bytes(get(f"/clip/{i}.wav"))
        audio, rate = bench.read_wav(wav)
        levels.append(measure.loudness(audio, rate))
    assert max(levels) - min(levels) <= .5 and max(levels) < -10
    for i in range(7):
        post({"clip": i, "score": 4, "flags": ["fino"], "comment": ""})
    try:
        get("/reveal")
        raise AssertionError("revealed before the end")
    except urllib.error.HTTPError as e:
        assert e.code == 403
    post({"clip": 7, "score": 2, "flags": [], "comment": "x"})
    assert "old" in get("/reveal").decode()
    server.shutdown()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert len(saved["answers"]) == 8 and saved["answers"]["7"]["score"] == 2
    summary = listen.summary([path])
    assert set(summary["presets"]) == {(t, "Keys", p, t + p) for t in ("old", "new") for p in "ABC"}
    assert summary["repeat_gap"] is not None
    # New audio under an old name must not inherit the scores, nor continue the session.
    log = renders / "new/Keys/A/phrase.json"
    log.write_text(log.read_text().replace("newA", "changed"))
    try:
        listen.serve(path, renders, port=0)
        raise AssertionError("resumed over different audio")
    except SystemExit:
        pass
    # Known rank correlation: a metric that rises with the score, and one that does not vary.
    assert listen.rank_correlation([1, 2, 3, 4], [10, 20, 30, 40]) == 1
    close(listen.rank_correlation([1, 2, 3, 4], [40, 30, 20, 10]), -1, 1e-9)
    assert listen.rank_correlation([1, 1, 1], [1, 2, 3]) is None


def test_borato_vst3():
    plugin = bench.PLUGINS["borato"]
    if not plugin.exists() or not bench.HOST.exists():
        print("  skipped: build the Release VST3 and the bench first")
        return
    states = bench.export(TEMP / "states")
    assert len(states) == 74
    job = next(j for j in bench.borato_jobs(states, names=["Rubber Floor"]))
    first = bench.render([job], TEMP / "one", only=["notes", "macros"])
    again = bench.render([job], TEMP / "two", only=["notes", "macros"])
    assert errors(first + again) == []
    a, rate = bench.read_wav(TEMP / "one/borato/Bass/Rubber Floor/notes.wav")
    b, _ = bench.read_wav(TEMP / "two/borato/Bass/Rubber Floor/notes.wav")
    assert rate == 48000 and measure.distance(a, b, rate) < .1               # a plugin equals itself
    log = json.loads((TEMP / "one/borato/Bass/Rubber Floor/notes.json").read_text())
    assert log["version"] and log["plugin_sha256"] and log["state_sha256"] and log["rate"] == 48000
    levelled, _ = bench.read_wav(TEMP / "one/borato/Bass/Rubber Floor/notes.matched.wav")
    close(measure.loudness(levelled, rate), bench.TARGET_LUFS, .1)
    # A state the plugin ignores leaves its opening sound, which must not pass for the preset.
    bad = TEMP / "bad.state"
    bad.write_bytes(b"not a state at all")
    refused = bench.render([bench.Job("borato", "Bass", "bad", plugin, bad)], TEMP / "bad", only=["notes"])
    assert "opening sound" in refused[0]["error"], refused
    refused = bench.render([bench.Job("borato", "Bass", "bad", plugin, bad)], TEMP / "bad", only=["notes", "repeat"])
    assert all("opening sound" in r["error"] for r in refused)                 # no part of it can be listened to
    accented = TEMP / "ação é.state"
    shutil.copy(job.state, accented)
    named = bench.render([bench.Job("borato", "Bass", "Coração", plugin, accented)], TEMP / "named", only=["repeat"])
    assert errors(named) == [], errors(named)


def test_serum_vst3():
    plugin = bench.PLUGINS["serum"]
    if not plugin.exists() or not bench.HOST.exists():
        print("  skipped: Serum 2 is not installed")
        return
    jobs = [bench.Job(f"serum {i}", "Keys", "Init", plugin, None) for i in range(3)]
    result = bench.render(jobs, TEMP / "serum", only=["notes"])
    assert errors(result) == [], errors(result)
    a, b, c = (bench.read_wav(TEMP / f"serum/serum {i}/Keys/Init/notes.wav")[0] for i in range(3))
    assert measure.distance(a, c, RATE) <= max(.1, 2 * measure.distance(a, b, RATE))  # within its own variation
    found = [p for p in study.factory() if p.name in ("PN - Piano Ivory Hybrid", "BA - Neurotic")]
    if without_serum_reader() or len(found) != 2:
        return
    rows = study.measured(found, TEMP / "study", what=["notes", "phrase", "repeat"])
    piano, lost = sorted(rows, key=lambda r: r["error"] or "")
    assert piano["error"] is None and piano["values"]["loudness_lufs"] > -40 and "Multisample" in piano["traits"]["engines"]
    assert "numFrames" in lost["error"]                                        # its table is not in the file
    assert not list((TEMP / "study").rglob("*.wav"))                           # Serum's audio does not pile up


def preset(**changes):
    """A small Serum preset: two oscillators, one modulated by an LFO, macro and envelope routes, three effects."""
    def route(source, kind, name, amount=50.0, second=0):
        return {"source": [source, second], "destModuleTypeString": kind, "destModuleParamName": name, "destModuleID": 0, "plainParams": {"kParamAmount": amount}}
    data = {
        "Oscillator0": {"plainParams": {"kParamUnison": 4.0}, "WTOsc0": {"numFrames": 4096, "relativePathToWT": "A.wav", "plainParams": {"kParamWarpMenu": "kSync", "kParamRandomPhase": 0.0}}},
        "Oscillator1": {"plainParams": {"kParamEnable": 1.0, "kParamVolume": .2, "kParamType": "kOsc_Sample"}, "SampleOsc0": {"numFrames": 100, "relativePathToSample": "B.flac", "plainParams": "default"}},
        "Oscillator2": {"plainParams": "default"}, "Oscillator3": {"plainParams": "default"}, "Oscillator4": {"plainParams": "default"},
        "VoiceFilter0": {"plainParams": {"kParamEnable": 1.0, "kParamFreq": .4}}, "VoiceFilter1": {"plainParams": "default"},
        "Env0": {"plainParams": {"kParamAttack": .01}}, "Global0": {"plainParams": {"kParamMonoToggle": 1.0}},
        "FXRack0": {"FX": [{"FXDistortion": {"plainParams": {"kParamFreq": .5}}, "kUIParamMixOrGain": 0.0}, {"FXEQ": {"plainParams": "default"}},
                           {"FXReverb": {"plainParams": {"kParamEnable": 0.0}}}], "plainParams": "default"},
        "Macro0": {"name": "OPEN", "plainParams": {"kParamValue": 30.0}}, "presetName": "Test",
        "ModSlot0": route(6, "VoiceFilter", "kParamFreq"), "ModSlot1": route(3, "VoiceFilter", "kParamFreq"), "ModSlot2": route(25, "FXReverb", "kParamWet"),
        "ModSlot3": route(7, "Oscillator", "kParamFine", second=1), "ModSlot4": route(16, "Env", "kParamDecay", 0.0), "ModSlot5": {"plainParams": "default"},
    }
    return {**data, **changes}


def without_serum_reader():
    if serum.cbor2 is None or serum.zstandard is None:
        print("  skipped: pip install zstandard cbor2")
        return True


def test_serum_presets_become_states():
    if without_serum_reader():
        return
    header = {"fileType": "SerumPreset", "presetName": "Test", "product": "Serum2", "productVersion": "2.0.11", "vendor": "Xfer Records", "url": "x", "version": 4.0}
    file = TEMP / "Test.SerumPreset"
    file.write_bytes(serum.pack(header, preset()))
    read_header, data = serum.read(file)
    assert data == preset() and read_header["presetName"] == "Test"
    head, sent = serum.unpack(serum.state(file))
    assert head["component"] == "processor" and "fileType" not in head and sent["component"] == "processor"
    assert sent["Oscillator0"] == data["Oscillator0"]
    try:
        serum.unpack(b"something else")
        raise AssertionError("read a file that is not a preset")
    except ValueError:
        pass


def test_values_lost_while_loading():
    same = preset()
    assert serum.lost(same, copy.deepcopy(same)) == []
    quiet = copy.deepcopy(same)                                                 # what Serum itself rewrites is not a loss
    quiet["FXRack0"]["FX"][0] = {"FXDistortion": {"plainParams": {"kParamFreq": .5 * .9357}}}
    del quiet["presetName"], quiet["Macro0"]["name"]
    assert serum.lost(same, quiet) == []
    quiet["FXRack0"]["FX"][0] = {"FXDistortion": {"plainParams": {"kParamFreq": .2}}}
    assert serum.lost(same, quiet) == ["FXRack0/FX/0/FXDistortion/plainParams/kParamFreq"]  # further than its own conversion goes
    gone = {k: v for k, v in same.items() if k != "Oscillator1"}
    assert "Oscillator1/SampleOsc0/relativePathToSample" in serum.lost(same, gone)
    elsewhere = copy.deepcopy(same)
    elsewhere["ModSlot0"]["destModuleParamName"] = "kParamReso"
    assert serum.lost(same, elsewhere) == ["ModSlot0/destModuleParamName"]
    table = copy.deepcopy(same)
    del table["Oscillator0"]["WTOsc0"]["numFrames"]
    assert serum.lost(same, table) == ["Oscillator0/WTOsc0/numFrames"]
    value = copy.deepcopy(same)
    value["VoiceFilter0"]["plainParams"]["kParamFreq"] = .9
    assert serum.lost(same, value) == ["VoiceFilter0/plainParams/kParamFreq"]
    bank = preset(Oscillator0={"plainParams": "default", "MultiSampleOsc0": {"files": {"S\\\\a.flac": {"numFrames": 9}, "S/b.flac": {"numFrames": 9}}}})
    loaded = copy.deepcopy(bank)
    loaded["Oscillator0"]["MultiSampleOsc0"]["files"] = {"S/a.flac": {"numFrames": 9}, "S/b.flac": {"numFrames": 9}}  # only the path is spelled anew
    assert serum.lost(bank, loaded) == []
    del loaded["Oscillator0"]["MultiSampleOsc0"]["files"]["S/b.flac"]
    assert serum.lost(bank, loaded) == ["Oscillator0/MultiSampleOsc0/files: 1 of 2 samples"]


def test_reading_how_a_preset_is_built():
    t = serum.traits(preset())
    assert (t["layers"], t["unison"], t["filters"], t["routes"], t["effects"]) == (2, 4, 1, 4, 2)  # the unused route and the bypassed reverb do not count
    assert t["engines"] == ["Sample", "Wavetable"] and t["warp"] == ["Sync"] and t["effect_order"] == ["Distortion", "EQ"]
    assert (t["routes_lfo"], t["routes_envelope"], t["routes_macro"], t["routes_velocity"]) == (2, 1, 1, 0)
    assert ["envelope", "filter", 50.0] in t["pairs"] and ["wheel", "pitch", 50.0] in t["pairs"]
    assert t["macros"] == [["space"]] and t["wheel"] == ["pitch"] and t["mono"] and not t["random_phase"]


def test_noise_and_sub_are_not_wavetables():
    t = serum.traits(preset(Oscillator0={"plainParams": {"kParamEnable": 0.0}}, Oscillator1={"plainParams": "default"}, Oscillator3={"plainParams": {"kParamEnable": 1.0}}, Oscillator4={"plainParams": {"kParamEnable": 1.0}}))
    assert t["engines"] == ["Noise", "Sub"] and t["layers"] == 2 and not t["random_phase"]


def test_reading_a_borato_preset():
    if not bench.EXPORT.exists():
        print("  skipped: build the bench first")
        return
    found = {e["category"] if e["category"] == "INIT" else e["name"]: study.borato_traits(e["state"]) for e in bench.export(TEMP / "states")}
    assert len(found) == 74 and found["INIT"]["routes"] == 0 and found["INIT"]["wheel"] == ["pitch"] and found["INIT"]["effects"] == 0
    assert any("FM" in t["warp"] for t in found.values()) and any(["wheel", "filter"] == p[:2] for t in found.values() for p in t["pairs"])


def test_switching_techniques_off():
    original = preset()
    off = {name: serum.without(original, name) for name in serum.TECHNIQUES}
    assert original == preset()
    assert off["layers"]["Oscillator1"]["plainParams"]["kParamVolume"] == 0 and off["layers"]["Oscillator0"] == original["Oscillator0"]
    assert [k for k in original if k.startswith("ModSlot") and "source" not in off["lfos"][k] and "source" in original[k]] == ["ModSlot0", "ModSlot3"]
    assert "source" not in off["envelopes"]["ModSlot1"] and "source" in off["envelopes"]["ModSlot0"]
    assert "source" not in off["macros"]["ModSlot2"]
    assert "kParamUnison" not in str(off["unison"])                             # Serum leaves defaults out of its state, so a written one would look lost
    assert all("kParamEnable" not in serum.parameters(f) for f in serum.numbered(off["filter"], "VoiceFilter"))
    assert serum.traits(off["warp"])["warp"] == [] and serum.traits(off["unison"])["unison"] == 1 and serum.traits(off["filter"])["filters"] == 0
    assert serum.traits(off["distortion"])["effect_order"] == ["EQ"] and serum.traits(off["eq and compressor"])["effect_order"] == ["Distortion"]
    scaled = preset()                                                           # a volume moved by an LFO whose depth a macro sets
    scaled["ModSlot6"] = {**scaled["ModSlot0"], "source": [6, 25], "destModuleTypeString": "Oscillator", "destModuleParamName": "kParamVolume", "destModuleID": 1}
    assert serum.without(scaled, "layers") is not None
    assert off["space"] is None and off["chorus"] is None and off["expression"] is None  # nothing to switch off


def test_a_sound_that_lost_something_is_an_error():
    if without_serum_reader():
        return
    plugin = TEMP / "fake.vst3"
    plugin.write_bytes(b"plugin")
    sent, broken = TEMP / "sent.serum", preset()
    sent.write_bytes(serum.pack({"component": "processor"}, preset()))
    del broken["Oscillator1"]["SampleOsc0"]["numFrames"]
    (TEMP / "broken").write_bytes(serum.pack({"component": "processor"}, broken))
    bench.write_wav(TEMP / "tone.wav", stereo(sine(440, 1, .3)), RATE)
    host = fake_host(f"""import shutil
given = dict(a[2:].split('=', 1) for a in sys.argv if a.startswith('--'))
shutil.copy({str(TEMP / "tone.wav")!r}, given['out']); shutil.copy({str(TEMP / "broken")!r}, given['loaded']); print('{{}}')""")
    record = bench.render([bench.Job("serum", "Keys", "Lossy", plugin, sent)], TEMP / "lossy", host=host, only=["repeat"])[0]
    assert "Oscillator1/SampleOsc0/numFrames" in record["error"], record["error"]


def test_choosing_references():
    folder, kept = TEMP / "factory", serum.FACTORY
    (folder / "Pad").mkdir(parents=True)
    (folder / "Pad" / "Sunrays .SerumPreset").write_bytes(b"")
    serum.FACTORY = folder
    try:
        assert [(p.category, p.name) for p in study.factory()] == [("Pad", "Sunrays")]  # Windows drops the space from a folder's name
    finally:
        serum.FACTORY = kept
    names = [("Bass", f"P{i}") for i in range(30)] + [("Pad", f"Q{i}") for i in range(9)]
    held = study.reserved(names)
    assert held == study.reserved(names[::-1]) and len([h for h in held if h[0] == "Bass"]) == 10 and len([h for h in held if h[0] == "Pad"]) == 3
    groups = {f"{g}{i}": {"a": g * 10 + i * .01, "b": 1.0} for g in range(3) for i in range(20)}
    assert {name[0] for name in study.varied(groups, 3)} == {"0", "1", "2"}           # one of each kind, not three alike


def test_weighing_a_technique():
    span, flat_bands = {"movement_db": (0, 10), "attack_ms": (0, 100)}, [1.0] * 27
    row = lambda movement, attack=0.0, error=None: {"values": None if error else {"movement_db": movement, "attack_ms": attack}, "bands": flat_bands, "error": error, "status": "silent" if error else "measured"}
    intact, again = {n: row(5.0) for n in "abcd"}, {n: row(5.5) for n in "abcd"}
    w = study.weight(intact, again, {"a": row(0.0), "b": row(10.0), "c": row(0.0), "d": row(10.0)}, span)
    assert w["impact"] == .25 and w["own"] == .025                              # opposite changes do not cancel out
    assert w["moves"] == [("movement_db", .5, 0)]                               # half a range, in no steady direction
    mute = study.weight(intact, again, {"a": row(5.0), "b": row(0, error="silent: x"), "c": row(0, error="silent: x")}, span)
    assert mute["silenced"] == 2 and mute["impact"] == 1                        # a sound that disappears is the largest change there is


def test_presets_for_each_technique():
    users = {("Bass", f"P{i}"): {"warp"} if i % 2 else {"warp", "unison"} for i in range(30)}
    picked = study.users(users, "unison", [("Bass", "P1"), ("Bass", "P2")], 10)
    assert len(picked) == 10 and ("Bass", "P2") in picked and ("Bass", "P1") not in picked and picked == study.users(users, "unison", [("Bass", "P1"), ("Bass", "P2")], 10)


def test_ranges_ignore_reserved_references():
    rows = [{"category": "Keys", "preset": f"P{i}", "reserved": i >= 6, "status": "measured", "values": {"attack_ms": 100.0 if i >= 6 else float(i)}} for i in range(9)]
    rows.append({"category": "Keys", "preset": "broken", "reserved": False, "status": "incomplete", "values": None})
    assert study.ranges(rows, "Keys")["attack_ms"][1] <= 5
    assert study.ranges(rows, "Keys", final=True)["attack_ms"] == (100, 100)


if __name__ == "__main__":
    try:
        for name, test in list(globals().items()):
            if name.startswith("test_") and (not sys.argv[1:] or name in sys.argv[1:]):
                begin = time.time()
                test()
                print(f"ok {name} ({time.time() - begin:.1f} s)")
    finally:
        shutil.rmtree(TEMP, ignore_errors=True)
