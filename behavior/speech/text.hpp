#ifndef SPEECH_TEXT_HPP_
#define SPEECH_TEXT_HPP_

// Text checks of the speaker program: whitespace clean-up, length in characters, language of a sentence.
// Text is UTF-8; lengths and ranges are counted in code points.

#include <cstddef>
#include <stdexcept>
#include <string>
#include <vector>

namespace speech {

// Reads one code point at s[i] and moves i past it. Returns false on a bad byte (i moves by one, cp = U+FFFD).
inline bool next_code_point(const std::string& s, std::size_t& i, char32_t& cp) {
    const auto byte = [&s](std::size_t k) { return static_cast<unsigned char>(s[k]); };
    const unsigned char b0 = byte(i);
    std::size_t extra = 0;
    char32_t value = 0;
    char32_t smallest = 0;
    if (b0 < 0x80) {
        cp = b0;
        ++i;
        return true;
    } else if ((b0 & 0xE0) == 0xC0) {
        extra = 1;
        value = b0 & 0x1F;
        smallest = 0x80;
    } else if ((b0 & 0xF0) == 0xE0) {
        extra = 2;
        value = b0 & 0x0F;
        smallest = 0x800;
    } else if ((b0 & 0xF8) == 0xF0) {
        extra = 3;
        value = b0 & 0x07;
        smallest = 0x10000;
    }
    bool ok = extra > 0 && i + extra < s.size();
    if (ok) {
        for (std::size_t k = 1; k <= extra; ++k) {
            const unsigned char b = byte(i + k);
            if ((b & 0xC0) != 0x80) {
                ok = false;
                break;
            }
            value = (value << 6) | (b & 0x3F);
        }
    }
    if (ok && (value < smallest || value > 0x10FFFF || (value >= 0xD800 && value <= 0xDFFF))) ok = false;
    if (!ok) {
        cp = 0xFFFD;
        ++i;
        return false;
    }
    cp = value;
    i += extra + 1;
    return true;
}

inline bool valid_utf8(const std::string& s) {
    std::size_t i = 0;
    char32_t cp = 0;
    while (i < s.size()) {
        if (!next_code_point(s, i, cp)) return false;
    }
    return true;
}

// Number of characters (code points); a bad byte counts as one.
inline std::size_t text_length(const std::string& s) {
    std::size_t i = 0;
    std::size_t n = 0;
    char32_t cp = 0;
    while (i < s.size()) {
        next_code_point(s, i, cp);
        ++n;
    }
    return n;
}

// Unicode white space, the same set a Python str.split() splits on.
inline bool is_space(char32_t c) {
    return (c >= 0x09 && c <= 0x0D) || (c >= 0x1C && c <= 0x20) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000;
}

// Words joined by one space: no leading or trailing white space, no line breaks.
inline std::string clean_text(const std::string& s) {
    std::string out;
    bool in_word = false;
    std::size_t i = 0;
    char32_t cp = 0;
    while (i < s.size()) {
        const std::size_t start = i;
        next_code_point(s, i, cp);
        if (is_space(cp)) {
            in_word = false;
            continue;
        }
        if (!in_word && !out.empty()) out += ' ';
        in_word = true;
        out.append(s, start, i - start);
    }
    return out;
}

// One language per sentence: Korean when the text has any Hangul, else English.
inline std::string pick_language(const std::string& text, const std::vector<std::string>& languages = {"ko", "en"}) {
    bool hangul = false;
    std::size_t i = 0;
    char32_t cp = 0;
    while (i < text.size() && !hangul) {
        next_code_point(text, i, cp);
        hangul = (cp >= 0xAC00 && cp <= 0xD7A3) || (cp >= 0x3131 && cp <= 0x318E);
    }
    const std::string want = hangul ? "ko" : "en";
    for (const std::string& language : languages) {
        if (language == want) return want;
    }
    if (languages.empty()) throw std::runtime_error("no language is configured");
    return languages.front();
}

} // namespace speech

#endif // SPEECH_TEXT_HPP_
