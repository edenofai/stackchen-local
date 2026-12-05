#pragma once

#include <cstdint>

namespace hal_bridge {

struct ReminderPower {
    int level;  // -1 when the board has no fresh reading
    bool external_power;
    bool sleeping;

    int WarningStage() const
    {
        if (sleeping || external_power || level < 0 || level > 20) return 0;
        if (level <= 5) return 3;
        if (level <= 10) return 2;
        return 1;
    }
};

struct BatteryWarnings {
    enum class Attempt { None, First, Retry };
    int stage = 0;  // most recent attempt
    int spoken_stage = 0;  // highest urgency heard on this discharge
    int64_t retry_after_us = 0;

    Attempt NextAttempt(int current_stage, int64_t now)
    {
        if (current_stage <= spoken_stage) return Attempt::None;
        bool first = current_stage > stage;
        if (!first && now < retry_after_us) return Attempt::None;
        stage = current_stage;
        retry_after_us = now + 60'000'000;  // back off if the bridge is unreachable
        return first ? Attempt::First : Attempt::Retry;
    }
};

}  // namespace hal_bridge
