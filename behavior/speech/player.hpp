#ifndef SPEECH_PLAYER_HPP_
#define SPEECH_PLAYER_HPP_

// Sentences in, sound out: a queue and one worker, so a new sentence waits for the one being spoken.

#include <cstddef>
#include <filesystem>
#include <functional>
#include <memory>
#include <string>
#include <thread>
#include <vector>

namespace speech {

// Samples of one sentence, mono, in [-1, 1].
struct Audio {
    std::vector<float> samples;
    int sample_rate = 0;
};

// Anything that turns a sentence into samples (the speech model; a fake in the tests).
class Speaks {
public:
    virtual ~Speaks() = default;
    virtual Audio say(const std::string& text) = 0;
};

// 16-bit mono wav file. Samples outside [-1, 1] are clipped.
void write_wav(const std::filesystem::path& path, const std::vector<float>& x, int sr);

// Prints one line and flushes.
void say_line(const std::string& line);

// Blocks until the sound ended: ALSA's aplay on the default device.
void play_wav(const std::filesystem::path& path);

class SpeechQueue {
public:
    using Play = std::function<void(const std::filesystem::path&)>;
    using Log = std::function<void(const std::string&)>;

    // out_dir: keep each sentence as a wav file there and do not play it (tests, machines with no speaker).
    // log is called from the caller's thread (dropped text) and from the worker.
    explicit SpeechQueue(std::shared_ptr<Speaks> voice, int max_length = 200, std::filesystem::path out_dir = {},
                         Play play = play_wav, Log log = say_line);
    ~SpeechQueue();
    SpeechQueue(const SpeechQueue&) = delete;
    SpeechQueue& operator=(const SpeechQueue&) = delete;

    // Queues one sentence. Returns false when it is dropped (empty or longer than max_length characters).
    bool put(const std::string& text);

    // No more sentences: waits up to wait seconds for the queued ones. Returns false when they did not finish;
    // the worker is then left running on its own.
    bool close(double wait = 30.0);

    // The sentences spoken (or written) so far, in order.
    std::vector<std::string> said() const;

private:
    struct State;
    std::shared_ptr<State> state_;
    std::thread worker_;
};

} // namespace speech

#endif // SPEECH_PLAYER_HPP_
