#ifndef SPEECH_VOICE_HPP_
#define SPEECH_VOICE_HPP_

// Text to samples: an on-board speech model (sherpa-onnx), then a fixed-pitch robot tone mixed in.

#include <string>

#include "speech/player.hpp"
#include "speech/settings.hpp"

struct SherpaOnnxOfflineTts;

namespace speech {

// Loads the model once; say() returns the samples of one sentence.
class Voice : public Speaks {
public:
    explicit Voice(const VoiceSettings& settings, int threads = 4);
    ~Voice() override;
    Voice(const Voice&) = delete;
    Voice& operator=(const Voice&) = delete;

    Audio say(const std::string& text) override;

private:
    VoiceSettings settings_;
    const SherpaOnnxOfflineTts* tts_ = nullptr;
};

} // namespace speech

#endif // SPEECH_VOICE_HPP_
