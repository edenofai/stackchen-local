/*
 * Saga lip-sync: the shape of the mouth for each pose and mood, how it moves, and how it is filled in.
 * Plain C++ with no ESP-IDF or LVGL, so the host tests cover it.
 *
 * SPDX-License-Identifier: MIT
 */
#pragma once
#include "viseme.h"

namespace stackchan::lipsync {

enum class Mood : uint8_t { Neutral, Happy, Angry, Sad, Doubt, Sleepy };

struct Point {
    float x, y;
};

// The mouth's outline, in pixels on the 320 x 240 screen.
struct MouthPose {
    float width, height;
    float shoulder;  // 0 is an ellipse; toward 1 the sides fill out into a bar
    float taper;     // how far the lower half narrows toward the jaw
    float bend;      // how far the corners rise above the middle; negative turns them down
    float tilt;      // degrees clockwise
    float x, y;      // where the centre sits, from the mouth's place on the face
};

// The shape to reach for a pose in a mood. A mood bends, tilts and narrows the closed mouth the most, and
// rounder poses the least, so OO stays round on a happy face.
MouthPose MouthGoal(Viseme viseme, Mood mood);

// Moves the mouth toward its goal without overshoot, however often it is stepped.
class MouthMotion {
public:
    static constexpr float kSpeech = 90;  // per second: 87% of the way in 40 ms from a standstill
    static constexpr float kRest   = 32;  // easing shut after the last word

    explicit MouthMotion(const MouthPose& pose) : _pose(pose) {}

    // closure shuts the lips at once, so a P, B or M shows even when it lasts a single pose.
    const MouthPose& step(const MouthPose& goal, float rate, bool closure, float seconds);
    const MouthPose& pose() const { return _pose; }

private:
    MouthPose _pose;
    MouthPose _velocity{};
};

inline constexpr int kMouthPoints = 96;
inline constexpr int kStrokePoints = 30;

// The mouth's outline around centre: kMouthPoints points.
void MouthOutline(const MouthPose& pose, Point centre, Point* points);

// The outline of a curved stroke with round ends, from one point to another past a control point:
// kStrokePoints points.
void StrokeOutline(Point from, Point control, Point to, float thickness, Point* points);

struct Box {
    int left, top, right, bottom;  // right and bottom are one past the last pixel; empty if right <= left
};

// Add a filled, anti-aliased outline to an 8-bit coverage image. Returns the pixels it could have touched.
Box Fill(const Point* points, int count, uint8_t* coverage, int width, int height);

}  // namespace stackchan::lipsync
