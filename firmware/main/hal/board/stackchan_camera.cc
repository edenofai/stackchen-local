#include "stackchan_camera.h"
#include "assets/assets.h"
#include "hal_bridge.h"
#include <hal/hal.h>
#include <stackchan/stackchan.h>

bool StackChanCamera::Capture()
{
    auto& hal = GetHAL();
    auto& motion = GetStackChan().motion();
    const auto start = hal.millis();
    while (hal.millis() - start < 6000u) {
        std::unique_lock<std::mutex> hold;
        {
            LvglLockGuard lock;
            hold = motion.tryHoldStillForPhoto();
        }
        if (hold) {
            // Hold the head for 200 ms after the first idle read so vibration can settle.
            hal.delay(200);
            {
                LvglLockGuard lock;
                if (motion.isMoving()) continue;
            }
            hal_bridge::app_play_sound(OGG_CAMERA_SHUTTER);
            return EspVideo::Capture();  // Discards queued frames while the head is held still.
        }
        hal.delay(20);
    }
    return false;
}

bool StackChanCamera::StreamCaptures()
{
    return CaptureFrame(false, 0);
}
