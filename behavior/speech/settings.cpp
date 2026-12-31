#include "speech/settings.hpp"

#include <stdexcept>

#include <yaml-cpp/yaml.h>

namespace speech {

namespace {

template <typename T>
T read(const YAML::Node& raw, const std::string& key) {
    const YAML::Node value = raw[key];
    if (!value.IsDefined() || value.IsNull()) throw std::runtime_error("speech config: key missing: " + key);
    return value.as<T>();
}

} // namespace

VoiceSettings load_settings(const std::filesystem::path& path) {
    const std::filesystem::path file = std::filesystem::weakly_canonical(std::filesystem::absolute(path));
    const YAML::Node raw = YAML::LoadFile(file.string());
    VoiceSettings s;
    s.model_dir = std::filesystem::weakly_canonical(file.parent_path() / read<std::string>(raw, "model_dir"));
    s.voice = read<int>(raw, "voice");
    s.speed = read<double>(raw, "speed");
    s.steps = read<int>(raw, "steps");
    s.carrier_hz = read<double>(raw, "carrier_hz");
    s.carrier_mix = read<double>(raw, "carrier_mix");
    s.languages = read<std::vector<std::string>>(raw, "languages");
    s.max_length = read<int>(raw, "max_length");
    return s;
}

} // namespace speech
