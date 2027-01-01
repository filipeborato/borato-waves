// Performance controls.
#include "Rig.h"
#include "Standalone/MidiInputChoice.h"
#include <iostream>
#ifdef _WIN32
#include <cstdlib>
#include <stdlib.h>
#endif

namespace
{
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
    std::cout << "ok: standalone MIDI inputs\n";
}
