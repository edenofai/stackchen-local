/*
 * SPDX-FileCopyrightText: 2026 M5Stack Technology CO LTD
 *
 * SPDX-License-Identifier: MIT
 */
#include "servo.h"
#include <hal/hal.h>
#include <algorithm>
#include <cmath>

using namespace uitk;

namespace stackchan::motion {

static SpringOptions_t _default_spring_options = {
    .stiffness = 170.0,
    .damping   = 26.0,

    .mass     = 1.0,
    .velocity = 0.0,

    .restSpeed = 0.1,
    .restDelta = 0.1,

    .duration       = 0.0,
    .bounce         = 0.0,
    .visualDuration = 0.0,
};

void Servo::init()
{
    apply_default_spring_options();

    _angle_anim.teleport(getCurrentAngle());
    update();

    setTorqueEnabled(false);
}

void Servo::update()
{
    // The 20 ms voice clock can wake early after jitter or a missed deadline.
    const auto now = GetHAL().millis();
    if (now - _last_tick < (_externally_clocked ? 10u : 20u)) {
        return;
    }
    _last_tick = now;
    if (gestureRunning()) {
        update_gesture();
    }

    // Apply animation
    else if (!_angle_anim.done()) {
        _angle_anim.updateWithDelta(0.02f);  // Fixed delta time for consistency
        set_angle_impl(static_cast<int>(_angle_anim.directValue()));
    }

    // Snap to target angle when animation ends
    else if (_snap_to_target_on_rest) {
        _snap_to_target_on_rest = false;
        set_angle_impl(_angle_anim.end);
    }

    // Poll each servo at most every 250 ms for auto-release. Only a powered servo needs a motion read.
    else if (_auto_torque_release_enabled && now - _last_torque_check_tick >= 250) {
        _last_torque_check_tick = now;
        if (getTorqueEnabled() && !isMoving()) {
            setTorqueEnabled(false);
        }
    }
}

void Servo::move(int angle)
{
    apply_default_spring_options();
    update_angle_anim_target(angle);
}

void Servo::moveWithSpringParams(int angle, float stiffness, float damping)
{
    _angle_anim.springOptions().visualDuration = 0.0f;  // Disable timing override
    _angle_anim.springOptions().stiffness      = stiffness;
    _angle_anim.springOptions().damping        = damping;

    update_angle_anim_target(angle);
}

void Servo::moveWithSpeed(int angle, int speed)
{
    auto spring_options = map_speed_to_spring_options(speed);
    moveWithSpringParams(angle, spring_options.stiffness, spring_options.damping);
}

int Servo::getCurrentAngle()
{
    return _angle_anim.directValue();
}

bool Servo::isMoving()
{
    return gestureRunning() || _angle_anim.done() == false || is_moving_impl();
}

void Servo::apply_default_spring_options()
{
    auto& options          = _angle_anim.springOptions();
    options.visualDuration = 0.0f;  // Disable timing override
    options.stiffness      = _default_spring_options.stiffness;
    options.damping        = _default_spring_options.damping;
}

void Servo::update_angle_anim_target(int angle)
{
    if (gestureRunning()) {
        _gesture_state = "cancelled";
        stop_motion_at_angle(_last_command);
    }
    angle = uitk::clamp(angle, _angle_limit.x, _angle_limit.y);

    if (_auto_angle_sync_enabled) {
        _angle_anim.teleport(getCurrentAngle());  // Use current angle as start
    }
    _angle_anim             = angle;  // Apply new target
    _snap_to_target_on_rest = true;
}

void Servo::stop_motion_at_angle(int angle)
{
    if (gestureRunning()) {
        _gesture_state = "stalled";  // The hardware driver has tightened its travel limit.
    }
    angle = uitk::clamp(angle, _angle_limit.x, _angle_limit.y);
    _angle_anim.teleport(angle);
    _snap_to_target_on_rest = false;
}

std::string_view Servo::startGesture(int id, bool nod)
{
    if (id == _gesture_id) return _gesture_state;
    if (gestureRunning()) return "busy";

    _gesture_id = id;
    int measured;
    if (!readMeasuredAngle(measured) && !readMeasuredAngle(measured)) return _gesture_state = "no_feedback";

    const int low = std::max(_angle_limit.x, nod ? 50 : -1280);
    const int high = std::min(_angle_limit.y, nod ? 850 : 1280);
    constexpr int span = 80;
    if (high - low < span) return _gesture_state = "limited";
    const int start = std::clamp(measured, low, high);
    const int dip = start - low >= span ? start - span : start + span;
    if (nod && dip > high) return _gesture_state = "limited";
    const int first = nod ? dip : std::max(low, start - span);
    const int second = nod ? start : std::min(high, start + span);

    _waypoints[0] = measured;
    _waypoint_count = 1;
    auto append = [this](int angle) {
        if (angle != _waypoints[_waypoint_count - 1]) _waypoints[_waypoint_count++] = angle;
    };
    for (int repeat = 0; repeat < kGestureRepeats; ++repeat) {
        append(first);
        append(second);
    }
    append(start);
    _stroke = 1;
    _frame = 0;
    _last_command = measured;
    _feedback_retry_since.reset();
    stop_motion_at_angle(measured);
    setTorqueEnabled(true);
    return _gesture_state = "running";
}

std::string_view Servo::gestureStatus(int id, bool cancel)
{
    if (id != _gesture_id) return "unknown";
    if (cancel) cancelGesture();
    return _gesture_state;
}

void Servo::cancelGesture()
{
    if (gestureRunning()) {
        int hold = _feedback_retry_since ? _feedback_hold : _last_command;
        readMeasuredAngle(hold);
        finish_gesture("cancelled", hold);
    }
}

void Servo::record_write_tick()
{
    // Track transmit time so pre-write delays prevent bunched writes, while slow acks keep the next frame.
    if (_externally_clocked) _last_tick = GetHAL().millis();
}

void Servo::finish_gesture(std::string_view state, int hold_angle)
{
    _gesture_state = state;
    hold_angle = std::clamp(hold_angle, _angle_limit.x, _angle_limit.y);
    stop_motion_at_angle(hold_angle);
    write_gesture_angle(hold_angle);
}

void Servo::write_gesture_angle(int angle)
{
    _last_command = angle;
    record_write_tick();
    set_angle_impl(angle);
    _last_torque_check_tick = GetHAL().millis();  // Let the last write settle before stock auto-release.
}

void Servo::update_gesture()
{
    constexpr unsigned frames_per_stroke = 20;  // 400 ms per stroke at 50 Hz.
    if (_frame == frames_per_stroke) {
        // Give an early or missing endpoint read one fresh sample after a 20 ms WritePos interval.
        if (_feedback_retry_since && GetHAL().millis() - *_feedback_retry_since < 20) return;
        const int target = _waypoints[_stroke];
        int measured;
        const bool valid = readMeasuredAngle(measured);
        if (!valid || std::abs(measured - target) > 20) {
            if (!_feedback_retry_since) {
                _feedback_retry_since = GetHAL().millis();
                _feedback_hold = valid ? measured : _last_command;
                return;
            }
            if (!valid) {
                finish_gesture("no_feedback", _feedback_hold);
                return;
            }
            // Allow load error only after real travel in the commanded direction.
            // Keep the final return to the starting pose within 2 degrees.
            const int start = _waypoints[_stroke - 1];
            const int stroke = target - start;
            const int length = std::abs(stroke);
            const int progress = stroke > 0 ? measured - start : start - measured;
            if (_stroke + 1 == _waypoint_count || std::abs(measured - target) > std::min(40, length / 2) ||
                2 * progress < length) {
                finish_gesture("missed_target", measured);
                return;
            }
        }
        _feedback_retry_since.reset();
        if (++_stroke == _waypoint_count) {
            finish_gesture("done", _last_command);
            return;
        }
        _waypoints[_stroke - 1] = measured;  // Interpolate the next stroke from the actual pose.
        _frame = 0;
    }

    const int from = _waypoints[_stroke - 1];
    const int to = _waypoints[_stroke];
    const float phase = static_cast<float>(++_frame) / frames_per_stroke;
    const float weight = 0.5f * (1.0f - std::cos(3.14159265f * phase));
    write_gesture_angle(from + std::lround((to - from) * weight));
}

uitk::SpringOptions_t Servo::map_speed_to_spring_options(int speed)
{
    speed = uitk::clamp(speed, 0, 1000);

    // 1. 计算 Stiffness (刚度)
    // 使用二次方映射: k = k_min + (speed/1000)^2 * k_range
    // 当 speed=500 时，k 约为 10 + 0.25 * 640 = 170
    float k_min           = 10.0f;
    float k_max           = 650.0f;
    float normalizedSpeed = speed / 1000.0f;
    float stiffness       = k_min + (normalizedSpeed * normalizedSpeed) * (k_max - k_min);

    // 2. 计算 Damping (阻尼)
    // 为了保持临界阻尼(无过冲，最快稳定)，公式为 d = 2 * sqrt(m * k)
    // 如果想要带一点点弹性感(bounce)，可以将系数从 2.0 降到 1.5~1.8
    float mass    = 1.0f;
    float damping = 2.0f * sqrtf(mass * stiffness);

    // 3. 构造选项
    uitk::SpringOptions_t options = _default_spring_options;
    options.stiffness             = stiffness;
    options.damping               = damping;
    options.mass                  = mass;

    // 4. 动态调整静止阈值
    // 高速时阈值大一点可以防止由于离散计算导致的微小抖动
    if (speed > 800) {
        options.restDelta = 0.5f;
        options.restSpeed = 0.5f;
    } else {
        options.restDelta = 0.1f;
        options.restSpeed = 0.1f;
    }

    return options;
}

}  // namespace stackchan::motion
