// Writes the state of every factory preset, as a host would save it, plus an index.
#include "PluginProcessor.h"
#include <cstdio>

int main (int argc, char** argv)
{
    juce::ScopedJuceInitialiser_GUI init;
    if (argc != 2) { std::fprintf (stderr, "usage: preset_bench_export <directory>\n"); return 2; }
    const juce::File directory (juce::File::getCurrentWorkingDirectory().getChildFile (juce::String (argv[1])));
    if (directory.createDirectory().failed()) return 1;
    juce::Array<juce::var> index;
    for (int i = 0; i < (int) bw::factoryPresets().size(); ++i)
    {
        const auto& preset = bw::factoryPresets()[(size_t) i];
        WaveProcessor processor;
        processor.loadFactoryPreset (i);
        juce::MemoryBlock state;
        processor.getStateInformation (state);
        const auto file = juce::File::createLegalFileName (preset.name) + ".state";
        if (! directory.getChildFile (file).replaceWithData (state.getData(), state.getSize())) return 1;
        auto* entry = new juce::DynamicObject();
        entry->setProperty ("name", preset.name);
        entry->setProperty ("category", preset.category);
        entry->setProperty ("modWheel", preset.modWheel);
        entry->setProperty ("file", file);
        index.add (entry);
    }
    return directory.getChildFile ("index.json").replaceWithText (juce::JSON::toString (index)) ? 0 : 1;
}
