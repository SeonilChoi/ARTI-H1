#ifndef SPEECH_TONE_HPP_
#define SPEECH_TONE_HPP_

// The robot tone: a channel vocoder that puts the speech envelope on a sawtooth carrier of one fixed pitch.

#include <array>
#include <cstddef>
#include <vector>

namespace speech {

// One second-order filter section: y = (b0 + b1 z^-1 + b2 z^-2) / (1 + a1 z^-1 + a2 z^-2) x
struct Biquad {
    double b0 = 1.0;
    double b1 = 0.0;
    double b2 = 0.0;
    double a1 = 0.0;
    double a2 = 0.0;
};

// Butterworth filters of order 2 (bilinear transform with frequency pre-warping). hz and sr in Hz.
Biquad butter_lowpass(double hz, double sr);
std::array<Biquad, 2> butter_bandpass(double lo_hz, double hi_hz, double sr);

// Runs x through the sections one after the other, starting at rest.
std::vector<double> sos_filter(const Biquad* sections, std::size_t count, const std::vector<double>& x);

// The speech envelope of each band on a sawtooth carrier of hz, with a little fixed noise.
std::vector<float> robot_tone(const std::vector<float>& x, int sr, double hz, int bands = 28, double noise = 0.08);

// Natural voice and robot tone, each at full scale first, then the sum at one peak level.
// mix: 0 = natural voice only, 1 = robot tone only.
std::vector<float> mix_tone(const std::vector<float>& x, int sr, double hz, double mix, double peak = 0.89);

} // namespace speech

#endif // SPEECH_TONE_HPP_
