// Host-only test of the speaker program's plain part: text checks, robot tone, wav file, queue, config.

#include <algorithm>
#include <cmath>
#include <complex>
#include <cstddef>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>

#include "speech/player.hpp"
#include "speech/settings.hpp"
#include "speech/text.hpp"
#include "speech/tone.hpp"
#include "tests/check.hpp"

namespace {

const double kPi = 3.14159265358979323846;

bool near(double a, double b, double eps) { return std::abs(a - b) < eps; }

double peak(const std::vector<float>& v) {
    double top = 0.0;
    for (const float value : v) top = std::max(top, std::abs(static_cast<double>(value)));
    return top;
}

// Gain of the sections at hz.
double gain_at(const speech::Biquad* sections, std::size_t count, double hz, double sr) {
    const std::complex<double> z1 = std::polar(1.0, -2.0 * kPi * hz / sr);
    std::complex<double> h(1.0, 0.0);
    for (std::size_t i = 0; i < count; ++i) {
        const speech::Biquad& q = sections[i];
        h *= (q.b0 + q.b1 * z1 + q.b2 * z1 * z1) / (1.0 + q.a1 * z1 + q.a2 * z1 * z1);
    }
    return std::abs(h);
}

std::filesystem::path fresh_dir(const std::string& name) {
    const std::filesystem::path dir = std::filesystem::temp_directory_path() / name;
    std::filesystem::remove_all(dir);
    std::filesystem::create_directories(dir);
    return dir;
}

// Korean text is written as escapes: the code holds no Korean
void test_one_language_per_sentence() {
    CHECK(speech::pick_language("\ubc30\ud130\ub9ac\uac00 \ubd80\uc871\ud569\ub2c8\ub2e4.") == "ko");
    CHECK(speech::pick_language("Battery is low.") == "en");
    CHECK(speech::pick_language("ARTI \uc785\ub2c8\ub2e4") == "ko");
    CHECK(speech::pick_language("hello", {"ko"}) == "ko");
}

void test_text_checks() {
    CHECK(speech::clean_text("  two \n words ") == "two words");
    CHECK(speech::clean_text(" \t\n ").empty());
    CHECK(speech::clean_text("a\u3000b\u00a0c") == "a b c");
    CHECK_EQ(speech::text_length("abc"), 3u);
    CHECK_EQ(speech::text_length("\uc785\ub2c8\ub2e4"), 3u);   // characters, not bytes
    CHECK(speech::valid_utf8("ARTI \uc785\ub2c8\ub2e4"));
    CHECK(!speech::valid_utf8("\xff"));
    CHECK(!speech::valid_utf8("\xec\x9e"));                    // cut in the middle of a character
}

void test_filters() {
    // Low-pass at a quarter of the sample rate: the textbook coefficients
    const speech::Biquad low = speech::butter_lowpass(250.0, 1000.0);
    CHECK(near(low.b0, 0.29289322, 1e-7));
    CHECK(near(low.b1, 0.58578644, 1e-7));
    CHECK(near(low.b2, 0.29289322, 1e-7));
    CHECK(near(low.a1, 0.0, 1e-9));
    CHECK(near(low.a2, 0.17157288, 1e-7));

    // Band-pass: nothing at 0 Hz, down by 3 dB at both edges, full level between them
    const double sr = 16000.0;
    const std::array<speech::Biquad, 2> band = speech::butter_bandpass(500.0, 1000.0, sr);
    const double middle = sr / kPi * std::atan(std::sqrt(std::tan(kPi * 500.0 / sr) * std::tan(kPi * 1000.0 / sr)));
    CHECK(near(gain_at(band.data(), 2, 0.0, sr), 0.0, 1e-9));
    CHECK(near(gain_at(band.data(), 2, 500.0, sr), std::sqrt(0.5), 1e-6));
    CHECK(near(gain_at(band.data(), 2, 1000.0, sr), std::sqrt(0.5), 1e-6));
    CHECK(near(gain_at(band.data(), 2, middle, sr), 1.0, 1e-6));

    // An impulse through one section gives its coefficients back
    const std::vector<double> y = speech::sos_filter(&low, 1, {1.0, 0.0, 0.0});
    CHECK(near(y[0], low.b0, 1e-12));
    CHECK(near(y[1], low.b1 - low.a1 * y[0], 1e-12));
    CHECK(near(y[2], low.b2 - low.a1 * y[1] - low.a2 * y[0], 1e-12));
}

void test_tone_keeps_length_and_level() {
    const int sr = 16000;
    std::vector<float> x(static_cast<std::size_t>(sr));
    for (std::size_t i = 0; i < x.size(); ++i) {
        const double t = static_cast<double>(i) / sr;
        x[i] = t > 0.2 ? static_cast<float>(0.3 * std::sin(2.0 * kPi * 200.0 * t)) : 0.0f;
    }
    for (const double mix : {0.0, 0.5, 1.0}) {
        const std::vector<float> y = speech::mix_tone(x, sr, 110.0, mix);
        CHECK_EQ(y.size(), x.size());
        CHECK(std::all_of(y.begin(), y.end(), [](float value) { return std::isfinite(value); }));
        CHECK(near(peak(y), 0.89, 1e-3));
    }
    const std::vector<float> mixed = speech::mix_tone(x, sr, 110.0, 0.5);
    const std::vector<float> natural = speech::mix_tone(x, sr, 110.0, 0.0);
    double apart = 0.0;
    for (std::size_t i = 0; i < x.size(); ++i) {
        apart = std::max(apart, std::abs(static_cast<double>(mixed[i]) - static_cast<double>(natural[i])));
    }
    CHECK(apart > 1e-3);
    CHECK(mixed == speech::mix_tone(x, sr, 110.0, 0.5));   // the same sound on every call
    CHECK(speech::mix_tone({}, sr, 110.0, 0.5).empty());
}

void test_wav_file() {
    const std::filesystem::path dir = fresh_dir("test_speech_wav");
    const std::filesystem::path path = dir / "x.wav";
    speech::write_wav(path, {0.0f, 1.0f, -1.0f, 2.0f, 0.5f}, 16000);
    std::ifstream file(path, std::ios::binary);
    const std::string bytes((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
    file.close();
    const auto u16 = [&bytes](std::size_t at) {
        return static_cast<unsigned>(static_cast<unsigned char>(bytes[at])) |
               (static_cast<unsigned>(static_cast<unsigned char>(bytes[at + 1])) << 8);
    };
    CHECK_EQ(bytes.size(), 54u);
    if (bytes.size() == 54u) {
        CHECK(bytes.substr(0, 4) == "RIFF" && bytes.substr(8, 8) == "WAVEfmt " && bytes.substr(36, 4) == "data");
        CHECK_EQ(u16(4), 46u);        // file size less 8
        CHECK_EQ(u16(20), 1u);        // PCM
        CHECK_EQ(u16(22), 1u);        // one channel
        CHECK_EQ(u16(24), 16000u);    // sample rate
        CHECK_EQ(u16(34), 16u);       // bits per sample
        CHECK_EQ(u16(40), 10u);       // bytes of sound
        CHECK_EQ(u16(44), 0u);
        CHECK_EQ(u16(46), 32767u);
        CHECK_EQ(u16(48), 0x8001u);   // -32767
        CHECK_EQ(u16(50), 32767u);    // clipped
        CHECK_EQ(u16(52), 16383u);
    }
    std::filesystem::remove_all(dir);
}

class FakeVoice : public speech::Speaks {
public:
    speech::Audio say(const std::string& text) override {
        if (text == "boom") throw std::runtime_error("no");
        speech::Audio audio;
        audio.samples.assign(160, 0.0f);
        audio.sample_rate = 16000;
        return audio;
    }
};

void test_queue_keeps_order_and_drops_bad_text() {
    const std::filesystem::path dir = fresh_dir("test_speech_queue");
    std::mutex log_mutex;
    std::vector<std::string> log;
    int played = 0;
    {
        speech::SpeechQueue q(
            std::make_shared<FakeVoice>(), 10, dir, [&played](const std::filesystem::path&) { ++played; },
            [&log_mutex, &log](const std::string& line) {
                std::lock_guard<std::mutex> lock(log_mutex);
                log.push_back(line);
            });
        CHECK(q.put("one"));
        CHECK(q.put("boom"));
        CHECK(q.put("  two \n words "));
        CHECK(!q.put(std::string(11, 'x')));
        CHECK(!q.put("   "));
        CHECK(q.close());
        const std::vector<std::string> said = q.said();
        CHECK_EQ(said.size(), 2u);
        CHECK(said.size() == 2u && said[0] == "one" && said[1] == "two words");
    }

    std::vector<std::string> files;
    for (const auto& entry : std::filesystem::directory_iterator(dir)) {
        if (entry.path().extension() == ".wav") files.push_back(entry.path().filename().string());
    }
    std::sort(files.begin(), files.end());
    CHECK_EQ(files.size(), 2u);
    CHECK(files.size() == 2u && files[0] == "say_0001.wav" && files[1] == "say_0002.wav");
    CHECK_EQ(played, 0);   // with a folder for the wav files nothing is played

    const auto logged = [&log](const std::string& start) {
        return std::count_if(log.begin(), log.end(),
                             [&start](const std::string& line) { return line.compare(0, start.size(), start) == 0; });
    };
    CHECK_EQ(logged("failed: no"), 1);
    CHECK_EQ(logged("dropped: too long"), 1);
    CHECK_EQ(logged("dropped: empty"), 1);
    CHECK_EQ(logged("say #1: 0.0 s of sound, made in "), 1);
    CHECK_EQ(logged("say #2: "), 1);
    std::filesystem::remove_all(dir);
}

void test_queue_counts_characters() {
    const std::filesystem::path dir = fresh_dir("test_speech_length");
    speech::SpeechQueue q(std::make_shared<FakeVoice>(), 3, dir, speech::play_wav, [](const std::string&) {});
    CHECK(q.put("\uc785\ub2c8\ub2e4"));          // three characters, nine bytes
    CHECK(!q.put("\uc785\ub2c8\ub2e4."));
    CHECK(q.close());
    CHECK_EQ(q.said().size(), 1u);
    std::filesystem::remove_all(dir);
}

void test_config_loads() {
    const speech::VoiceSettings s = speech::load_settings(SPEECH_CONFIG_FILE);
    CHECK_EQ(s.voice, 7);
    CHECK(s.speed == 1.0);
    CHECK_EQ(s.steps, 8);
    CHECK(s.carrier_hz == 110.0);
    CHECK(s.carrier_mix == 0.5);
    CHECK(s.languages == std::vector<std::string>({"ko", "en"}));
    CHECK_EQ(s.max_length, 200);
    CHECK(s.model_dir.is_absolute() && s.model_dir.filename() == "model");
}

} // namespace

int main() {
    test_one_language_per_sentence();
    test_text_checks();
    test_filters();
    test_tone_keeps_length_and_level();
    test_wav_file();
    test_queue_keeps_order_and_drops_bad_text();
    test_queue_counts_characters();
    test_config_loads();
    return test::result("test_speech");
}
