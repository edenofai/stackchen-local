/*
 * Saga's face for AI.AGENT: honey-amber eyes, a mouth that shapes each sound as the speaker plays it, and a
 * Thinking look with the eyes up and aside under two brows.
 *
 * SPDX-License-Identifier: MIT
 */
#pragma once
#include "../default/default.h"
#include <stackchan/lipsync/face.h>

namespace stackchan::avatar {

class SagaAvatar : public Avatar {
public:
    void init(lv_obj_t* parent, const lv_font_t* font = &lv_font_montserrat_16);
    uitk::lvgl_cpp::Container* getPanel() const;

private:
    std::unique_ptr<uitk::lvgl_cpp::Container> _pannel;
};

/**
 * @brief An amber shape on the face, drawn from 8-bit coverage
 *
 */
class SagaLayer {
public:
    // The pixels from (left, top) on the 320 x 240 face.
    SagaLayer(lv_obj_t* parent, int left, int top, int width, int height);
    ~SagaLayer();

    uint8_t* pixels() const;
    int stride() const;
    void clear(const lipsync::Box& box);
    void redraw(const lipsync::Box& box);  // the pixels in box changed
    void move(int x, int y);               // from where it was made
    void setHidden(bool hidden);

private:
    lv_obj_t* _canvas;
    lv_draw_buf_t* _buffer;
    int _x, _y;
};

/**
 * @brief The stock eye in amber. While thinking it holds one look, whatever else moves the eyes
 *
 */
class SagaEye : public Feature {
public:
    SagaEye(lv_obj_t* parent, bool isLeftEye);

    void setPosition(const uitk::Vector2i& position) override;
    void setWeight(int weight) override;
    void setRotation(int rotation) override;
    void setEmotion(const Emotion& emotion) override;
    void setVisible(bool visible) override;
    void setSize(int size) override;

private:
    void show();

    bool _is_left_eye;
    bool _thinking = false;
    int _turn      = 0;  // tenths of a degree clockwise, as asked for
    int _shown_turn = 0;

    std::unique_ptr<uitk::lvgl_cpp::Container> _container;
    std::unique_ptr<uitk::lvgl_cpp::Container> _eye;
    std::unique_ptr<uitk::lvgl_cpp::Container> _eyelid;
    std::unique_ptr<SagaLayer> _brow;
};

/**
 * @brief The mouth. It follows the poses that arrive with speech; without them it is closed or, at weight 30
 * and above, open
 *
 */
class SagaMouth : public Feature {
public:
    explicit SagaMouth(lv_obj_t* parent);

    void setPosition(const uitk::Vector2i& position) override;
    void setRotation(int rotation) override;
    void setEmotion(const Emotion& emotion) override;
    void setVisible(bool visible) override;
    void _update() override;

private:
    void draw(const lipsync::MouthPose& pose);

    SagaLayer _layer;
    lipsync::Mood _mood     = lipsync::Mood::Neutral;
    lipsync::MouthMotion _motion;
    lipsync::MouthPose _drawn{};
    lipsync::Box _box{};
    float _tilt         = 0;  // degrees clockwise, from setRotation
    int64_t _stepped_us = 0;
    lipsync::Point _outline[lipsync::kMouthPoints];
};

}  // namespace stackchan::avatar
