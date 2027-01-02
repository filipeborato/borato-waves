"""The same MIDI for every plugin: what each category is played with, and marks saying what sounds when."""

VELOCITIES = (30, 80, 120)
# Low, middle and high notes of the useful range, and seconds each is held.
RANGE = {
    "Bass": ((28, 36, 43), 1.0), "Lead": ((60, 67, 76), 1.2), "Pad": ((48, 60, 67), 3.5), "Pluck": ((48, 60, 72), .6),
    "Keys": ((40, 60, 76), 1.0), "Synth": ((48, 60, 72), 1.0), "Arp": ((48, 60, 72), 2.0), "SFX": ((48, 60, 72), 3.0),
}
# Semitones above the middle note and beats, at 120 BPM.
PHRASE = {
    "Bass": [(0, .75), (0, .25), (12, .5), (0, .5), (-2, .5), (3, .5), (5, 1)],
    "Lead": [(0, .5), (3, .5), (7, 1), (5, .5), (3, .5), (10, 1.5), (7, 2)],
    "Pluck": [(0, .5), (7, .5), (12, .5), (3, .5), (7, .5), (15, .5), (12, .5), (7, 1)],
}
CHORDS = ((0, 3, 7, 10), (-4, 0, 3, 7), (-2, 2, 5, 9))
BEAT = .5


class Timeline:
    def __init__(self):
        self.time, self.events, self.marks = 0.0, [], []

    def controller(self, number, value):
        self.events.append((self.time, f"midi 176 {number} {value}"))

    def parameter(self, name, value):
        self.events.append((self.time, f"param {value} {name}"))

    def play(self, notes, velocity, held, gap, **mark):
        end = self.time + held
        for n in notes:
            self.events += [(self.time, f"midi 144 {n} {velocity}"), (end, f"midi 128 {n} 0")]
        self.marks.append({"kind": "note" if len(notes) == 1 else "chord", "note": notes[0], "velocity": velocity,
                           "start": self.time, "end": end, "until": end + gap, **mark})
        self.time = end + gap

    def done(self):
        ordered = sorted(self.events, key=lambda e: e[0])
        return {"events": "".join(f"{t:.6f} {text}\n" for t, text in ordered), "marks": self.marks}


def performances(category, macros=True):
    notes, held = RANGE[category]
    middle, gap = notes[1], 2.0 if category == "Pad" else .8
    result = {}

    line = Timeline()
    for n in notes:
        for velocity in VELOCITIES:
            line.play([n], velocity, held, gap)
    result["notes"] = line.done()

    line = Timeline()
    for _ in range(8):
        line.play([middle], 90, .5 if category == "Pad" else .12, .5 if category == "Pad" else .13)
    result["repeat"] = line.done()

    line = Timeline()
    if category in PHRASE:
        for i, (step, beats) in enumerate(PHRASE[category] * 2):
            line.play([middle + step], 100 if i % 2 == 0 else 78, beats * BEAT * .9, beats * BEAT * .1)
    else:
        for chord in CHORDS:
            line.play([middle + step for step in chord], 90, 4 * BEAT * .95, 4 * BEAT * .05)
    result["phrase"] = line.done()

    if category in ("Pluck", "Lead"):  # the others already play chords as their phrase; basses play none
        line = Timeline()
        for chord in CHORDS:
            line.play([middle + step for step in chord], 90, 2 * BEAT, 2 * BEAT)
        result["chords"] = line.done()

    line = Timeline()
    for value in (0, 64, 127):
        line.controller(1, value)
        line.play([middle], 90, held, gap, control="wheel", value=value / 127)
    line.controller(1, 0)
    result["wheel"] = line.done()

    if macros:
        line = Timeline()
        for macro in range(1, 5):
            for value in (0, .5, 1):
                line.parameter(f"Macro {macro}", value)
                line.play([middle], 90, held, gap, control=f"macro{macro}", value=value)
            line.parameter(f"Macro {macro}", "default")
        result["macros"] = line.done()
    return result
