/*
 * SPDX-License-Identifier: MIT
 */
#include "face.h"
#include <algorithm>
#include <cmath>

namespace stackchan::lipsync {

namespace {

constexpr float kPi = 3.14159265f;

struct Shape {
    float width, height, shoulder, taper;
    float mood;  // how much of the mood's bend, tilt and narrowing this pose keeps
};
constexpr Shape kShapes[kVisemes] = {
    {76, 4, 0.97f, 0, 1},           // Rest
    {76, 4, 0.97f, 0, 1},           // Closed: P, B, M
    {36, 8, 0.84f, 0, 0.60f},       // Narrow: other consonants
    {88, 14, 0.46f, 0, 0.72f},      // EE
    {54, 34, 0.26f, 0.12f, 0.34f},  // AH
    {25, 27, 0, 0, 0.05f},          // OO
    {65, 25, 0.35f, 0.12f, 0.56f},  // EH
    {48, 25, 0.23f, 0.07f, 0.49f},  // Schwa
    {39, 33, 0.06f, 0.05f, 0.12f},  // OH
};

struct Look {
    float bend, tilt, widen, x, y;
};
constexpr Look kLooks[] = {
    {0, 0, 0, 0, 0},      // Neutral
    {12, 0, 5, 0, -1},    // Happy: a smile
    {-2, 0, -6, 0, -1},   // Angry: pressed
    {-10, 0, -4, 0, 2},   // Sad: a frown
    {-1, -1, -24, 6, 1},  // Doubt: short, off to one side, a little askew
    {0, 0, -12, 0, 3},    // Sleepy: small and low
};

constexpr float MouthPose::* kParts[] = {&MouthPose::width, &MouthPose::height, &MouthPose::shoulder,
                                         &MouthPose::taper, &MouthPose::bend,   &MouthPose::tilt,
                                         &MouthPose::x,     &MouthPose::y};

}  // namespace

MouthPose MouthGoal(Viseme viseme, Mood mood)
{
    const Shape& shape = kShapes[static_cast<int>(viseme)];
    const Look& look   = kLooks[static_cast<int>(mood)];
    const bool closed  = viseme == Viseme::Rest || viseme == Viseme::Closed;
    // The doubtful mouth is much shorter at rest. Speaking through it keeps a fifth of that.
    const float widen = look.widen * (mood == Mood::Doubt && !closed ? 0.2f : 1);
    return {shape.width + shape.mood * widen, shape.height,  shape.shoulder, shape.taper, look.bend * shape.mood,
            look.tilt * shape.mood,           look.x,        look.y};
}

const MouthPose& MouthMotion::step(const MouthPose& goal, float rate, bool closure, float seconds)
{
    // A critically damped spring, solved exactly so the step length does not matter.
    const float decay = std::exp(-rate * seconds);
    for (const auto part : kParts) {
        float& value = _pose.*part;
        float& speed = _velocity.*part;
        if (closure && (part == &MouthPose::height || part == &MouthPose::shoulder)) {
            value = goal.*part;
            speed = 0;
            continue;
        }
        const float away = value - goal.*part;
        const float pull = speed + rate * away;
        value = goal.*part + (away + pull * seconds) * decay;
        speed = (speed - rate * pull * seconds) * decay;
    }
    return _pose;
}

void MouthOutline(const MouthPose& pose, Point centre, Point* points)
{
    constexpr int kKnots = kMouthPoints / 2;
    const float shoulder = std::clamp(pose.shoulder, 0.0f, 0.97f);
    const float turn = pose.tilt * kPi / 180, cosine = std::cos(turn), sine = std::sin(turn);
    const auto knot = [&](int i) -> Point {
        const float angle = 2 * kPi * i / kKnots, u = std::cos(angle), v = std::sin(angle);
        const float x = pose.width / 2 * u * (1 - pose.taper * v);
        const float y = pose.height / 2 * v / std::sqrt(1 - shoulder * u * u) + pose.bend * (0.45f - u * u);
        return {centre.x + pose.x + x * cosine - y * sine, centre.y + pose.y + x * sine + y * cosine};
    };
    // A smooth curve that the knots pull on: it runs through the middle of each side.
    Point before = knot(kKnots - 1), at = knot(0);
    for (int i = 0; i < kKnots; i++) {
        const Point after = knot((i + 1) % kKnots);
        points[2 * i]     = {(before.x + at.x) / 2, (before.y + at.y) / 2};
        points[2 * i + 1] = {(before.x + 6 * at.x + after.x) / 8, (before.y + 6 * at.y + after.y) / 8};
        before = at;
        at     = after;
    }
}

void StrokeOutline(Point from, Point control, Point to, float thickness, Point* points)
{
    constexpr int kSteps = 9, kCap = (kStrokePoints - 2 * (kSteps + 1)) / 2;
    const float half = thickness / 2;
    Point spine[kSteps + 1], across[kSteps + 1];
    for (int i = 0; i <= kSteps; i++) {
        const float t = static_cast<float>(i) / kSteps, s = 1 - t;
        spine[i] = {s * s * from.x + 2 * s * t * control.x + t * t * to.x,
                    s * s * from.y + 2 * s * t * control.y + t * t * to.y};
        const float dx = s * (control.x - from.x) + t * (to.x - control.x);
        const float dy = s * (control.y - from.y) + t * (to.y - control.y);
        const float length = std::max(std::hypot(dx, dy), 1e-6f);
        across[i] = {-dy / length * half, dx / length * half};
    }
    int count = 0;
    const auto cap = [&](const Point& end, const Point& side) {  // half a circle, from one side round to the other
        for (int i = 1; i <= kCap; i++) {
            const float angle = kPi * i / (kCap + 1), cosine = std::cos(angle), sine = std::sin(angle);
            points[count++] = {end.x + side.x * cosine + side.y * sine, end.y + side.y * cosine - side.x * sine};
        }
    };
    for (int i = 0; i <= kSteps; i++) points[count++] = {spine[i].x + across[i].x, spine[i].y + across[i].y};
    cap(spine[kSteps], across[kSteps]);
    for (int i = kSteps; i >= 0; i--) points[count++] = {spine[i].x - across[i].x, spine[i].y - across[i].y};
    cap(spine[0], {-across[0].x, -across[0].y});
}

Box Fill(const Point* points, int count, uint8_t* coverage, int width, int height)
{
    constexpr int kRows = 4;        // samples down each pixel; across, coverage is exact
    constexpr int kCrossings = 16;  // an outline here crosses a row twice, or four times where it bends

    float left = points[0].x, right = left, top = points[0].y, bottom = top;
    for (int i = 1; i < count; i++) {
        left   = std::min(left, points[i].x);
        right  = std::max(right, points[i].x);
        top    = std::min(top, points[i].y);
        bottom = std::max(bottom, points[i].y);
    }
    const Box box = {std::clamp(static_cast<int>(std::floor(left)), 0, width),
                     std::clamp(static_cast<int>(std::floor(top)), 0, height),
                     std::clamp(static_cast<int>(std::ceil(right)), 0, width),
                     std::clamp(static_cast<int>(std::ceil(bottom)), 0, height)};

    for (int y = box.top; y < box.bottom; y++) {
        for (int row = 0; row < kRows; row++) {
            const float level = y + (row + 0.5f) / kRows;
            float crossings[kCrossings];
            int found = 0;
            for (int i = 0; i < count && found < kCrossings; i++) {
                const Point& a = points[i];
                const Point& b = points[(i + 1) % count];
                if ((a.y <= level) != (b.y <= level)) {
                    crossings[found++] = a.x + (level - a.y) * (b.x - a.x) / (b.y - a.y);
                }
            }
            std::sort(crossings, crossings + found);
            for (int i = 0; i + 1 < found; i += 2) {
                const float from = std::max(crossings[i], 0.0f);
                const float to   = std::min(crossings[i + 1], static_cast<float>(width));
                for (int x = static_cast<int>(from); x < to; x++) {
                    const float inside = std::min(to, x + 1.0f) - std::max(from, static_cast<float>(x));
                    uint8_t& pixel     = coverage[y * width + x];
                    pixel = static_cast<uint8_t>(std::min(255, pixel + static_cast<int>(inside * 256 / kRows + 0.5f)));
                }
            }
        }
    }
    return box;
}

}  // namespace stackchan::lipsync
