#include <cstdlib>
#include <iostream>
#include "hal/board/battery_warnings.h"

using hal_bridge::BatteryWarnings;
using hal_bridge::ReminderPower;
using Attempt = BatteryWarnings::Attempt;

int main()
{
    BatteryWarnings warnings;
    int64_t now = 0;
    auto check = [&](ReminderPower power, Attempt expected) {
        if (power.external_power) warnings = {};
        if (warnings.NextAttempt(power.WarningStage(), now) != expected) {
            std::cerr << "Unexpected battery warning at " << power.level << "%, time " << now << '\n';
            std::exit(1);
        }
    };
    auto battery = [&](int level, Attempt expected) { check({level, false, false}, expected); };

    battery(5, Attempt::First);             // fetch aborted before playback
    battery(11, Attempt::None);             // respect the retry delay on a rebound
    now += 60'000'000;
    battery(11, Attempt::Retry);            // the 20% band is still unspoken
    warnings.spoken_stage = warnings.stage;
    battery(5, Attempt::First);             // try the more urgent band again
    now += 60'000'000;
    battery(6, Attempt::Retry);             // the 10% band is also still unspoken
    battery(11, Attempt::None);             // already heard at 11%

    check({21, true, false}, Attempt::None);
    battery(21, Attempt::None);
    battery(20, Attempt::First);
    warnings.spoken_stage = warnings.stage;
    now += 600'000'000;
    battery(20, Attempt::None);
    battery(21, Attempt::None);
    battery(19, Attempt::None);
    battery(11, Attempt::None);
    battery(10, Attempt::First);
    warnings.spoken_stage = warnings.stage;
    battery(6, Attempt::None);
    battery(5, Attempt::First);
    warnings.spoken_stage = warnings.stage;
    battery(0, Attempt::None);
    battery(9, Attempt::None);
    battery(-1, Attempt::None);
    check({5, false, true}, Attempt::None);
    battery(5, Attempt::None);

    check({8, true, true}, Attempt::None);  // plugged in while asleep
    battery(8, Attempt::First);             // skip the 20% warning
    battery(8, Attempt::None);
    now += 60'000'000;
    battery(7, Attempt::Retry);             // voice was unavailable
    battery(4, Attempt::First);             // a lower threshold bypasses the retry delay
    warnings.spoken_stage = warnings.stage;
    now += 600'000'000;
    battery(4, Attempt::None);
}
