// speech: the robot's speaker program.
//
// Subscribes to /humanoid/speech and says each sentence, one at a time. It runs where the speaker is: on the
// on-board computer of the robot. It never moves the robot.
//
//   --config FILE     voice settings (default: config/speech.yaml of this package's source folder)
//   --model_dir DIR   overrides model_dir of the config
//   --wav_dir DIR     write wav files here instead of playing
//   --test TEXT       say this once and exit (no topic needed)

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <filesystem>
#include <memory>
#include <string>
#include <vector>

#include "humanoid_interfaces/msg/speech.hpp"
#include "rclcpp/rclcpp.hpp"

#include "speech/player.hpp"
#include "speech/settings.hpp"
#include "speech/text.hpp"
#include "speech/voice.hpp"

namespace {

// Message version this node speaks: peers talk only when the major versions match.
constexpr std::uint16_t kI3Major = 1;

struct Options {
    std::string config = SPEECH_DEFAULT_CONFIG;
    std::string model_dir;
    std::string wav_dir;
    std::string test;
    bool has_test = false;
};

bool parse(const std::vector<std::string>& args, Options& options) {
    for (std::size_t i = 1; i < args.size(); ++i) {
        const std::string& name = args[i];
        if (i + 1 >= args.size()) return false;
        const std::string& value = args[++i];
        if (name == "--config") {
            options.config = value;
        } else if (name == "--model_dir") {
            options.model_dir = value;
        } else if (name == "--wav_dir") {
            options.wav_dir = value;
        } else if (name == "--test") {
            options.test = value;
            options.has_test = true;
        } else {
            return false;
        }
    }
    return true;
}

int run(const Options& options) {
    speech::VoiceSettings settings = speech::load_settings(options.config);
    if (!options.model_dir.empty()) {
        settings.model_dir = std::filesystem::weakly_canonical(std::filesystem::absolute(options.model_dir));
    }
    std::filesystem::path out_dir;
    if (!options.wav_dir.empty()) {
        out_dir = std::filesystem::weakly_canonical(std::filesystem::absolute(options.wav_dir));
        std::filesystem::create_directories(out_dir);
    }
    speech::SpeechQueue speaker(std::make_shared<speech::Voice>(settings), settings.max_length, out_dir);

    if (options.has_test) {
        speaker.put(options.test);
        if (!speaker.close()) std::_Exit(0);   // still speaking after the wait: leave without waiting longer
        return 0;
    }

    auto node = std::make_shared<rclcpp::Node>("speech");
    std::int64_t last_seq = -1;
    // Takes best-effort or reliable publishers, like the other subscriptions of the robot's link
    auto subscription = node->create_subscription<humanoid_interfaces::msg::Speech>(
        "/humanoid/speech", rclcpp::QoS(rclcpp::KeepLast(10)).best_effort(),
        [&speaker, &last_seq](humanoid_interfaces::msg::Speech::ConstSharedPtr m) {
            if (m->major != kI3Major || static_cast<std::int64_t>(m->seq) == last_seq) return;
            if (!speech::valid_utf8(m->text)) return;
            last_seq = m->seq;
            speaker.put(m->text);
        });

    char ready[160];
    std::snprintf(ready, sizeof(ready), "speaker ready on /humanoid/speech (voice %d, %g Hz tone)", settings.voice,
                  settings.carrier_hz);
    speech::say_line(ready);

    rclcpp::spin(node);   // until Ctrl-C
    subscription.reset();
    node.reset();
    if (!speaker.close(5.0)) std::_Exit(0);
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    const std::vector<std::string> args = rclcpp::init_and_remove_ros_arguments(argc, argv);
    Options options;
    if (!parse(args, options)) {
        std::fprintf(stderr, "usage: speech [--config FILE] [--model_dir DIR] [--wav_dir DIR] [--test TEXT]\n");
        rclcpp::shutdown();
        return 2;
    }
    int code = 1;
    try {
        code = run(options);
    } catch (const std::exception& e) {
        std::fprintf(stderr, "speech: %s\n", e.what());
    }
    rclcpp::shutdown();
    return code;
}
