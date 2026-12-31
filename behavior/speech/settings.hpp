#ifndef SPEECH_SETTINGS_HPP_
#define SPEECH_SETTINGS_HPP_

// Voice settings of the speaker program (config/speech.yaml).

#include <filesystem>
#include <string>
#include <vector>

namespace speech {

struct VoiceSettings {
    std::filesystem::path model_dir;                  // absolute
    int voice = 7;                                    // preset number in the model
    double speed = 1.0;
    int steps = 8;                                    // quality steps of the model; fewer is faster
    double carrier_hz = 110.0;                        // fixed pitch of the robot tone
    double carrier_mix = 0.5;                         // 0 = natural voice only, 1 = robot tone only
    std::vector<std::string> languages{"ko", "en"};   // one language per sentence, picked from the text
    int max_length = 200;                             // longer text is dropped
};

// Reads the file; every key must be there. model_dir is taken relative to the file's folder.
VoiceSettings load_settings(const std::filesystem::path& path);

} // namespace speech

#endif // SPEECH_SETTINGS_HPP_
