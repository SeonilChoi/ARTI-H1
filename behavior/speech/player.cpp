#include "speech/player.hpp"

#include <spawn.h>
#include <stdlib.h>
#include <sys/types.h>
#include <sys/wait.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <fstream>
#include <iostream>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <utility>

#include "speech/text.hpp"

extern char** environ;

namespace speech {

namespace {

void put_u16(std::string& out, std::uint16_t v) {
    out.push_back(static_cast<char>(v & 0xFF));
    out.push_back(static_cast<char>((v >> 8) & 0xFF));
}

void put_u32(std::string& out, std::uint32_t v) {
    put_u16(out, static_cast<std::uint16_t>(v & 0xFFFF));
    put_u16(out, static_cast<std::uint16_t>((v >> 16) & 0xFFFF));
}

} // namespace

void write_wav(const std::filesystem::path& path, const std::vector<float>& x, int sr) {
    const std::uint32_t data_bytes = static_cast<std::uint32_t>(x.size() * 2);
    std::string out;
    out.reserve(44 + data_bytes);
    out += "RIFF";
    put_u32(out, 36 + data_bytes);
    out += "WAVE";
    out += "fmt ";
    put_u32(out, 16);                                   // size of the format block
    put_u16(out, 1);                                    // PCM
    put_u16(out, 1);                                    // one channel
    put_u32(out, static_cast<std::uint32_t>(sr));
    put_u32(out, static_cast<std::uint32_t>(sr) * 2);   // bytes per second
    put_u16(out, 2);                                    // bytes per sample
    put_u16(out, 16);                                   // bits per sample
    out += "data";
    put_u32(out, data_bytes);
    for (const float value : x) {
        const float clipped = std::isnan(value) ? 0.0f : std::min(1.0f, std::max(-1.0f, value));
        put_u16(out, static_cast<std::uint16_t>(static_cast<std::int16_t>(clipped * 32767.0f)));
    }

    std::ofstream file(path, std::ios::binary | std::ios::trunc);
    file.write(out.data(), static_cast<std::streamsize>(out.size()));
    file.close();
    if (!file) throw std::runtime_error("cannot write " + path.string());
}

void say_line(const std::string& line) { std::cout << line << std::endl; }

void play_wav(const std::filesystem::path& path) {
    const std::string file = path.string();
    char program[] = "aplay";
    char quiet[] = "-q";
    char* const argv[] = {program, quiet, const_cast<char*>(file.c_str()), nullptr};
    pid_t pid = 0;
    const int error = posix_spawnp(&pid, program, nullptr, nullptr, argv, environ);
    if (error != 0) throw std::runtime_error(std::string("cannot start aplay: ") + std::strerror(error));
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
}

struct SpeechQueue::State {
    std::shared_ptr<Speaks> voice;
    int max_length = 200;
    std::filesystem::path out_dir;
    Play play;
    Log log;

    std::mutex mutex;
    std::condition_variable changed;
    std::deque<std::optional<std::string>> queue;   // an empty optional ends the worker
    std::vector<std::string> said;
    bool done = false;

    void say(const std::string& text, std::filesystem::path& tmp);
    void run();
};

void SpeechQueue::State::say(const std::string& text, std::filesystem::path& tmp) {
    const auto t0 = std::chrono::steady_clock::now();
    const Audio audio = voice->say(text);
    const double dt = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    if (audio.sample_rate <= 0) throw std::runtime_error("the voice gave no sample rate");

    std::size_t n = 0;
    {
        std::lock_guard<std::mutex> lock(mutex);
        n = said.size() + 1;
    }
    std::filesystem::path path;
    if (!out_dir.empty()) {
        char name[32];
        std::snprintf(name, sizeof(name), "say_%04zu.wav", n);
        path = out_dir / name;
    } else {
        if (tmp.empty()) {
            std::string pattern = (std::filesystem::temp_directory_path() / "speech_XXXXXX").string();
            if (mkdtemp(&pattern[0]) == nullptr) throw std::runtime_error("cannot make a temporary folder");
            tmp = pattern;
        }
        path = tmp / "say.wav";
    }
    write_wav(path, audio.samples, audio.sample_rate);

    char head[96];
    std::snprintf(head, sizeof(head), "say #%zu: %.1f s of sound, made in %.2f s: ", n,
                  static_cast<double>(audio.samples.size()) / audio.sample_rate, dt);
    log(head + text);
    if (out_dir.empty()) play(path);

    std::lock_guard<std::mutex> lock(mutex);
    said.push_back(text);
}

void SpeechQueue::State::run() {
    std::filesystem::path tmp;
    for (;;) {
        std::optional<std::string> text;
        {
            std::unique_lock<std::mutex> lock(mutex);
            changed.wait(lock, [this] { return !queue.empty(); });
            text = std::move(queue.front());
            queue.pop_front();
        }
        if (!text) break;
        try {
            say(*text, tmp);
        } catch (const std::exception& e) {   // one bad sentence must not stop the speaker
            log(std::string("failed: ") + e.what());
        } catch (...) {
            log("failed: unknown error");
        }
    }
    {
        std::lock_guard<std::mutex> lock(mutex);
        done = true;
    }
    changed.notify_all();
}

SpeechQueue::SpeechQueue(std::shared_ptr<Speaks> voice, int max_length, std::filesystem::path out_dir, Play play,
                         Log log)
    : state_(std::make_shared<State>()) {
    state_->voice = std::move(voice);
    state_->max_length = max_length;
    state_->out_dir = std::move(out_dir);
    state_->play = std::move(play);
    state_->log = std::move(log);
    std::shared_ptr<State> state = state_;
    worker_ = std::thread([state] { state->run(); });
}

SpeechQueue::~SpeechQueue() { close(0.0); }

bool SpeechQueue::put(const std::string& text) {
    const std::string clean = clean_text(text);
    const bool too_long = static_cast<long long>(text_length(clean)) > static_cast<long long>(state_->max_length);
    if (clean.empty() || too_long) {
        state_->log(std::string("dropped: ") + (clean.empty() ? "empty" : "too long"));
        return false;
    }
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        state_->queue.emplace_back(clean);
    }
    state_->changed.notify_all();
    return true;
}

bool SpeechQueue::close(double wait) {
    std::unique_lock<std::mutex> lock(state_->mutex);
    if (!worker_.joinable()) return state_->done;
    state_->queue.emplace_back(std::nullopt);
    state_->changed.notify_all();
    const bool finished =
        state_->changed.wait_for(lock, std::chrono::duration<double>(wait), [this] { return state_->done; });
    lock.unlock();
    if (finished) {
        worker_.join();
    } else {
        worker_.detach();
    }
    return finished;
}

std::vector<std::string> SpeechQueue::said() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    return state_->said;
}

} // namespace speech
