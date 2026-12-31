#include "speech/tone.hpp"

#include <algorithm>
#include <cmath>
#include <complex>
#include <random>

namespace speech {

namespace {

const double kPi = 3.14159265358979323846;

// Upper pole of the analog Butterworth prototype of order 2; the other one is its conjugate.
const std::complex<double> kPrototypePole(-0.70710678118654752440, 0.70710678118654752440);

// Analog frequency that the bilinear transform (sample rate 2) maps to hz.
double warped(double hz, double sr) { return 4.0 * std::tan(kPi * hz / sr); }

// Bilinear transform of one analog pole (sample rate 2).
std::complex<double> to_digital(const std::complex<double>& s) { return (4.0 + s) / (4.0 - s); }

// v divided by its largest magnitude (unchanged when it is all zero).
template <typename T>
void to_unit(std::vector<T>& v) {
    T top = 0;
    for (const T value : v) top = std::max(top, std::abs(value));
    if (top == 0) return;
    for (T& value : v) value /= top;
}

} // namespace

Biquad butter_lowpass(double hz, double sr) {
    const double w = warped(hz, sr);
    const std::complex<double> s = kPrototypePole * w;
    const std::complex<double> pole = to_digital(s);
    const double gain = w * w / std::norm(4.0 - s);
    Biquad q;
    q.b0 = gain;                 // two zeros at z = -1
    q.b1 = 2.0 * gain;
    q.b2 = gain;
    q.a1 = -2.0 * pole.real();
    q.a2 = std::norm(pole);
    return q;
}

std::array<Biquad, 2> butter_bandpass(double lo_hz, double hi_hz, double sr) {
    const double w1 = warped(lo_hz, sr);
    const double w2 = warped(hi_hz, sr);
    const double width = w2 - w1;
    const std::complex<double> low = kPrototypePole * (width / 2.0);
    const std::complex<double> root = std::sqrt(low * low - w1 * w2);
    const std::array<std::complex<double>, 2> analog = {low + root, low - root};   // and their conjugates

    std::array<Biquad, 2> sections;
    double gain = width * width * 16.0;
    for (std::size_t i = 0; i < 2; ++i) {
        const std::complex<double> pole = to_digital(analog[i]);
        gain /= std::norm(4.0 - analog[i]);
        sections[i].b0 = 1.0;    // one zero at z = 1 and one at z = -1
        sections[i].b1 = 0.0;
        sections[i].b2 = -1.0;
        sections[i].a1 = -2.0 * pole.real();
        sections[i].a2 = std::norm(pole);
    }
    sections[0].b0 *= gain;
    sections[0].b2 *= gain;
    return sections;
}

std::vector<double> sos_filter(const Biquad* sections, std::size_t count, const std::vector<double>& x) {
    std::vector<double> y(x);
    for (std::size_t s = 0; s < count; ++s) {
        const Biquad& q = sections[s];
        double z1 = 0.0;
        double z2 = 0.0;
        for (double& sample : y) {
            const double in = sample;
            const double out = q.b0 * in + z1;
            z1 = q.b1 * in - q.a1 * out + z2;
            z2 = q.b2 * in - q.a2 * out;
            sample = out;
        }
    }
    return y;
}

std::vector<float> robot_tone(const std::vector<float>& x, int sr, double hz, int bands, double noise) {
    const std::size_t n = x.size();
    const std::vector<double> voice(x.begin(), x.end());

    // Sawtooth that rises from -1 to 1 once per period, plus noise that is the same on every call
    std::mt19937 rng(0);
    std::normal_distribution<double> normal(0.0, 1.0);
    std::vector<double> carrier(n);
    for (std::size_t i = 0; i < n; ++i) {
        const double phase = std::fmod(2.0 * kPi * hz * (static_cast<double>(i) / sr), 2.0 * kPi);
        carrier[i] = phase / kPi - 1.0 + noise * normal(rng);
    }

    // Band edges at equal ratios from 100 Hz up to 9 kHz (or just under half the sample rate)
    const double low_edge = 100.0;
    const double high_edge = std::min(9000.0, sr / 2.0 * 0.9);
    std::vector<double> edges(static_cast<std::size_t>(bands) + 1);
    for (std::size_t i = 0; i < edges.size(); ++i) {
        edges[i] = low_edge * std::pow(high_edge / low_edge, static_cast<double>(i) / bands);
    }

    const Biquad lowpass = butter_lowpass(40.0, sr);
    std::vector<double> out(n, 0.0);
    for (std::size_t b = 0; b + 1 < edges.size(); ++b) {
        const std::array<Biquad, 2> band = butter_bandpass(edges[b], edges[b + 1], sr);
        std::vector<double> envelope = sos_filter(band.data(), band.size(), voice);
        for (double& value : envelope) value = std::abs(value);
        envelope = sos_filter(&lowpass, 1, envelope);
        const std::vector<double> carried = sos_filter(band.data(), band.size(), carrier);
        for (std::size_t i = 0; i < n; ++i) out[i] += carried[i] * std::max(envelope[i], 0.0);
    }
    return std::vector<float>(out.begin(), out.end());
}

std::vector<float> mix_tone(const std::vector<float>& x, int sr, double hz, double mix, double peak) {
    if (x.empty()) return x;
    std::vector<float> y(x);
    to_unit(y);
    if (mix > 0) {
        std::vector<float> tone = robot_tone(x, sr, hz);
        to_unit(tone);
        const float dry = static_cast<float>(1.0 - mix);
        const float wet = static_cast<float>(mix);
        for (std::size_t i = 0; i < y.size(); ++i) y[i] = dry * y[i] + wet * tone[i];
    }
    to_unit(y);
    const float level = static_cast<float>(peak);
    for (float& value : y) value *= level;
    return y;
}

} // namespace speech
