/*
 * Saga lip-sync: the mouth poses that arrive with speech audio, and when each one is heard.
 * Plain C++ with no ESP-IDF or LVGL, so the host tests cover it.
 *
 * SPDX-License-Identifier: MIT
 */
#pragma once
#include <algorithm>
#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <mutex>

namespace stackchan::lipsync {

// One pose per 40 ms of speech. The bridge chooses them from the phonemes its voice speaks.
enum class Viseme : uint8_t { Rest, Closed, Narrow, EE, AH, OO, EH, Schwa, OH };
inline constexpr int kVisemes = 9;
inline constexpr uint16_t kNoVisemes = 0xFFFF;  // audio that came without poses

// In a session that negotiated saga_viseme_v1, each audio payload starts with a big-endian word 0x0ABC:
// the poses for the first, second and last third of the frame. Opus data follows.
inline bool ParseVisemes(const uint8_t* payload, size_t size, uint16_t& visemes)
{
    if (size < 3) return false;  // the word and at least one byte of Opus
    const uint16_t word = static_cast<uint16_t>(payload[0] << 8 | payload[1]);
    for (int shift = 0; shift < 12; shift += 4) {
        if ((word >> shift & 0xF) >= kVisemes) return false;
    }
    if (word >> 12) return false;
    visemes = word;
    return true;
}

// Only the speaker task publishes frames, as it starts writing PCM to the codec. Their poses expire
// at the estimated speaker time even if the decoder resets while the final samples are still in DMA.
class VisemeClock {
public:
    static constexpr int64_t kOutputLatencyUs = 10'000;
    static constexpr int64_t kPictureLeadUs = 60'000;

    // Whether the server sends poses with this session's audio.
    void SetEnabled(bool enabled) { enabled_ = enabled; }
    bool enabled() const { return enabled_; }

    // The speaker task is about to write a frame lasting duration_us that came with these poses.
    void Play(uint16_t visemes, int64_t duration_us, int64_t now_us)
    {
        if (duration_us <= 0) return;
        std::lock_guard lock(mutex_);
        const int64_t start_us = std::max(now_us + kOutputLatencyUs, end_us_);
        end_us_ = start_us + duration_us;
        if (visemes == kNoVisemes) return;  // Plain PCM takes speaker time too.

        auto& previous = frames_[latest_];
        int64_t show_us = std::max(now_us, start_us - kPictureLeadUs);
        if (previous.visemes != 0) {
            // Give all three speech slots their full duration. A frame of REST can absorb a change in lead.
            show_us = std::max(show_us, previous.show_us + previous.duration_us);
        }
        previous.until_us = std::min(previous.until_us, show_us);
        latest_ = (latest_ + 1) % frames_.size();
        frames_[latest_] = {show_us, duration_us, end_us_, visemes};
    }

    // The pose to draw on this UI tick. Hold the last slot until its audio ends or the next pose begins.
    bool At(int64_t time_us, Viseme& pose) const
    {
        std::lock_guard lock(mutex_);
        for (const auto& frame : frames_) {
            if (time_us >= frame.show_us && time_us < frame.until_us) {
                const auto third = std::min<int64_t>(2, (time_us - frame.show_us) * 3 / frame.duration_us);
                pose = static_cast<Viseme>(frame.visemes >> (8 - 4 * third) & 0xF);
                return true;
            }
        }
        return false;
    }

private:
    struct Frame {
        int64_t show_us = 0, duration_us = 0, until_us = 0;
        uint16_t visemes = 0;
    };
    mutable std::mutex mutex_;
    std::array<Frame, 4> frames_{};  // the frame playing, and the one or two written behind it
    size_t latest_ = 0;
    int64_t end_us_ = 0;
    std::atomic<bool> enabled_{false};
};

inline VisemeClock& Visemes()
{
    static VisemeClock clock;
    return clock;
}

}  // namespace stackchan::lipsync
