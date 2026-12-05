/*
 * SPDX-License-Identifier: MIT
 */
#include "saga.h"
#include <esp_timer.h>
#include <algorithm>
#include <cmath>
#include <cstring>

using namespace uitk;
using namespace uitk::lvgl_cpp;
using namespace stackchan::avatar;
using namespace stackchan::lipsync;

namespace {

const lv_color_t kAmber = lv_color_hex(0xFFC24A);
const lv_color_t kBlack = lv_color_black();

constexpr int kFaceWidth = 320, kFaceHeight = 240;

// Eyes: the stock skin's places and sizes.
constexpr int kEyeX = 70, kEyeY = -16;  // from the middle of the face
constexpr int kEyeBox = 32, kEyeSize = 20;
constexpr int kReach  = 16;  // pixels a feature moves at position 100

// Thinking: both eyes up and aside, the far one narrowed, each turned a little outward, under a brow.
constexpr int kThinkX = 9, kThinkY = -5;
constexpr int kThinkLid[]  = {95, 82};  // left, right
constexpr int kThinkTurn   = 50;        // tenths of a degree
constexpr float kBrowThick = 3.4f;
constexpr Point kBrows[][3] = {{{80, 82}, {88, 80}, {98, 86}}, {{222, 90}, {232, 84}, {240, 86}}};

// Weight and turn of the left eye for each emotion, as in the stock skin. The right eye turns the other way.
constexpr int kEyeLooks[][2] = {{100, 0}, {72, 1550}, {70, 450}, {70, -400}, {100, 0}, {35, -50}};

// Mouth: its picture, and where the middle of a neutral mouth sits in it.
constexpr int kMouthLeft = 104, kMouthTop = 116, kMouthWidth = 112, kMouthHeight = 72;
constexpr Point kMouthCentre = {56, 30};  // (160, 146) on the face

constexpr int kOpenWeight = 30;      // without poses, a mouth this heavy is open
constexpr float kMaxTilt  = 10;

bool Moved(const MouthPose& a, const MouthPose& b)
{
    const auto apart = [&](float MouthPose::* part, float by) { return std::abs(a.*part - b.*part) >= by; };
    return apart(&MouthPose::width, 0.25f) || apart(&MouthPose::height, 0.25f) || apart(&MouthPose::bend, 0.25f) ||
           apart(&MouthPose::x, 0.25f) || apart(&MouthPose::y, 0.25f) || apart(&MouthPose::tilt, 0.25f) ||
           apart(&MouthPose::shoulder, 0.01f) || apart(&MouthPose::taper, 0.01f);
}

}  // namespace

/* -------------------------------------------------------------------------- */
/*                                   Avatar                                   */
/* -------------------------------------------------------------------------- */
void SagaAvatar::init(lv_obj_t* parent, const lv_font_t* font)
{
    _pannel = std::make_unique<Container>(parent);
    _pannel->align(LV_ALIGN_CENTER, 0, 0);
    _pannel->setSize(kFaceWidth, kFaceHeight);
    _pannel->setRadius(0);
    _pannel->setBorderWidth(0);
    _pannel->setBgColor(kBlack);
    _pannel->removeFlag(LV_OBJ_FLAG_SCROLLABLE);

    _key_elements.leftEye      = std::make_unique<SagaEye>(_pannel->get(), true);
    _key_elements.rightEye     = std::make_unique<SagaEye>(_pannel->get(), false);
    _key_elements.mouth        = std::make_unique<SagaMouth>(_pannel->get());
    _key_elements.speechBubble = std::make_unique<DefaultSpeechBubble>(_pannel->get(), kAmber, kBlack, font);
}

Container* SagaAvatar::getPanel() const
{
    return _pannel.get();
}

/* -------------------------------------------------------------------------- */
/*                                    Layer                                   */
/* -------------------------------------------------------------------------- */
SagaLayer::SagaLayer(lv_obj_t* parent, int left, int top, int width, int height)
{
    // Placed from the middle of the face, as the stock features are, so the panel's padding does not matter.
    _x = left + width / 2 - kFaceWidth / 2;
    _y = top + height / 2 - kFaceHeight / 2;

    _buffer = lv_draw_buf_create(width, height, LV_COLOR_FORMAT_A8, LV_STRIDE_AUTO);
    LV_ASSERT_MALLOC(_buffer);
    lv_draw_buf_clear(_buffer, nullptr);

    _canvas = lv_canvas_create(parent);
    lv_canvas_set_draw_buf(_canvas, _buffer);
    lv_obj_set_style_image_recolor(_canvas, kAmber, 0);
    lv_obj_set_style_image_recolor_opa(_canvas, LV_OPA_COVER, 0);
    lv_obj_align(_canvas, LV_ALIGN_CENTER, _x, _y);
}

SagaLayer::~SagaLayer()
{
    // The panel takes its children with it when it goes first.
    if (lv_obj_is_valid(_canvas)) {
        lv_obj_delete(_canvas);
    }
    lv_draw_buf_destroy(_buffer);
}

uint8_t* SagaLayer::pixels() const
{
    return _buffer->data;
}

int SagaLayer::stride() const
{
    return static_cast<int>(_buffer->header.stride);
}

void SagaLayer::clear(const Box& box)
{
    for (int y = box.top; y < box.bottom && box.right > box.left; y++) {
        std::memset(pixels() + y * stride() + box.left, 0, box.right - box.left);
    }
}

void SagaLayer::redraw(const Box& box)
{
    if (box.right <= box.left || box.bottom <= box.top) {
        return;
    }
    lv_area_t at;
    lv_obj_get_coords(_canvas, &at);
    const lv_area_t area = {at.x1 + box.left, at.y1 + box.top, at.x1 + box.right - 1, at.y1 + box.bottom - 1};
    lv_obj_invalidate_area(_canvas, &area);
}

void SagaLayer::move(int x, int y)
{
    lv_obj_set_pos(_canvas, _x + x, _y + y);
}

void SagaLayer::setHidden(bool hidden)
{
    if (hidden == lv_obj_has_flag(_canvas, LV_OBJ_FLAG_HIDDEN)) {
        return;
    }
    if (hidden) {
        lv_obj_add_flag(_canvas, LV_OBJ_FLAG_HIDDEN);
    } else {
        lv_obj_remove_flag(_canvas, LV_OBJ_FLAG_HIDDEN);
    }
}

/* -------------------------------------------------------------------------- */
/*                                    Eyes                                    */
/* -------------------------------------------------------------------------- */
SagaEye::SagaEye(lv_obj_t* parent, bool isLeftEye) : _is_left_eye(isLeftEye)
{
    _container = std::make_unique<Container>(parent);
    _container->setRadius(0);
    _container->setAlign(LV_ALIGN_CENTER);
    _container->setBorderWidth(0);
    _container->setBgOpa(0);
    _container->removeFlag(LV_OBJ_FLAG_SCROLLABLE);
    _container->setPadding(0, 0, 0, 0);
    _container->setTransformPivot(kEyeBox / 2, kEyeBox / 2);
    _container->setSize(kEyeBox, kEyeBox);

    _eye = std::make_unique<Container>(_container->get());
    _eye->setRadius(LV_RADIUS_CIRCLE);
    _eye->align(LV_ALIGN_CENTER, 0, 0);
    _eye->setBorderWidth(0);
    _eye->setBgColor(kAmber);
    _eye->removeFlag(LV_OBJ_FLAG_SCROLLABLE);

    _eyelid = std::make_unique<Container>(_container->get());
    _eyelid->setRadius(0);
    _eyelid->align(LV_ALIGN_CENTER, 0, 0);
    _eyelid->setBorderWidth(0);
    _eyelid->setBgColor(kBlack);
    _eyelid->removeFlag(LV_OBJ_FLAG_SCROLLABLE);

    // The brow, in a picture just large enough to hold it.
    Point stroke[kStrokePoints];
    const Point* brow = kBrows[isLeftEye ? 0 : 1];
    StrokeOutline(brow[0], brow[1], brow[2], kBrowThick, stroke);
    float left = stroke[0].x, right = left, top = stroke[0].y, bottom = top;
    for (const Point& point : stroke) {
        left   = std::min(left, point.x);
        right  = std::max(right, point.x);
        top    = std::min(top, point.y);
        bottom = std::max(bottom, point.y);
    }
    const int x = static_cast<int>(left) - 1, y = static_cast<int>(top) - 1;
    const int width = (static_cast<int>(right) + 3 - x) & ~1, height = (static_cast<int>(bottom) + 3 - y) & ~1;
    for (Point& point : stroke) {
        point = {point.x - x, point.y - y};
    }
    _brow = std::make_unique<SagaLayer>(parent, x, y, width, height);
    Fill(stroke, kStrokePoints, _brow->pixels(), _brow->stride(), height);

    _weight = 100;
    show();
}

void SagaEye::setPosition(const Vector2i& position)
{
    Element::setPosition(position);
    show();
}

void SagaEye::setWeight(int weight)
{
    Feature::setWeight(weight);
    show();
}

void SagaEye::setRotation(int rotation)
{
    Element::setRotation(rotation);
    _turn = rotation;
    show();
}

void SagaEye::setEmotion(const Emotion& emotion)
{
    if (getIgnoreEmotion()) {
        return;
    }
    const auto& look = kEyeLooks[static_cast<int>(emotion)];
    _thinking        = emotion == Emotion::Doubt;
    _weight          = look[0];
    _turn            = _is_left_eye ? look[1] : -look[1];
    show();
}

void SagaEye::setVisible(bool visible)
{
    Element::setVisible(visible);
    _container->setHidden(!visible);
    show();
}

void SagaEye::setSize(int size)
{
    Feature::setSize(size);
    show();
}

void SagaEye::show()
{
    // What the blink and gaze ask for is remembered while thinking, and shown again afterwards.
    const int side = _is_left_eye ? -1 : 1;
    int x = side * kEyeX, y = kEyeY, size = kEyeSize, lid = _weight, turn = _turn;
    if (_thinking) {
        x += kThinkX;
        y += kThinkY;
        lid  = kThinkLid[_is_left_eye ? 0 : 1];
        turn = side * kThinkTurn;
    } else {
        x += map_range(_position.x, -100, 100, -kReach, kReach);
        y += map_range(_position.y, -100, 100, -kReach, kReach);
        size = map_range(_size, -100, 100, 8, kEyeBox);
    }
    _eye->setSize(size, size);
    _eyelid->setSize(size, size);
    _eyelid->setY(-size * lid / 100);
    _container->setPos(x, y);
    if (turn != _shown_turn) {  // a restyle redraws the eye even when nothing changed
        _container->setRotation(turn);
        _shown_turn = turn;
    }
    _brow->setHidden(!_thinking || !_visible);
}

/* -------------------------------------------------------------------------- */
/*                                    Mouth                                   */
/* -------------------------------------------------------------------------- */
SagaMouth::SagaMouth(lv_obj_t* parent)
    : _layer(parent, kMouthLeft, kMouthTop, kMouthWidth, kMouthHeight),
      _motion(MouthGoal(Viseme::Rest, Mood::Neutral))
{
    draw(_motion.pose());
}

void SagaMouth::setPosition(const Vector2i& position)
{
    Element::setPosition(position);
    _layer.move(map_range(_position.x, -100, 100, -kReach, kReach),
                map_range(_position.y, -100, 100, -kReach, kReach));
}

void SagaMouth::setRotation(int rotation)
{
    Element::setRotation(rotation);
    // Tenths of a degree, given either as -30 or as 3570.
    int turn = rotation % 3600;
    if (turn > 1800) turn -= 3600;
    if (turn < -1800) turn += 3600;
    _tilt = std::clamp(turn / 10.0f, -kMaxTilt, kMaxTilt);
}

void SagaMouth::setEmotion(const Emotion& emotion)
{
    if (getIgnoreEmotion()) {
        return;
    }
    _mood = static_cast<Mood>(emotion);
}

void SagaMouth::setVisible(bool visible)
{
    Element::setVisible(visible);
    _layer.setHidden(!visible);
}

void SagaMouth::_update()
{
    const int64_t now   = esp_timer_get_time();
    const float seconds = std::clamp((now - _stepped_us) / 1e6f, 0.0f, 0.1f);
    _stepped_us         = now;

    Viseme viseme;
    if (!Visemes().At(now, viseme)) {
        viseme = getWeight() >= kOpenWeight ? Viseme::Schwa : Viseme::Rest;
    }

    MouthPose goal = MouthGoal(viseme, _mood);
    goal.tilt += _tilt;
    const float rate = viseme == Viseme::Rest ? MouthMotion::kRest : MouthMotion::kSpeech;
    const MouthPose& pose = _motion.step(goal, rate, viseme == Viseme::Closed, seconds);
    if (Moved(pose, _drawn)) {
        draw(pose);
    }
}

void SagaMouth::draw(const MouthPose& pose)
{
    const Box before = _box;
    _layer.clear(before);
    MouthOutline(pose, kMouthCentre, _outline);
    _box   = Fill(_outline, kMouthPoints, _layer.pixels(), _layer.stride(), kMouthHeight);
    _drawn = pose;
    _layer.redraw(before);
    _layer.redraw(_box);
}
