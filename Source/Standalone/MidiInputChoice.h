#pragma once
#include <juce_core/juce_core.h>
#include <map>

namespace bw
{
// Which MIDI inputs the Standalone opens. Until the user switches one on or off in the settings, every input is
// opened, including those connected later. After that only the chosen ones are. No device access here: the app
// polls the devices and passes their identifiers in.
class MidiInputChoice
{
public:
    // mode is the saved value, empty in settings written before this existed. Inputs enabled in such settings
    // could only have been enabled by hand, so they count as a choice.
    MidiInputChoice (const juce::String& mode, const juce::StringArray& saved)
        : explicitChoice (mode == "chosen" || (mode.isEmpty () && ! saved.isEmpty ())), chosen (saved) {}

    // Open inputs that were unplugged. Close them before update(): a stale handle stays silent after replugging.
    juce::StringArray unplugged (const juce::StringArray& available) const
    {
        juce::StringArray ids;
        for (const auto& [id, isOpen] : opened) if (isOpen && ! available.contains (id)) ids.add (id);
        return ids;
    }

    // Detects what the user changed since settle() and returns the inputs to open now.
    juce::StringArray update (const juce::StringArray& available, const juce::StringArray& enabled)
    {
        bool changed = false;
        for (const auto& id : available)
            if (const auto known = opened.find (id); known != opened.end ())
                changed |= known->second != enabled.contains (id);
        if (changed)
        {
            explicitChoice = true;
            for (const auto& id : available) chosen.removeString (id); // disconnected inputs keep their choice
        }
        juce::StringArray toOpen;
        for (const auto& id : available)
        {
            if (enabled.contains (id)) chosen.addIfNotAlreadyThere (id);
            else if (opened.count (id) == 0 && (! explicitChoice || chosen.contains (id))) toOpen.add (id);
        }
        return toOpen;
    }
    // Call after opening. An input that failed to open is recorded as closed, not mistaken for a choice.
    void settle (const juce::StringArray& available, const juce::StringArray& enabled)
    {
        opened.clear ();
        for (const auto& id : available)
        {
            opened[id] = enabled.contains (id);
            if (opened[id]) chosen.addIfNotAlreadyThere (id);
        }
    }
    juce::String mode () const { return explicitChoice ? "chosen" : "auto"; }
    const juce::StringArray& inputs () const { return chosen; }

private:
    bool explicitChoice;
    juce::StringArray chosen;
    std::map<juce::String, bool> opened;
};
}
