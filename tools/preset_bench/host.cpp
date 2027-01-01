// One VST3 instrument in one process: plays a performance into a WAV file, or opens the editor to capture a state.
// bench.py starts it once per render, so a plugin that crashes or hangs costs only that render.
#include <juce_audio_utils/juce_audio_utils.h>
#include <cmath>
#include <cstdio>
#ifdef _WIN32
#include <windows.h>
#include <shellapi.h>
#endif

using namespace juce;

namespace
{
// A performance line is "<seconds> midi <status> <data1> <data2>" or "<seconds> param <value|default> <name>".
struct Event { double time = 0; bool isParameter = false, toDefault = false; MidiMessage midi; String name; float value = 0; };

[[noreturn]] void fail (const String& message)
{
    std::fprintf (stderr, "%s\n", message.toRawUTF8());
    std::fflush (stderr);
    std::_Exit (1); // a plugin in a bad state may not survive normal destruction
}
File fileArgument (const String& path) { return File::getCurrentWorkingDirectory().getChildFile (path); }

std::vector<Event> readPerformance (const File& file)
{
    std::vector<Event> events;
    StringArray lines; file.readLines (lines);
    for (const auto& line : lines)
    {
        const auto words = StringArray::fromTokens (line, " ", "");
        if (words.size() < 4) continue;
        Event e; e.time = words[0].getDoubleValue();
        if (words[1] == "midi") e.midi = MidiMessage (words[2].getIntValue(), words[3].getIntValue(), words[4].getIntValue());
        else if (words[1] == "param")
        {
            e.isParameter = true; e.toDefault = words[2] == "default"; e.value = words[2].getFloatValue();
            e.name = words.joinIntoString (" ", 3);
        }
        else fail ("bad performance line: " + line);
        events.push_back (e);
    }
    if (events.empty()) fail ("empty performance: " + file.getFullPathName());
    std::stable_sort (events.begin(), events.end(), [] (const Event& a, const Event& b) { return a.time < b.time; });
    return events;
}

struct Options { double rate = 48000, bpm = 120, settle = 2, tail = 12; int block = 256; };
struct Take { AudioBuffer<float> audio; bool truncated = true; }; // truncated: still sounding at the longest tail allowed

struct PlayHead : AudioPlayHead
{
    double bpm = 120, rate = 48000; int64 position = 0;
    Optional<PositionInfo> getPosition() const override
    {
        PositionInfo info;
        info.setIsPlaying (true); info.setBpm (bpm); info.setTimeSignature (TimeSignature { 4, 4 });
        info.setTimeInSamples (position); info.setTimeInSeconds ((double) position / rate);
        info.setPpqPosition ((double) position / rate * bpm / 60);
        return info;
    }
};

std::unique_ptr<AudioPluginInstance> load (const File& plugin, const Options& o, PluginDescription& found)
{
    VST3PluginFormat format;
    OwnedArray<PluginDescription> types;
    format.findAllTypesForFile (types, plugin.getFullPathName());
    for (auto* type : types) // Serum ships an effect beside the instrument
        if (type->isInstrument)
        {
            found = *type;
            AudioPluginFormatManager manager; manager.addFormat (std::make_unique<VST3PluginFormat>());
            String error;
            auto instance = manager.createPluginInstance (*type, o.rate, o.block, error);
            if (instance == nullptr) fail ("could not open plugin: " + error);
            return instance;
        }
    fail ("no VST3 instrument in " + plugin.getFullPathName());
}

// Accepts a state saved here, or the bare component state that preset_bench_export writes.
void restore (AudioPluginInstance& plugin, const File& file)
{
    MemoryBlock state;
    if (! file.loadFileAsData (state) || state.isEmpty()) fail ("could not read state: " + file.getFullPathName());
    const auto wrapped = AudioProcessor::getXmlFromBinary (state.getData(), (int) state.getSize());
    if (wrapped == nullptr || ! wrapped->hasTagName ("VST3PluginState"))
    {
        XmlElement xml ("VST3PluginState");
        xml.createNewChildElement ("IComponent")->addTextElement (state.toBase64Encoding());
        state.reset();
        AudioProcessor::copyXmlToBinary (xml, state);
    }
    plugin.setStateInformation (state.getData(), (int) state.getSize());
}

// Plays the performance and its tail; the result is not normalised.
Take render (AudioPluginInstance& plugin, const std::vector<Event>& events, const Options& o)
{
    PlayHead head; head.bpm = o.bpm; head.rate = o.rate;
    plugin.setPlayHead (&head);
    plugin.prepareToPlay (o.rate, o.block);
    AudioBuffer<float> buffer (jmax (2, plugin.getTotalNumInputChannels(), plugin.getTotalNumOutputChannels()), o.block);
    MidiBuffer midi;
    // Samples and tables load in the background. A fixed number of silent blocks keeps renders repeatable.
    for (int i = 0; i < (int) (o.settle * 100); ++i)
    {
        buffer.clear(); midi.clear(); plugin.processBlock (buffer, midi);
        MessageManager::getInstance()->runDispatchLoopUntil (10);
    }
    std::map<String, std::pair<AudioProcessorParameter*, float>> parameters; // with the value the preset gave it
    for (const auto& e : events)
        if (e.isParameter && parameters.count (e.name) == 0)
        {
            for (auto* p : plugin.getParameters()) if (p->getName (128) == e.name) { parameters[e.name] = { p, p->getValue() }; break; }
            if (parameters.count (e.name) == 0) fail ("no parameter named " + e.name);
        }

    const int64 last = (int64) (events.back().time * o.rate), limit = last + (int64) (o.tail * o.rate);
    Take take; auto& out = take.audio; out.setSize (2, (int) limit + o.block);
    size_t next = 0; float peak = 0; int written = 0, quiet = 0;
    for (int64 start = 0; start < limit; start += o.block)
    {
        buffer.clear(); midi.clear(); head.position = start;
        for (; next < events.size() && (int64) (events[next].time * o.rate) < start + o.block; ++next)
        {
            const auto& e = events[next];
            if (e.isParameter) parameters[e.name].first->setValue (e.toDefault ? parameters[e.name].second : e.value);
            else midi.addEvent (e.midi, (int) ((int64) (e.time * o.rate) - start));
        }
        plugin.processBlock (buffer, midi);
        for (int ch = 0; ch < 2; ++ch)
            out.copyFrom (ch, (int) start, buffer, jmin (ch, jmax (1, plugin.getTotalNumOutputChannels()) - 1), 0, o.block);
        written = (int) start + o.block;
        const float level = jmax (out.getMagnitude (0, (int) start, o.block), out.getMagnitude (1, (int) start, o.block));
        if (! std::isfinite (level)) fail ("output is not finite");
        peak = jmax (peak, level);
        quiet = level < peak * 1.0e-4f ? quiet + o.block : 0;
        if (start > last && quiet > (int) (o.rate * 1.5)) { take.truncated = false; break; } // longer than any echo gap
    }
    plugin.releaseResources();
    plugin.setPlayHead (nullptr);
    out.setSize (2, written, true);
    return take;
}

void writeWav (const File& file, const AudioBuffer<float>& audio, double rate)
{
    file.deleteFile();
    std::unique_ptr<OutputStream> stream = file.createOutputStream();
    if (stream == nullptr) fail ("could not write " + file.getFullPathName());
    WavAudioFormat wav;
    auto writer = wav.createWriterFor (stream, AudioFormatWriterOptions().withSampleRate (rate).withNumChannels (2).withBitsPerSample (32)
                                                   .withSampleFormat (AudioFormatWriterOptions::SampleFormat::floatingPoint));
    if (writer == nullptr || ! writer->writeFromAudioSampleBuffer (audio, 0, audio.getNumSamples())) fail ("could not write " + file.getFullPathName());
}

// The plugin's own editor over a keyboard, playing through the default audio device, and a button to keep the sound.
struct CaptureWindow : DocumentWindow
{
    struct Content : Component
    {
        Content (AudioPluginInstance& p, MidiKeyboardState& state) : editor (p.createEditorIfNeeded()), keys (state, MidiKeyboardComponent::horizontalKeyboard)
        {
            if (editor == nullptr) fail ("the plugin has no editor");
            addAndMakeVisible (*editor); addAndMakeVisible (keys); addAndMakeVisible (keep);
            keep.setButtonText ("Keep this preset");
            setSize (jmax (600, editor->getWidth()), editor->getHeight() + 110);
        }
        void resized() override
        {
            auto area = getLocalBounds();
            keep.setBounds (area.removeFromBottom (40).reduced (6)); keys.setBounds (area.removeFromBottom (70));
        }
        void childBoundsChanged (Component* c) override { if (c == editor.get()) setSize (jmax (600, editor->getWidth()), editor->getHeight() + 110); }
        std::unique_ptr<AudioProcessorEditor> editor;
        MidiKeyboardComponent keys;
        TextButton keep;
    };
    CaptureWindow (AudioPluginInstance& p, MidiKeyboardState& state, const String& title) : DocumentWindow (title, Colours::darkgrey, closeButton)
    {
        setUsingNativeTitleBar (true);
        auto* content = new Content (p, state);
        content->keep.onClick = [this] { kept = done = true; };
        setContentOwned (content, true);
        centreWithSize (getWidth(), getHeight());
        setVisible (true);
    }
    void closeButtonPressed() override { done = true; }
    bool done = false, kept = false;
};

bool capture (AudioPluginInstance& plugin, const String& title)
{
    AudioDeviceManager devices; AudioProcessorPlayer player; MidiKeyboardState keys;
    devices.initialiseWithDefaultDevices (0, 2);
    for (const auto& input : MidiInput::getAvailableDevices()) devices.setMidiInputDeviceEnabled (input.identifier, true);
    player.setProcessor (&plugin);
    devices.addAudioCallback (&player); devices.addMidiInputDeviceCallback ({}, &player);
    keys.addListener (&player.getMidiMessageCollector());
    bool kept = false;
    {
        CaptureWindow window (plugin, keys, title);
        while (! window.done) MessageManager::getInstance()->runDispatchLoopUntil (50);
        kept = window.kept;
    }
    keys.removeListener (&player.getMidiMessageCollector());
    devices.removeMidiInputDeviceCallback ({}, &player); devices.removeAudioCallback (&player);
    player.setProcessor (nullptr);
    return kept;
}
}

int main (int argc, char** argv)
{
   #ifdef _WIN32
    SetErrorMode (SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX); // a crash must end the process, not open a window
   #endif
    ScopedJuceInitialiser_GUI init;
   #ifdef _WIN32
    int wideCount = 0; // argv loses accents in paths
    auto** wide = CommandLineToArgvW (GetCommandLineW(), &wideCount);
    const ArgumentList args (argv[0], StringArray (wide + 1, wideCount - 1));
    LocalFree (wide);
   #else
    const ArgumentList args (argc, argv);
   #endif
    auto option = [&] (const char* name, double fallback) { const auto v = args.getValueForOption (name); return v.isEmpty() ? fallback : v.getDoubleValue(); };
    const auto mode = argc > 1 ? String (argv[1]) : String();
    if ((mode != "render" && mode != "capture") || ! args.containsOption ("--plugin") || ! args.containsOption ("--events") || ! args.containsOption ("--out"))
        fail ("usage: preset_bench_host render|capture --plugin=X.vst3 --events=performance.txt --out=sound.wav [--state=file] [--rate= --block= --bpm= --settle= --tail=]");
    Options o;
    o.rate = option ("--rate", o.rate); o.block = (int) option ("--block", o.block); o.bpm = option ("--bpm", o.bpm);
    o.settle = option ("--settle", o.settle); o.tail = option ("--tail", o.tail);
    if (o.rate < 8000 || o.block < 1 || o.bpm <= 0) fail ("bad rate, block or tempo");

    const auto events = readPerformance (fileArgument (args.getValueForOption ("--events")));
    PluginDescription description;
    auto plugin = load (fileArgument (args.getValueForOption ("--plugin")), o, description);
    const auto state = args.getValueForOption ("--state");
    if (mode == "capture")
    {
        if (state.isEmpty()) fail ("capture needs --state");
        if (! capture (*plugin, description.name + " - choose a preset")) { std::fprintf (stderr, "cancelled\n"); std::fflush (stderr); std::_Exit (3); }
        MemoryBlock data; plugin->getStateInformation (data);
        if (data.isEmpty() || ! fileArgument (state).replaceWithData (data.getData(), data.getSize())) fail ("could not save the state");
    }
    else if (state.isNotEmpty()) restore (*plugin, fileArgument (state));

    const auto take = render (*plugin, events, o);
    writeWav (fileArgument (args.getValueForOption ("--out")), take.audio, o.rate);
    std::printf ("{\"plugin\": %s, \"version\": %s, \"truncated\": %s}\n", JSON::toString (description.name).toRawUTF8(),
                 JSON::toString (description.version).toRawUTF8(), take.truncated ? "true" : "false");
    std::fflush (stdout);
    std::_Exit (0); // some plugins crash while unloading, after the work is done
}
