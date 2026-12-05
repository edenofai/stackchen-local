#pragma once
#include <cstdint>

struct TestHal {
    uint32_t now = 0;
    uint32_t millis() const { return now; }
};

inline TestHal& GetHAL() {
    static TestHal hal;
    return hal;
}
