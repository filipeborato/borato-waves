// Performance wheels: pitch bend and mod wheel, MIDI in and audio out.
#include "Rig.h"
#include "Standalone/MidiInputChoice.h"
#include <iostream>
#ifdef _WIN32
#include <cstdlib>
#include <stdlib.h>
#endif

namespace
{
using namespace rig;
using juce::MidiMessage;

double semitones (double hz, int note) { return 12 * std::log2 (hz / MidiMessage::getMidiNoteInHertz (note)); }
bool close (double a, double b, double tolerance) { return std::abs (a - b) < tolerance; }
double heard (const std::vector<float>& audio) { return frequency (audio); }

// Pitch of each cycle, in semitones from the note: shows vibrato rate and depth.
std::vector<double> contour (const std::vector<float>& audio, int note, double rate = 48000)
{
    std::vector<double> result; double last = -1;
    for (size_t i = 1; i < audio.size(); ++i)
        if (audio[i - 1] <= 0 && audio[i] > 0)
        {
            const double t = (double) i - 1 - audio[i - 1] / (audio[i] - audio[i - 1]);
            if (last >= 0) result.push_back (semitones (rate / (t - last), note));
            last = t;
        }
    return result;
}
double highest (const std::vector<double>& v) { return *std::max_element (v.begin(), v.end()); }
double lowest (const std::vector<double>& v) { return *std::min_element (v.begin(), v.end()); }

void testBendReachesEveryChannel()
{
    for (int bendChannel : { 1, 2, 16 })
    {
        Rig rig;
        rig.send (on (69)); rig.run (.1);
        rig.send (MidiMessage::pitchWheel (bendChannel, 16383));
        assert (close (semitones (heard (rig.run (.3)), 69), 2, .02));
        rig.send (MidiMessage::pitchWheel (bendChannel, 0));
        assert (close (semitones (heard (rig.run (.3)), 69), -2, .02));
        // A note started on another channel takes the current bend at once.
        rig.send (off (69)); rig.run (.2);
        rig.send (MidiMessage::noteOn (3, 69, 1.0f));
        assert (close (semitones (frequency (rig.run (.05), 0, 2400), 69), -2, .05));
    }
}

void testModWheelAddsVibrato()
{
    for (int channel : { 1, 5 })
    {
        Rig rig;
        rig.send (on (81)); rig.run (.1);
        rig.send (MidiMessage::controllerEvent (channel, 1, 127)); rig.run (.1);
        const auto pitch = contour (rig.run (2), 81);
        assert (close (highest (pitch), .5, .03) && close (lowest (pitch), -.5, .03)); // 50 cents by default
        int rises = 0;
        for (size_t i = 1; i < pitch.size(); ++i) rises += pitch[i - 1] <= 0 && pitch[i] > 0;
        assert (rises >= 10 && rises <= 12); // 5.5 Hz over 2 s
    }
}

void set (WaveProcessor& p, const char* id, float value)
{
    auto* parameter = p.apvts.getParameter (id); assert (parameter != nullptr);
    parameter->setValueNotifyingHost (parameter->convertTo0to1 (value));
}
float get (WaveProcessor& p, const char* id) { return p.apvts.getRawParameterValue (id)->load(); }

// Strongest frequency near `expected` Hz; unlike zero crossings it also suits overlapping grains.
double strongest (const std::vector<float>& audio, double expected)
{
    const auto e = spectrum (audio);
    const double bin = 48000.0 / kSpectrumSize;
    size_t best = (size_t) (expected * .7 / bin);
    for (size_t k = best; k < (size_t) (expected * 1.4 / bin); ++k) if (e[k] > e[best]) best = k;
    const double l = std::log (e[best - 1]), m = std::log (e[best]), r = std::log (e[best + 1]);
    return ((double) best + .5 * (l - r) / (l - 2 * m + r)) * bin;
}

void testBendAndVibratoReachEverySource()
{
    enum Source { oscA, oscB, sub, sample, granular, spectral };
    for (int source : { oscA, oscB, sub, sample, granular, spectral })
    {
        Rig rig;
        rig.set ("oscAOn", source == oscA); rig.set ("oscBOn", source == oscB); rig.set ("subOn", source == sub);
        rig.set ("subOctave", 0); rig.set ("bendUp", 7); rig.set ("bendDown", 12); rig.set ("modWheelVibrato", 100);
        if (source >= sample)
        {
            auto tone = std::make_shared<bw::Sample>(); tone->rate = 48000; tone->data.resize (96000);
            const double hz = MidiMessage::getMidiNoteInHertz (72);
            for (size_t i = 0; i < tone->data.size(); ++i) tone->data[i] = .5f * (float) std::sin (juce::MathConstants<double>::twoPi * hz * (double) i / 48000);
            tone->updateHash();
            bw::SampleZone zone; zone.sample = tone; zone.rootKey = 72; zone.lowKey = 0; zone.highKey = 127; zone.loop = true;
            zone.variants[0].sample = tone;
            bw::SampleBank bank; bank.zones.push_back (zone);
            assert (rig.processor.setSampleBank (bank).isEmpty());
            rig.set ("sampleOn", 1); rig.set ("sampleMode", (float) (source - sample));
            assert (rig.processor.waitForSampleLoad (20000));
        }
        const double base = MidiMessage::getMidiNoteInHertz (72), tolerance = .086; // 0.5 %
        rig.send (on (72)); rig.run (.1);
        for (auto [wheel, expected] : { std::pair { 16383, 7.0 }, { 0, -12.0 }, { 8192, 0.0 } })
        {
            rig.send (MidiMessage::pitchWheel (1, wheel)); rig.run (.25); // old grains and frames run out
            const double target = base * std::exp2 (expected / 12);
            double hz = 0; const int takes = source == granular ? 8 : 1; // overlapping grains blur a single spectrum
            for (int i = 0; i < takes; ++i) hz += strongest (rig.run (.4), target) / takes;
            if (source == granular) std::cout << "granular error " << 12 * std::log2 (hz / target) << " st" << std::endl;
            assert (close (12 * std::log2 (hz / target), 0, tolerance));
        }
        const auto steady = spectrum (rig.run (.4));
        rig.send (MidiMessage::controllerEvent (1, 1, 127)); rig.run (.25);
        const auto wobbling = spectrum (rig.run (.4));
        // Vibrato widens the spectral line: energy-weighted deviation from the note, in semitones.
        auto width = [&] (const std::vector<double>& e)
        {
            double weighted = 0, all = 0;
            for (size_t k = 1; k < e.size(); ++k)
                if (const double st = 12 * std::log2 ((double) k * 48000 / kSpectrumSize / base); std::abs (st) < 4) { weighted += e[k] * st * st; all += e[k]; }
            return std::sqrt (weighted / all);
        };
        assert (width (wobbling) > 1.5 * width (steady));
    }
}

void testVoiceModesPedalAndGlide()
{
    for (int mode : { 0, 1, 2 })
    {
        Rig rig; rig.set ("voiceMode", (float) mode); rig.set ("glide", .05f);
        rig.send (MidiMessage::pitchWheel (4, 16383));
        rig.send (on (60)); rig.run (.1);
        if (mode != 0) { rig.send (on (72)); rig.run (.2); rig.send (off (60)); } // glides, bend added on top
        const int note = mode == 0 ? 60 : 72;
        assert (close (semitones (heard (rig.run (.3)), note), 2, .03));
        rig.send (pedal (true)); rig.send (off (note)); rig.run (.1);
        rig.send (MidiMessage::pitchWheel (4, 0));
        assert (close (semitones (heard (rig.run (.3)), note), -2, .03)); // sustained by the pedal
    }
}

void testControllerReset()
{
    Rig rig;
    rig.send (on (69));
    rig.send (MidiMessage::pitchWheel (1, 16383)); rig.send (MidiMessage::controllerEvent (1, 1, 127)); rig.run (.1);
    rig.send (MidiMessage::allNotesOff (1)); rig.run (.2);
    assert (rig.processor.performance.bend == 1 && rig.processor.performance.mod == 1);
    rig.send (on (69)); rig.send (MidiMessage::controllerEvent (7, 121, 0)); rig.run (.1);
    const auto pitch = contour (rig.run (.5), 69);
    assert (close (highest (pitch), 0, .01) && close (lowest (pitch), 0, .01));
}

std::vector<float> playWheels (int blockSize, double rate, float vibrato, bool modulate, bool routed = false)
{
    WaveProcessor p;
    if (routed)
        for (auto [id, value] : { std::pair { "mod1Source", 10.0f }, { "mod1Destination", 18.0f }, { "mod1Amount", 1.0f }, { "mod1Bipolar", 0.0f }, { "mod1Enabled", 1.0f },
                                  { "distOn", 1.0f }, { "distDrive", 0.0f }, { "distMix", 1.0f } }) set (p, id, value);
    for (auto [id, value] : { std::pair { "attack", .001f }, { "sustain", 1.0f }, { "cutoff", 18000.0f }, { "gain", -12.0f }, { "modWheelVibrato", vibrato } }) set (p, id, value);
    p.prepareToPlay (rate, blockSize);
    std::vector<float> out; const int total = (int) rate;
    for (int start = 0; start < total; start += blockSize)
    {
        const int n = std::min (blockSize, total - start);
        juce::AudioBuffer<float> audio (2, n); juce::MidiBuffer midi;
        auto at = [&] (double seconds, const MidiMessage& m) { const int i = (int) (seconds * rate); if (i >= start && i < start + n) midi.addEvent (m, i - start); };
        at (0, on (69));
        if (modulate) { at (.2, MidiMessage::pitchWheel (2, 12000)); at (.3, MidiMessage::controllerEvent (3, 1, 90)); at (.6, MidiMessage::pitchWheel (2, 3000)); }
        p.processBlock (audio, midi);
        out.insert (out.end(), audio.getReadPointer (0), audio.getReadPointer (0) + n);
    }
    return out;
}

void testBlockSizesRatesAndSilence()
{
    for (double rate : { 44100.0, 48000.0, 96000.0 })
    {
        const auto a = playWheels (64, rate, 50, true), b = playWheels (333, rate, 50, true);
        float difference = 0;
        for (size_t i = 0; i < a.size(); ++i) difference = std::max (difference, std::abs (a[i] - b[i]));
        assert (difference < 1.0e-3f);
        // No step larger than the steady note makes.
        const auto still = playWheels (64, rate, 50, false);
        const size_t from = (size_t) (rate * .1);
        assert (maxStep (a, from, a.size(), a[from - 1]) < 1.3f * maxStep (still, from, still.size(), still[from - 1]));
    }
    // The same on a global effect, which a block-wide wheel value would shift in time.
    const auto a = playWheels (64, 48000, 0, true, true), b = playWheels (1024, 48000, 0, true, true);
    float difference = 0;
    for (size_t i = 0; i < a.size(); ++i) difference = std::max (difference, std::abs (a[i] - b[i]));
    std::cout << "routed block difference " << difference << std::endl;
    assert (difference < 2.0e-3f);
    assert (playWheels (64, 48000, 50, false) == playWheels (64, 48000, 0, false)); // wheel at zero changes nothing
}

void route (Rig& rig, int destination, float amount)
{
    rig.set ("mod1Source", (float) bw::kModWheelSource); rig.set ("mod1Destination", (float) destination);
    rig.set ("mod1Amount", amount); rig.set ("mod1Bipolar", 0); rig.set ("mod1Enabled", 1); rig.set ("modWheelVibrato", 0);
}

void testModWheelRoutes()
{
    // Per voice: closing the filter.
    {
        Rig rig; route (rig, 12, -1);
        rig.send (on (69)); rig.run (.1);
        const auto open = rig.run (.3);
        rig.send (MidiMessage::controllerEvent (9, 1, 127)); rig.run (.1);
        const auto shut = rig.run (.3);
        assert (rms (shut, 0, shut.size()) < .1 * rms (open, 0, open.size()));
        assert (close (semitones (heard (open), 69), 0, .02));
    }
    // Global effects: drive, delay mix, reverb mix.
    for (auto [destination, enable] : { std::pair { 18, "distOn" }, { 19, "delayOn" }, { 20, "reverbOn" } })
    {
        auto render = [&, destination = destination, enable = enable] (bool wheel, bool routed)
        {
            Rig rig; route (rig, destination, routed ? 1.0f : 0.0f);
            rig.set (enable, 1); rig.set ("distDrive", 0); rig.set ("distMix", 1); rig.set ("delayMix", 0); rig.set ("reverbMix", 0);
            rig.send (on (69)); rig.run (.1);
            if (wheel) rig.send (MidiMessage::controllerEvent (1, 1, 127));
            return rig.run (1);
        };
        const auto dry = render (false, true), wet = render (true, true);
        double changed = 0; for (size_t i = 0; i < dry.size(); ++i) changed += std::pow (wet[i] - dry[i], 2);
        assert (std::sqrt (changed / (double) dry.size()) > .05 * rms (dry, 0, dry.size()));
        assert (render (true, false) == render (false, false));
        // The jump from 0 to 127 is smoothed: early steps do not exceed the settled sound's.
        assert (maxStep (wet, 0, 4800, wet[0]) < 1.3f * std::max (maxStep (wet, 4800, wet.size(), wet[4799]), maxStep (dry, 0, 4800, dry[0])));
    }
}

// How much a soft note is below a hard one: the whole velocity by default, nothing at 0.
void testVelocityAmount()
{
    // Two velocity layers of the same tone, the soft one twice as strong.
    bw::SampleBank layers;
    for (bool soft : { true, false })
    {
        auto tone = std::make_shared<bw::Sample>(); tone->rate = 48000; tone->data.resize (48000);
        for (size_t i = 0; i < tone->data.size(); ++i) tone->data[i] = (soft ? .5f : .25f) * (float) std::sin (juce::MathConstants<double>::twoPi * 220 * (double) i / 48000);
        tone->updateHash();
        bw::SampleZone zone; zone.rootKey = 57; zone.lowVel = soft ? 1 : 65; zone.highVel = soft ? 64 : 127;
        zone.sample = tone; zone.variants[0].sample = tone;
        layers.zones.push_back (zone);
    }
    enum Source { oscillator, sub, sample };
    auto level = [&] (float amount, float velocity, int mode, Source source)
    {
        Rig rig; rig.set ("velocityAmount", amount); rig.set ("voiceMode", (float) mode);
        if (source != oscillator) rig.set ("oscAOn", 0);
        if (source == sub) { rig.set ("subOn", 1); rig.set ("subLevel", .5f); }
        if (source == sample) { assert (rig.processor.setSampleBank (layers).isEmpty()); rig.set ("sampleOn", 1); rig.run (.1); }
        rig.send (on (57, velocity)); rig.run (.1);
        const auto audio = rig.run (.3);
        return rms (audio, 0, audio.size());
    };
    for (int mode : { 0, 1, 2 })
        for (auto source : { oscillator, sub, sample })
        {
            const double hard = level (1, 1, mode, source), soft = source == sample ? 2 : 1; // the soft layer still answers soft notes
            assert (hard > .001);
            assert (close (level (1, .25f, mode, source) / hard, soft * 32 / 127.0, .01)); // MIDI velocity is a whole number
            assert (close (level (.5f, .25f, mode, source) / hard, soft * (.5 + .5 * 32 / 127.0), .01));
            assert (close (level (0, .25f, mode, source) / hard, soft, .01) && close (level (0, 1, mode, source) / hard, 1, .001));
        }

    // Turning it during a note is smooth.
    Rig rig; rig.send (on (57, .25f)); rig.run (.1);
    const auto before = rig.run (.1);
    rig.set ("velocityAmount", 0);
    const auto after = rig.run (.2);
    assert (rms (after, 4800, after.size()) > 3 * rms (before, 0, before.size()));
    assert (maxStep (after, 0, 4800, before.back()) < 1.1f * maxStep (after, 4800, after.size(), after[4799]));

    // Velocity as a modulation source is not reduced.
    auto cut = [] (float velocity)
    {
        Rig r; r.set ("velocityAmount", 0); r.set ("cutoff", 200); r.set ("wtTable", 2);
        r.set ("mod1Source", 8); r.set ("mod1Destination", 12); r.set ("mod1Amount", .8f); r.set ("mod1Enabled", 1);
        r.send (on (57, velocity)); r.run (.1);
        const auto audio = r.run (.3);
        return rms (audio, 0, audio.size());
    };
    assert (cut (1) > 1.2 * cut (.1f));
}

void testWheelSettingsInState()
{
    WaveProcessor p;
    assert (get (p, "bendUp") == 2 && get (p, "bendDown") == 2 && get (p, "modWheelVibrato") == 50 && get (p, "velocityAmount") == 1);
    set (p, "bendUp", 7); set (p, "bendDown", 24); set (p, "modWheelVibrato", 20); set (p, "velocityAmount", .25f);
    set (p, "mod1Enabled", 1); set (p, "mod1Source", 10);
    juce::MemoryBlock saved; p.getStateInformation (saved);
    WaveProcessor q; q.setStateInformation (saved.getData(), (int) saved.getSize());
    assert (get (q, "bendUp") == 7 && get (q, "bendDown") == 24 && get (q, "modWheelVibrato") == 20 && get (q, "velocityAmount") == .25f && get (q, "mod1Source") == 10);

    // A project saved before the wheels: bend as before, vibrato off so recorded CC1 stays silent.
    auto old = p.apvts.copyState();
    for (auto id : { "bendUp", "bendDown", "modWheelVibrato", "velocityAmount" }) old.removeChild (old.getChildWithProperty ("id", id), nullptr);
    old.getChildWithProperty ("id", "mod1Source").setProperty ("value", 9, nullptr); // Env 2, the last source back then
    juce::MemoryBlock legacy; juce::AudioProcessor::copyXmlToBinary (*old.createXml(), legacy);
    q.setStateInformation (legacy.getData(), (int) legacy.getSize());
    assert (get (q, "bendUp") == 2 && get (q, "bendDown") == 2 && get (q, "modWheelVibrato") == 0 && get (q, "velocityAmount") == 1 && get (q, "mod1Source") == 9);
    const juce::TemporaryFile file (".bwpreset");
    assert (old.createXml()->writeTo (file.getFile()));
    WaveProcessor r; assert (r.loadPreset (file.getFile()) && get (r, "modWheelVibrato") == 0);

    for (int i = 0; i < (int) bw::factoryPresets().size(); i += 9) // recognised after reopening
    {
        p.loadFactoryPreset (i); p.getStateInformation (saved);
        q.setStateInformation (saved.getData(), (int) saved.getSize());
        assert (q.matchingFactoryPreset() == i);
    }
}

void testLastMessage()
{
    Rig rig;
    assert (rig.processor.lastMidiText().isEmpty());
    rig.send (MidiMessage::pitchWheel (2, 8192 + 1200)); rig.run (.01);
    assert (rig.processor.lastMidiText() == "Pitch bend / ch 2 / +1200");
    rig.send (MidiMessage::controllerEvent (16, 1, 64)); rig.send (MidiMessage::midiClock()); rig.run (.01);
    assert (rig.processor.lastMidiText() == "CC 1 / ch 16 / 64");
}

// Plays the app's part: opens what the choice asks for, then reports the result.
struct Inputs
{
    bw::MidiInputChoice choice;
    juce::StringArray available, enabled, broken;
    void poll()
    {
        for (const auto& id : choice.unplugged (available)) enabled.removeString (id);
        for (const auto& id : choice.update (available, enabled)) if (! broken.contains (id)) enabled.add (id);
        choice.settle (available, enabled);
    }
    bw::MidiInputChoice reopened() const { return { choice.mode(), choice.inputs() }; }
};

void testStandaloneMidiInputs()
{
    // Never chosen, as in settings with no MIDI input recorded: everything opens, now and later.
    Inputs fresh { { "", {} }, { "keys", "pads" }, {}, {} };
    fresh.poll();
    assert (fresh.enabled.size() == 2);
    fresh.available.add ("new"); fresh.poll();
    assert (fresh.enabled.contains ("new"));
    // Opened automatically is still not a choice after a restart.
    Inputs again { fresh.reopened(), { "keys", "other" }, { "keys" }, {} };
    again.poll();
    assert (again.enabled.contains ("other"));

    // Switching one off is a choice: it stays off, and unknown inputs no longer open by themselves.
    fresh.enabled.removeString ("pads"); fresh.poll(); fresh.poll();
    assert (! fresh.enabled.contains ("pads"));
    fresh.available.removeString ("keys"); fresh.poll();
    Inputs chosen { fresh.reopened(), { "pads", "unknown" }, {}, {} };
    chosen.poll();
    assert (chosen.enabled.isEmpty());
    chosen.available.add ("keys"); chosen.poll(); // a chosen controller connected later works
    assert (chosen.enabled == juce::StringArray ("keys"));

    // Unplugging closes the input, so plugging it back opens it again.
    chosen.available.removeString ("keys"); chosen.poll();
    assert (chosen.enabled.isEmpty());
    chosen.available.add ("keys"); chosen.poll();
    assert (chosen.enabled == juce::StringArray ("keys"));

    // All off survives a restart.
    Inputs off { { "", {} }, { "keys" }, {}, {} };
    off.poll(); off.enabled.clear(); off.poll();
    Inputs stillOff { off.reopened(), { "keys" }, {}, {} };
    stillOff.poll();
    assert (stillOff.enabled.isEmpty());

    // Settings from before this feature that name an input came from the user.
    Inputs legacy { { "", { "keys" } }, { "keys", "pads" }, {}, {} };
    legacy.poll();
    assert (legacy.enabled == juce::StringArray ("keys"));

    // An input held by another program fails to open; that is not the user's choice.
    Inputs busy { { "", {} }, { "keys", "busy" }, {}, { "busy" } };
    busy.poll(); busy.poll(); busy.available.add ("new"); busy.poll();
    assert (busy.enabled.contains ("new"));
}
}

int main()
{
   #ifdef _WIN32
    _set_error_mode (_OUT_TO_STDERR);
    _set_abort_behavior (0, _WRITE_ABORT_MSG | _CALL_REPORTFAULT);
   #endif
    juce::ScopedJuceInitialiser_GUI init;
    testStandaloneMidiInputs();
    testBendReachesEveryChannel();
    testModWheelAddsVibrato();
    testBendAndVibratoReachEverySource();
    testVoiceModesPedalAndGlide();
    testControllerReset();
    testBlockSizesRatesAndSilence();
    testModWheelRoutes();
    testVelocityAmount();
    testWheelSettingsInState();
    testLastMessage();
    std::cout << "ok: standalone MIDI inputs, bend, mod wheel vibrato and routes, velocity amount, state\n";
}
