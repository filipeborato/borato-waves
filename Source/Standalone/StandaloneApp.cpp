// JUCE's default Standalone app, except that it opens MIDI inputs without a visit to the settings dialog.
#include <juce_audio_plugin_client/detail/juce_CheckSettingMacros.h>
#include <juce_audio_plugin_client/detail/juce_IncludeSystemHeaders.h>
#include <juce_audio_plugin_client/detail/juce_IncludeModuleHeaders.h>
#include <juce_gui_basics/native/juce_WindowsHooks_windows.h>
#include <juce_audio_plugin_client/detail/juce_PluginUtilities.h>
#include <juce_audio_devices/juce_audio_devices.h>
#include <juce_gui_extra/juce_gui_extra.h>
#include <juce_audio_utils/juce_audio_utils.h>
#include <juce_audio_plugin_client/Standalone/juce_StandaloneFilterWindow.h>
#include "MidiInputChoice.h"

namespace
{
class MidiInputs : private juce::Timer
{
public:
    MidiInputs (juce::AudioDeviceManager& d, juce::PropertySet& s, const juce::StringArray& legacyInputs)
        : devices (d), settings (s),
          choice (s.getValue (kMode), s.containsKey (kMode) ? juce::StringArray::fromLines (s.getValue (kInputs)) : legacyInputs)
    {
        poll ();
        startTimer (500);
    }
    ~MidiInputs () override { stopTimer (); poll (); } // keeps a choice made just before quitting

private:
    void timerCallback () override { poll (); }
    void poll ()
    {
        juce::StringArray available;
        for (const auto& device : juce::MidiInput::getAvailableDevices ()) available.add (device.identifier);
        auto enabled = [&]
        {
            juce::StringArray ids;
            for (const auto& id : available) if (devices.isMidiInputDeviceEnabled (id)) ids.add (id);
            return ids;
        };
        for (const auto& id : choice.unplugged (available)) devices.setMidiInputDeviceEnabled (id, false);
        for (const auto& id : choice.update (available, enabled ())) devices.setMidiInputDeviceEnabled (id, true);
        choice.settle (available, enabled ());
        settings.setValue (kMode, choice.mode ());
        settings.setValue (kInputs, choice.inputs ().joinIntoString ("\n"));
    }
    static constexpr const char* kMode = "midiInputMode";
    static constexpr const char* kInputs = "midiInputs";
    juce::AudioDeviceManager& devices;
    juce::PropertySet& settings;
    bw::MidiInputChoice choice;
};

class StandaloneApp final : public juce::JUCEApplication
{
public:
    StandaloneApp ()
    {
        // Same location as JUCE's default app, so existing settings are kept.
        juce::PropertiesFile::Options options;
        options.applicationName = juce::CharPointer_UTF8 (JucePlugin_Name);
        options.filenameSuffix = ".settings";
        options.osxLibrarySubFolder = "Application Support";
       #if JUCE_LINUX || JUCE_BSD
        options.folderName = "~/.config";
       #endif
        properties.setStorageParameters (options);
    }
    const juce::String getApplicationName () override { return juce::CharPointer_UTF8 (JucePlugin_Name); }
    const juce::String getApplicationVersion () override { return JucePlugin_VersionString; }
    bool moreThanOneInstanceAllowed () override { return true; }

    void initialise (const juce::String&) override
    {
        auto& settings = *properties.getUserSettings ();
        // JUCE reopens the inputs listed here whenever any device changes, even ones switched off since. Take them
        // out so that only MidiInputs opens inputs.
        juce::StringArray legacyInputs;
        audioSetup = settings.getXmlValue ("audioSetup");
        if (audioSetup != nullptr)
        {
            for (auto* input : audioSetup->getChildWithTagNameIterator ("MIDIINPUT")) legacyInputs.add (input->getStringAttribute ("identifier"));
            audioSetup->deleteAllChildElementsWithTagName ("MIDIINPUT");
            settings.setValue ("audioSetup", audioSetup.get ());
        }
        auto holder = std::make_unique<juce::StandalonePluginHolder> (&settings, false);
        auto& devices = holder->deviceManager;
        startType = devices.getCurrentAudioDeviceType (); startSetup = devices.getAudioDeviceSetup ();
        if (juce::Desktop::getInstance ().getDisplays ().displays.isEmpty ()) headless = std::move (holder);
        else
        {
            window = std::make_unique<juce::StandaloneFilterWindow> (getApplicationName (),
                juce::LookAndFeel::getDefaultLookAndFeel ().findColour (juce::ResizableWindow::backgroundColourId), std::move (holder));
            window->setVisible (true);
        }
        midiInputs = std::make_unique<MidiInputs> (devices, settings, legacyInputs);
    }
    void shutdown () override
    {
        midiInputs = nullptr;
        auto* holder = window != nullptr ? window->pluginHolder.get () : headless.get ();
        const bool audioUnchanged = holder != nullptr && holder->deviceManager.getCurrentAudioDeviceType () == startType
            && holder->deviceManager.getAudioDeviceSetup () == startSetup;
        headless = nullptr;
        window = nullptr;
        // Opening a MIDI input makes JUCE save the audio device in use. Unless the user changed it, keep the saved one:
        // it may be an interface that was only missing this time.
        if (audioUnchanged)
        {
            if (audioSetup != nullptr) properties.getUserSettings ()->setValue ("audioSetup", audioSetup.get ());
            else properties.getUserSettings ()->removeValue ("audioSetup");
        }
        properties.saveIfNeeded ();
    }
    void systemRequestedQuit () override
    {
        if (headless != nullptr) headless->savePluginState ();
        if (window != nullptr) window->pluginHolder->savePluginState ();
        if (juce::ModalComponentManager::getInstance ()->cancelAllModalComponents ())
            juce::Timer::callAfterDelay (100, [] { if (auto* app = JUCEApplicationBase::getInstance ()) app->systemRequestedQuit (); });
        else quit ();
    }

private:
    juce::ApplicationProperties properties;
    std::unique_ptr<juce::XmlElement> audioSetup; // as saved before this run, without MIDI inputs
    juce::String startType;
    juce::AudioDeviceManager::AudioDeviceSetup startSetup;
    std::unique_ptr<juce::StandaloneFilterWindow> window;
    std::unique_ptr<juce::StandalonePluginHolder> headless;
    std::unique_ptr<MidiInputs> midiInputs;
};
}

JUCE_CREATE_APPLICATION_DEFINE (StandaloneApp)
