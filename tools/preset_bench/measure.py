"""Measurements of rendered audio (arrays of samples x 2) and how they compare with a category's references."""
import numpy as np

SILENCE = 1e-12
BANDS = {"sub": (20, 80), "low": (80, 250), "mid": (250, 2000), "high": (2000, 6000), "air": (6000, 20000)}
THIRDS = 31.25 * 2 ** (np.arange(28) / 3)  # band edges, 31 Hz to 16 kHz


def db(power):
    return 10 * np.log10(np.maximum(power, SILENCE))


def part(audio, rate, start, end):
    return audio[int(start * rate):int(end * rate)]


def power_spectrum(audio, rate):
    """Energy per FFT bin, summed over the channels, so opposite phases do not cancel."""
    window = np.hanning(len(audio))[:, None]
    return np.fft.rfftfreq(len(audio), 1 / rate), (np.abs(np.fft.rfft(audio * window, axis=0)) ** 2).sum(axis=1)


def band_energy(frequencies, energy, low, high):
    return energy[(frequencies >= low) & (frequencies < high)].sum()


# ---- Level

def k_weighting(frequencies, rate):
    """Magnitude of the two ITU-R BS.1770 filters, designed for any sample rate."""
    z = np.exp(-2j * np.pi * frequencies / rate)
    k = np.tan(np.pi * 1681.974450955533 / rate)
    q, high = .7071752369554196, 10 ** (3.999843853973347 / 20)
    band, a0 = high ** .4996667741545416, 1 + k / q + k * k
    shelf = ((high + band * k / q + k * k) + 2 * (k * k - high) * z + (high - band * k / q + k * k) * z ** 2) / (a0 + 2 * (k * k - 1) * z + (1 - k / q + k * k) * z ** 2)
    k, q = np.tan(np.pi * 38.13547087602444 / rate), .5003270373238773
    a0 = 1 + k / q + k * k
    cut = (1 - z) ** 2 / (1 + 2 * (k * k - 1) / a0 * z + (1 - k / q + k * k) / a0 * z ** 2)
    return np.abs(shelf * cut)


def loudness(audio, rate):
    """Integrated loudness in LUFS, with both gates."""
    size = len(audio) + rate  # padding keeps the circular convolution away from the signal
    weighted = np.fft.irfft(np.fft.rfft(audio, size, axis=0) * k_weighting(np.fft.rfftfreq(size, 1 / rate), rate)[:, None], size, axis=0)[:len(audio)]
    block, hop = int(.4 * rate), int(.1 * rate)
    total = np.concatenate([[0], np.cumsum((weighted ** 2).sum(axis=1))])
    starts = np.arange(0, max(1, len(audio) - block + 1), hop)
    power = (total[np.minimum(starts + block, len(audio))] - total[starts]) / block
    power = power[-.691 + db(power) > -70]
    if len(power) == 0:
        return -120.0
    power = power[db(power) > db(power.mean()) - 10]
    return float(-.691 + db(power.mean()))


def matched(audio, rate, target):
    return audio * 10 ** ((target - loudness(audio, rate)) / 20)


def level(audio, rate):
    peak, (_, rms) = np.abs(audio).max(), envelope(audio, rate)
    active = rms[rms > rms.max() * 1e-2]  # gaps between notes are not dynamics
    return {"loudness_lufs": loudness(audio, rate), "peak_db": float(2 * db(peak)),
            "crest_db": float(db(peak ** 2 / max(SILENCE, (active ** 2).mean() / 2)))}  # envelope sums two channels


# ---- Spectrum and space

def bands(audio, rate):
    f, e = power_spectrum(audio, rate)
    return {f"{name}_db": float(max(-60, db(band_energy(f, e, *edges) / max(SILENCE, e.sum())))) for name, edges in BANDS.items()}


def brightness(audio, rate, fundamental):
    """Spectral centre of gravity, in octaves above the note."""
    f, e = power_spectrum(audio, rate)
    return float(np.log2(max(1.0, (f * e).sum() / max(SILENCE, e.sum())) / fundamental))


def thirds(audio, rate):
    f, e = power_spectrum(audio, rate)
    return np.array([band_energy(f, e, a, b) for a, b in zip(THIRDS, THIRDS[1:])])


def distance(a, b, rate):
    """Mean difference between two sounds in third-octave bands, in dB, over the bands that matter in either."""
    size = min(len(a), len(b))
    return band_distance(thirds(a[:size], rate), thirds(b[:size], rate))


def band_distance(x, y):
    floor = max(x.max(), y.max(), SILENCE) * 1e-5
    used = np.maximum(x, y) > floor
    return float(np.abs(db(np.maximum(x, floor)) - db(np.maximum(y, floor)))[used].mean()) if used.any() else 0.0


def space(audio, rate):
    middle, side = audio.mean(axis=1, keepdims=True), (audio[:, :1] - audio[:, 1:]) / 2
    f, m = power_spectrum(middle, rate)
    _, s = power_spectrum(side, rate)
    _, both = power_spectrum(audio, rate)
    loss = lambda low, high: float(max(-60, db(band_energy(f, m, low, high) / max(SILENCE, band_energy(f, both, low, high) / 2))))
    width = lambda low, high: float(np.clip(db(band_energy(f, s, low, high) / max(SILENCE, band_energy(f, m, low, high))), -60, 20))
    return {"mono_loss_db": loss(20, 20000), "mono_loss_low_db": loss(20, 150),
            "width_low_db": width(20, 250), "width_mid_db": width(250, 2000), "width_high_db": width(2000, 20000)}


# ---- Time

def envelope(audio, rate, window=.02, hop=.0025):
    power = np.concatenate([[0], np.cumsum((audio ** 2).sum(axis=1))])
    starts = np.arange(0, max(1, len(audio) - int(window * rate)), int(hop * rate))
    return starts / rate, np.sqrt((power[np.minimum(starts + int(window * rate), len(audio))] - power[starts]) / (window * rate))


def articulation(audio, rate, marks):
    attacks, drops = [], []
    for m in marks:
        t, e = envelope(part(audio, rate, m["start"], m["end"]), rate)
        if len(e) < 4 or e.max() < 1e-6:
            continue
        top = np.argmax(e >= .9 * e.max())
        attacks.append(1000 * (t[top] - t[np.argmax(e >= .1 * e.max())]))
        drops.append(2 * db(e[-1]) - 2 * db(e.max()))
    return {"attack_ms": float(np.median(attacks)) if attacks else 0.0, "sustain_drop_db": float(max(-60, np.median(drops))) if drops else 0.0}


def tail(audio, rate, released):
    """Seconds after the last release until the sound is 60 dB below its peak."""
    t, e = envelope(audio, rate)
    audible = t[e > e.max() * 1e-3]
    return float(max(0, audible[-1] - released)) if len(audible) else 0.0


def movement(audio, rate, mark):
    """How far the third-octave bands wander while a note is held, past its attack."""
    held = part(audio, rate, mark["start"] + .3 * (mark["end"] - mark["start"]), mark["end"])
    size = int(.1 * rate)
    frames = np.array([thirds(held[i:i + size], rate) for i in range(0, len(held) - size + 1, size // 2)])
    if len(frames) < 3 or frames.max() <= SILENCE:
        return 0.0
    used = frames.mean(axis=0) > frames.mean(axis=0).max() * 1e-4
    levels = db(np.maximum(frames[:, used], frames.max() * 1e-7))
    return float((levels - levels.mean(axis=1, keepdims=True)).std(axis=0).mean())


def repetition(audio, rate, marks):
    """Difference between each repeated note and the one before, relative to the note; -120 means identical."""
    size = int(min(m["until"] - m["start"] for m in marks) * rate)
    hits = [audio[round(m["start"] * rate):][:size] for m in marks]
    hits = hits[1:] if len(hits) > 4 else hits  # the first one has no earlier tail under it
    values = [db(((b - a) ** 2).mean() / max(SILENCE, (a ** 2).mean())) for a, b in zip(hits, hits[1:])]
    return float(max(-120, np.mean(values)))


# ---- Expression

def frequency(note):
    return 440 * 2 ** ((note - 69) / 12)


def velocity(audio, rate, marks):
    levels, tones = [], []
    for key in sorted({m["note"] for m in marks}):
        same = sorted((m for m in marks if m["note"] == key), key=lambda m: m["velocity"])
        soft, loud = (part(audio, rate, m["start"], m["end"]) for m in (same[0], same[-1]))
        levels.append(db((loud ** 2).mean()) - db((soft ** 2).mean()))
        tones.append(brightness(loud, rate, frequency(key)) - brightness(soft, rate, frequency(key)))
    return {"velocity_level_db": float(np.mean(levels)), "velocity_brightness_oct": float(np.mean(tones))}


def fine_change(a, b, rate):
    """0 for the same partials, towards 1 as they move or blur: catches vibrato, which band levels do not."""
    size = min(len(a), len(b))
    (_, x), (_, y) = power_spectrum(a[:size], rate), power_spectrum(b[:size], rate)
    return float(1 - np.sqrt(x * y).sum() / max(SILENCE, np.sqrt(x.sum() * y.sum())))


def controls(audio, rate, marks):
    """The largest change each control makes, from its lowest position."""
    result = {}
    for name in dict.fromkeys(m["control"] for m in marks):
        own = [part(audio, rate, m["start"], m["until"]) for m in marks if m["control"] == name]
        result[f"{name}_change_db"] = max(distance(own[0], x, rate) for x in own[1:])
        result[f"{name}_fine_change"] = max(fine_change(own[0], x, rate) for x in own[1:])
    return result


# ---- A preset, its category and its bank

def measure(audio, marks, rate):
    """All measurements of one preset from its rendered performances."""
    notes, played = audio["notes"], marks["notes"]
    starts, ends = [], []
    for m in played:
        length = m["end"] - m["start"]
        starts.append(brightness(part(notes, rate, m["start"], m["start"] + min(.15, length)), rate, frequency(m["note"])))
        ends.append(brightness(part(notes, rate, m["start"] + .7 * length, m["end"]), rate, frequency(m["note"])))
    values = {**level(audio["phrase"], rate), **bands(audio["phrase"], rate), **space(audio["phrase"], rate),
              "brightness_start_oct": float(np.median(starts)), "brightness_end_oct": float(np.median(ends)),
              **articulation(notes, rate, played), "tail_s": tail(audio["phrase"], rate, marks["phrase"][-1]["end"]),
              "movement_db": float(np.mean([movement(notes, rate, m) for m in played])),
              **velocity(notes, rate, played)}
    if "repeat" in audio:
        values["repeat_difference_db"] = repetition(audio["repeat"], rate, marks["repeat"])
    for name in ("wheel", "macros"):
        if name in audio:
            values.update(controls(audio[name], rate, marks[name]))
    return values


def expected(references, fewest=5):
    """The 10th to 90th percentile of each measurement; below five references, all they cover."""
    if len(references) < fewest:
        return {}
    span = (10, 90) if len(references) >= 5 else (0, 100)
    shared = set.intersection(*(set(r) for r in references))
    return {k: tuple(np.percentile([r[k] for r in references], span)) for k in sorted(shared)}


def outside(values, ranges):
    """Where a preset leaves its category's range, furthest first. A diagnosis, not a verdict."""
    found = []
    for metric, (low, high) in ranges.items():
        if metric in values and not low <= values[metric] <= high:
            side = "below" if values[metric] < low else "above"
            gap = low - values[metric] if side == "below" else values[metric] - high
            found.append({"metric": metric, "value": values[metric], "low": low, "high": high, "side": side, "gap": gap / max(high - low, 1e-3)})
    return sorted(found, key=lambda f: -f["gap"])


def nearest(sounds, rate):
    """For each preset, the most similar other one whatever its level: {name: (other, dB)}."""
    sounds = {name: matched(audio, rate, -23) for name, audio in sounds.items()}
    return {a: min(((b, distance(x, y, rate)) for b, y in sounds.items() if b != a), key=lambda p: p[1], default=(None, 0.0)) for a, x in sounds.items()}
