/*
 * SPDX-License-Identifier: MIT
 */
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <vector>
#include <stackchan/lipsync/face.h>

namespace {

using namespace stackchan::lipsync;

void expect(bool ok, const char* label)
{
    if (!ok) {
        std::cerr << label << '\n';
        std::exit(1);
    }
}

void expectNear(float actual, float expected, float within, const char* label)
{
    if (!(std::abs(actual - expected) <= within)) {
        std::cerr << label << ": expected " << expected << ", got " << actual << '\n';
        std::exit(1);
    }
}

void expectPose(const VisemeClock& clock, int64_t time_us, Viseme expected, const char* label)
{
    Viseme pose;
    expect(clock.At(time_us, pose) && pose == expected, label);
}

void expectSilent(const VisemeClock& clock, int64_t time_us, const char* label)
{
    Viseme pose;
    expect(!clock.At(time_us, pose), label);
}

void testParse()
{
    // The same packet the bridge's tests check: closed, EE, OO, then Opus.
    const uint8_t golden[] = {0x01, 0x35, 0x58};
    uint16_t visemes = 0;
    expect(ParseVisemes(golden, sizeof(golden), visemes) && visemes == 0x0135, "golden packet");

    expect(!ParseVisemes(golden, 2, visemes), "poses with no audio");
    const uint8_t unknown[] = {0x00, 0x09, 0x58};
    expect(!ParseVisemes(unknown, sizeof(unknown), visemes), "a pose that does not exist");
    const uint8_t plain[] = {0x58, 0x01, 0x35};  // Opus with no poses in front
    expect(!ParseVisemes(plain, sizeof(plain), visemes), "the spare bits are zero");
    expect(visemes == 0x0135, "a refused packet changes nothing");
}

void testClock()
{
    constexpr int64_t kFrame = 120'000, kThird = 40'000, kLatency = VisemeClock::kOutputLatencyUs;
    VisemeClock clock;
    expect(!clock.enabled(), "off until the server asks");

    const int64_t first = 1'000'000;
    clock.Play(0x0135, kFrame, first);
    expectSilent(clock, first - 1, "before the first frame");
    expectPose(clock, first, Viseme::Closed, "first third");
    expectPose(clock, first + kThird, Viseme::EE, "second third");
    expectPose(clock, first + 2 * kThird, Viseme::OO, "last third");
    expectPose(clock, first + kFrame + kLatency - 1, Viseme::OO, "last samples still in DMA");
    expectSilent(clock, first + kFrame + kLatency, "after the only frame");

    // Written while the first is still playing: it starts where the first ends.
    clock.Play(0x0467, kFrame, 1'060'000);
    expectPose(clock, first + kFrame - 1, Viseme::OO, "early write preserves the preceding slot");
    expectPose(clock, first + kFrame, Viseme::AH, "frames chain");
    expectPose(clock, first + 2 * kFrame + kLatency - 1, Viseme::Schwa, "end of the chained frame");

    // After an underrun all three poses are visible for every phase of the 25 Hz UI tick.
    const int64_t restart = 2'000'000;
    clock.Play(0x0135, kFrame, restart);
    expectSilent(clock, restart - 1, "the gap is silent");
    for (int64_t phase : {0, 10'000, 20'000, 39'999}) {
        expectPose(clock, restart + phase, Viseme::Closed, "first closure after underrun");
        expectPose(clock, restart + phase + kThird, Viseme::EE, "second slot after underrun");
        expectPose(clock, restart + phase + 2 * kThird, Viseme::OO, "third slot after underrun");
    }

    // A long reply: the frame playing is always there.
    int64_t now = 3'000'000;
    for (int i = 0; i < 20; i++, now += kFrame) {
        clock.Play(i % 2 ? 0x0333 : 0x0555, kFrame, now);
        expectPose(clock, 3'000'000 + kLatency + i * kFrame, i % 2 ? Viseme::EE : Viseme::OO, "long reply");
    }
}

void testPlaybackTail()
{
    VisemeClock clock;
    constexpr int64_t first = 1'000'000, frame = 120'000;
    clock.SetEnabled(true);
    clock.Play(0x0000, frame, first);
    clock.Play(0x0135, frame, first + 60'000);  // the speaker still has the first frame in DMA
    const auto start = first + frame + VisemeClock::kOutputLatencyUs;
    const auto show = start - VisemeClock::kPictureLeadUs;
    expectPose(clock, show - 1, Viseme::Rest, "buffered rest before speech");
    expectPose(clock, show, Viseme::Closed, "buffered speech gets the full picture lead");

    // Listening can resume and queue a plain chime while the final vowel is still audible.
    clock.SetEnabled(false);
    for (int i = 0; i < 6; ++i) {
        clock.Play(kNoVisemes, 10'000, start + 60'000 + i * 10'000);
    }
    expectPose(clock, start + frame - 1, Viseme::OO, "committed tail survives the end of speech");
    expectSilent(clock, start + frame, "pose expires with the last sample");

    clock.SetEnabled(true);
    clock.Play(0x0135, frame, start + frame + 10'000);
    expectSilent(clock, start + frame + 9'999, "no pose before the next write");
    expectPose(clock, start + frame + 10'000, Viseme::Closed, "next utterance starts with its closure");
    expectPose(clock, start + 2 * frame + 60'000 - 1, Viseme::OO, "plain PCM counts toward the speaker clock");
    expectSilent(clock, start + 2 * frame + 60'000, "next utterance expires on time");
}

void testGoals()
{
    const MouthPose closed = MouthGoal(Viseme::Closed, Mood::Neutral);
    expectNear(closed.width, 76, 0, "closed width");
    expectNear(closed.height, 4, 0, "closed height");
    expectNear(closed.bend, 0, 0, "closed bend");

    // Thinking: short, to one side, a little askew.
    const MouthPose thinking = MouthGoal(Viseme::Rest, Mood::Doubt);
    expectNear(thinking.width, 52, 0, "thinking width");
    expectNear(thinking.x, 6, 0, "thinking x");
    expectNear(thinking.y, 1, 0, "thinking y");
    expectNear(thinking.tilt, -1, 0, "thinking tilt");
    expectNear(MouthGoal(Viseme::AH, Mood::Doubt).width, 54 - 24 * 0.2f * 0.34f, 1e-4f, "speaking while thinking");

    // A smile bends the closed mouth fully and leaves OO almost round.
    expectNear(MouthGoal(Viseme::Rest, Mood::Happy).bend, 12, 0, "smile");
    expectNear(MouthGoal(Viseme::OO, Mood::Happy).bend, 0.6f, 1e-4f, "smiling OO");
    expectNear(MouthGoal(Viseme::AH, Mood::Sad).y, 2, 0, "the mouth opens about the line it closes on");
}

void testMotion()
{
    const MouthPose rest = MouthGoal(Viseme::Rest, Mood::Neutral), ah = MouthGoal(Viseme::AH, Mood::Neutral);
    const auto opened = [&](const MouthPose& pose) { return (pose.height - rest.height) / (ah.height - rest.height); };

    MouthMotion once(rest);
    once.step(ah, MouthMotion::kSpeech, false, 0.04f);
    expectNear(opened(once.pose()), 0.874f, 0.005f, "one pose's time opens the mouth 87%");

    MouthMotion twice(rest);
    twice.step(ah, MouthMotion::kSpeech, false, 0.02f);
    twice.step(ah, MouthMotion::kSpeech, false, 0.02f);
    expectNear(twice.pose().height, once.pose().height, 1e-3f, "the tick length does not matter");
    expectNear(twice.pose().width, once.pose().width, 1e-3f, "the tick length does not matter");

    MouthMotion settle(rest);
    for (int i = 0; i < 50; i++) {
        settle.step(ah, MouthMotion::kSpeech, false, 0.02f);
        expect(settle.pose().height <= ah.height + 1e-3f, "no overshoot");
    }
    expectNear(settle.pose().height, ah.height, 1e-2f, "settles on the goal");

    // P, B and M shut the lips within the tick, while the width still eases.
    const MouthPose closed = MouthGoal(Viseme::Closed, Mood::Neutral);
    settle.step(closed, MouthMotion::kSpeech, true, 0.02f);
    expectNear(settle.pose().height, closed.height, 0, "closure height");
    expectNear(settle.pose().shoulder, closed.shoulder, 0, "closure shoulder");
    expect(settle.pose().width > ah.width && settle.pose().width < closed.width, "closure width eases");
}

void testFill()
{
    constexpr int kWidth = 112, kHeight = 72, kGuard = 3 * kWidth;
    constexpr Point kCentre = {56, 30};
    Point outline[kMouthPoints];
    const auto render = [&](const MouthPose& pose, Point centre, Box& box) {
        std::vector<uint8_t> image(kGuard + kWidth * kHeight + kGuard, 0);
        MouthOutline(pose, centre, outline);
        box = Fill(outline, kMouthPoints, image.data() + kGuard, kWidth, kHeight);
        for (int i = 0; i < kGuard; i++) {
            expect(image[i] == 0 && image[image.size() - 1 - i] == 0, "nothing outside the picture");
        }
        return std::vector<uint8_t>(image.begin() + kGuard, image.end() - kGuard);
    };
    const auto ink = [](const std::vector<uint8_t>& image) {
        float sum = 0;
        for (uint8_t pixel : image) sum += pixel;
        return sum / 255;
    };

    Box box;
    const MouthPose ah = MouthGoal(Viseme::AH, Mood::Neutral);
    const auto open  = render(ah, kCentre, box);
    expect(box.left >= 56 - 28 && box.right <= 56 + 28 && box.top >= 30 - 18 && box.bottom <= 30 + 18,
           "the open mouth is where its pose says");
    expect(ink(open) > 0.7f * ah.width * ah.height && ink(open) < ah.width * ah.height, "the open mouth is filled");
    for (int y = 0; y < kHeight; y++) {
        for (int x = 0; x < kWidth; x++) {
            const int inside = y >= box.top && y < box.bottom && x >= box.left && x < box.right;
            expect(inside || open[y * kWidth + x] == 0, "nothing outside the box");
            expect(std::abs(open[y * kWidth + x] - open[y * kWidth + kWidth - 1 - x]) <= 2, "left matches right");
        }
    }
    expect(open[30 * kWidth + 56] == 255, "solid in the middle");
    expect(std::abs(box.top + box.bottom - 2 * 30) <= 1, "opens as far up as down");

    // The closed mouth is a bar 76 by 4 with round ends.
    const auto closed = render(MouthGoal(Viseme::Closed, Mood::Neutral), kCentre, box);
    expectNear(ink(closed), 76 * 4, 76 * 4 * 0.1f, "closed mouth area");
    expect(box.bottom - box.top <= 5, "closed mouth height");

    // Every pose in every mood fits the picture, tilted as far as the face tilts it.
    for (int mood = 0; mood < 6; mood++) {
        for (int viseme = 0; viseme < kVisemes; viseme++) {
            for (float tilt : {-10.0f, 10.0f}) {
                MouthPose pose = MouthGoal(static_cast<Viseme>(viseme), static_cast<Mood>(mood));
                pose.tilt += tilt;
                render(pose, kCentre, box);
                expect(box.left > 0 && box.top > 0 && box.right < kWidth && box.bottom < kHeight, "poses fit");
            }
        }
    }

    // One that hangs off the picture is cut at its edge.
    render(ah, {-10, -5}, box);
    expect(box.left == 0 && box.top == 0 && box.right > 0 && box.bottom > 0, "cut at the edge");
    render(ah, {300, 300}, box);
    expect(box.right <= box.left || box.bottom <= box.top, "off the picture");
}

void testStroke()
{
    constexpr int kWidth = 24, kHeight = 12;
    Point stroke[kStrokePoints];
    StrokeOutline({3, 5}, {11, 3}, {21, 9}, 3.4f, stroke);
    std::vector<uint8_t> image(kWidth * kHeight, 0);
    const Box box = Fill(stroke, kStrokePoints, image.data(), kWidth, kHeight);
    expect(box.left >= 1 && box.right <= 23 && box.top >= 1 && box.bottom <= 11, "stroke bounds");
    float sum = 0;
    for (uint8_t pixel : image) sum += pixel;
    // About its length times its thickness, with half a circle at each end.
    expectNear(sum / 255, 19.2f * 3.4f + 3.14159f * 1.7f * 1.7f, 6, "stroke area");
    expect(image[5 * kWidth + 12] == 255, "solid along the middle");
}

}  // namespace

int main()
{
    testParse();
    testClock();
    testPlaybackTail();
    testGoals();
    testMotion();
    testFill();
    testStroke();
    return 0;
}
