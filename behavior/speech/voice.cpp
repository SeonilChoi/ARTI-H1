#include "speech/voice.hpp"

#include <cstring>
#include <filesystem>
#include <stdexcept>

#include "sherpa-onnx/c-api/c-api.h"

#include "speech/text.hpp"
#include "speech/tone.hpp"

namespace speech {

Voice::Voice(const VoiceSettings& settings, int threads) : settings_(settings) {
    const std::filesystem::path& dir = settings_.model_dir;
    const std::string duration_predictor = (dir / "duration_predictor.int8.onnx").string();
    const std::string text_encoder = (dir / "text_encoder.int8.onnx").string();
    const std::string vector_estimator = (dir / "vector_estimator.int8.onnx").string();
    const std::string vocoder = (dir / "vocoder.int8.onnx").string();
    const std::string tts_json = (dir / "tts.json").string();
    const std::string unicode_indexer = (dir / "unicode_indexer.bin").string();
    const std::string voice_style = (dir / "voice.bin").string();

    std::string missing;
    for (const std::string* file : {&duration_predictor, &text_encoder, &vector_estimator, &vocoder, &tts_json,
                                    &unicode_indexer, &voice_style}) {
        if (std::filesystem::is_regular_file(*file)) continue;
        if (!missing.empty()) missing += ", ";
        missing += std::filesystem::path(*file).filename().string();
    }
    if (!missing.empty()) {
        throw std::runtime_error("speech model files missing in " + dir.string() + ": " + missing);
    }

    SherpaOnnxOfflineTtsConfig config;
    std::memset(&config, 0, sizeof(config));
    config.model.supertonic.duration_predictor = duration_predictor.c_str();
    config.model.supertonic.text_encoder = text_encoder.c_str();
    config.model.supertonic.vector_estimator = vector_estimator.c_str();
    config.model.supertonic.vocoder = vocoder.c_str();
    config.model.supertonic.tts_json = tts_json.c_str();
    config.model.supertonic.unicode_indexer = unicode_indexer.c_str();
    config.model.supertonic.voice_style = voice_style.c_str();
    config.model.num_threads = threads;
    config.model.provider = "cpu";
    tts_ = SherpaOnnxCreateOfflineTts(&config);
    if (tts_ == nullptr) throw std::runtime_error("cannot load the speech model in " + dir.string());
}

Voice::~Voice() {
    if (tts_ != nullptr) SherpaOnnxDestroyOfflineTts(tts_);
}

Audio Voice::say(const std::string& text) {
    const std::string extra = "{\"lang\": \"" + pick_language(text, settings_.languages) + "\"}";
    SherpaOnnxGenerationConfig generation;
    std::memset(&generation, 0, sizeof(generation));
    generation.silence_scale = 0.2f;   // the library's own default
    generation.speed = static_cast<float>(settings_.speed);
    generation.sid = settings_.voice;
    generation.num_steps = settings_.steps;
    generation.extra = extra.c_str();

    const SherpaOnnxGeneratedAudio* generated =
        SherpaOnnxOfflineTtsGenerateWithConfig(tts_, text.c_str(), &generation, nullptr, nullptr);
    if (generated == nullptr) throw std::runtime_error("the speech model made no sound");
    Audio audio;
    audio.sample_rate = generated->sample_rate;
    if (generated->samples != nullptr && generated->n > 0) {
        audio.samples.assign(generated->samples, generated->samples + generated->n);
    }
    SherpaOnnxDestroyOfflineTtsGeneratedAudio(generated);
    audio.samples = mix_tone(audio.samples, audio.sample_rate, settings_.carrier_hz, settings_.carrier_mix);
    return audio;
}

} // namespace speech
