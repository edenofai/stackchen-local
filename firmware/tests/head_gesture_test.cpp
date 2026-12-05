#include <cstdlib>
#include <iostream>
#include <thread>
#include <vector>
#include <hal/hal.h>
#include <stackchan/motion/motion.h>

static void check(bool condition, const char* message)
{
    if (!condition) {
        std::cerr << message << '\n';
        std::exit(1);
    }
}

class TestServo : public stackchan::motion::Servo {
public:
    int measured;
    bool feedback = true;
    bool stuck = false;
    bool stall = false;
    std::optional<int> stall_above;
    int bad_reads = 0;
    int reads = 0;
    bool torque = false;
    bool hardware_moving = false;
    unsigned feedback_delay_ms = 0;
    unsigned ack_delay_ms = 0;
    std::vector<int> commands;
    TestServo(int initial, int low, int high) : measured(initial) {
        set_angle_limit({low, high});
        setExternallyClocked();
    }
    bool readMeasuredAngle(int& angle) override {
        ++reads;
        if (bad_reads > 0) {
            --bad_reads;
            return false;
        }
        if (!feedback) return false;
        angle = measured;
        return true;
    }
    void setTorqueEnabled(bool enabled) override { torque = enabled; }
    int torque_reads = 0;
    bool getTorqueEnabled() override { ++torque_reads; return torque; }
    int moving_reads = 0;
    bool is_moving_impl() override {
        ++moving_reads;
        return hardware_moving;
    }
    void set_angle_impl(int angle) override {
        GetHAL().now += feedback_delay_ms;
        record_write_tick();
        commands.push_back(angle);
        GetHAL().now += ack_delay_ms;
        if (stall || (stall_above && angle > *stall_above)) stop_motion_at_angle(measured);
        else if (!stuck) measured = angle;
    }
    void tick(unsigned ms = 20) {
        GetHAL().now += ms;
        update();
    }
};

static void sweep(bool nod, int start, std::vector<int> endpoints)
{
    TestServo servo(start, nod ? 30 : -1280, nod ? 870 : 1280);
    check(servo.startGesture(1, nod) == "running", "start");
    int from = start;
    for (int to : endpoints) {
        int previous = from;
        for (int i = 1; i <= 20; ++i) {
            auto count = servo.commands.size();
            servo.tick(i % 2 ? 21 : 19);
            check(servo.commands.size() == count + 1, "one setpoint on every scheduled tick");
            const int angle = servo.commands.back();
            check(to > from ? previous <= angle && angle <= to : previous >= angle && angle >= to, "monotonic stroke");
            if (i == 1 || i == 20) check(std::abs(angle - previous) <= 1, "slow at reversal");
            if (i == 10) check(std::abs(2 * angle - from - to) <= 1, "halfway through stroke");
            previous = angle;
        }
        check(previous == to, "exact endpoint");
        from = to;
    }
    servo.tick();
    check(servo.gestureStatus(1, false) == "done", "confirmed return");
    check(servo.startGesture(1, nod) == "done", "retry does not replay");
}

static void endpoint_feedback()
{
    GetHAL().now = UINT32_MAX - 415;  // The first retry crosses clock wrap.
    TestServo servo(50, 30, 870);
    servo.bad_reads = 1;
    check(servo.startGesture(1, true) == "running" && servo.reads == 2, "recover transient start read");
    check(servo.isMoving(), "active gesture gates automatic motion even while driver reports rest");
    for (int i = 0; i < 20; ++i) servo.tick();
    const auto writes = servo.commands.size();
    servo.bad_reads = 1;
    servo.tick(10);  // The last 20 ms WritePos can still be in flight.
    int reads = servo.reads;
    check(servo.gestureRunning() && servo.commands.size() == writes, "hold endpoint on bad early sample");
    servo.tick(10);
    check(servo.reads == reads && servo.commands.size() == writes, "give the retry a full servo interval");
    servo.tick(10);
    check(servo.reads == reads + 1 && servo.commands.size() == writes + 1 && servo.gestureRunning(),
          "resume from valid feedback without reissuing the endpoint");

    // Next downward stroke reaches 5 degrees. First reading is 3 degrees late, then it settles.
    for (int i = 1; i < 20; ++i) servo.tick();
    servo.measured = 80;
    servo.tick(10);
    check(servo.gestureRunning(), "early lag is provisional");
    servo.measured = 50;
    servo.tick();
    for (int i = 1; i < 20; ++i) servo.tick();
    servo.feedback = false;
    servo.tick();
    check(servo.gestureRunning(), "retry budget resets at each endpoint");
    servo.tick();
    check(servo.gestureStatus(1, false) == "no_feedback", "bounded failure on persistent UART loss");
}

static void loaded_strokes()
{
    TestServo servo(50, 30, 870);
    servo.startGesture(1, true);
    for (int i = 0; i < 20; ++i) servo.tick();
    servo.stuck = true;
    servo.measured = 90;  // Moved 4 degrees from 5 towards 13, then stopped exactly between endpoints.
    servo.tick();
    servo.tick();
    check(servo.gestureRunning() && servo.commands.back() == 90,
          "accept measured travel on a loaded intermediate stroke");
    for (int i = 1; i < 20; ++i) servo.tick();
    servo.tick();
    servo.tick();
    check(servo.gestureStatus(1, false) == "missed_target", "stationary midpoint cannot pass opposite stroke");

    TestServo pitch(50, 30, 870);
    pitch.startGesture(1, true);
    for (int i = 0; i < 20; ++i) pitch.tick();
    pitch.measured = 90;
    pitch.stall_above = 90;  // Re-issuing a target past the physical stop triggers pitch stall protection.
    pitch.tick();
    pitch.tick();
    check(pitch.gestureRunning() && pitch.commands.back() == 90,
          "reverse from the measured angle without triggering a pitch stall");
    for (int i = 1; i < 20; ++i) pitch.tick();
    check(pitch.gestureRunning() && pitch.measured == 50, "complete the return stroke after a short dip");
    pitch.tick();
    check(pitch.gestureRunning(), "advance past the return endpoint");

    TestServo home(50, 30, 870);
    home.startGesture(2, true);
    for (int i = 0; i < 80; ++i) home.tick();
    home.measured = 80;
    home.tick();
    home.tick();
    check(home.gestureStatus(2, false) == "missed_target", "final return keeps its 2 degree accuracy");

    TestServo yaw(0, -1280, 1280);
    yaw.startGesture(1, false);
    for (int i = 0; i < 40; ++i) yaw.tick();  // The 16 degree sweep from -8 to +8.
    yaw.measured = 39;
    yaw.tick();
    yaw.tick();
    check(yaw.gestureStatus(1, false) == "missed_target", "reject over 4 degrees of error despite progress");

    TestServo blocked(0, -1280, 1280);
    blocked.startGesture(1, false);
    blocked.stuck = true;
    for (int i = 0; i < 21; ++i) blocked.tick();
    blocked.bad_reads = 1;
    blocked.tick();
    check(blocked.gestureStatus(1, false) == "no_feedback" && blocked.commands.back() == 0,
          "hold the last valid sample when the retry loses feedback");

    TestServo cancelled(0, -1280, 1280);
    cancelled.startGesture(1, false);
    cancelled.stuck = true;
    for (int i = 0; i < 21; ++i) cancelled.tick();
    cancelled.bad_reads = 1;
    check(cancelled.gestureStatus(1, true) == "cancelled" && cancelled.commands.back() == 0,
          "hold the last valid sample when cancel loses feedback during retry");
}

static void torque_release()
{
    for (bool cancel : {false, true}) {
        TestServo servo(50, 30, 870);
        servo.startGesture(3, true);
        for (int i = 0; i < (cancel ? 12 : 81); ++i) {
            servo.tick();
            check(servo.torque, "torque stays on during the gesture");
        }
        if (cancel) servo.cancelGesture();
        check(servo.gestureStatus(3, false) == (cancel ? "cancelled" : "done"), "gesture ended");
        for (int i = 0; i < 12; ++i) {
            servo.tick();
            check(servo.torque, "hold torque for 250 ms after the final write");
        }
        servo.hardware_moving = true;
        const int moving_before = servo.moving_reads;
        for (int i = 0; i < 50; ++i) servo.tick();
        const int moving_polls = servo.moving_reads - moving_before;
        check(moving_polls > 0 && moving_polls <= 4, "bound retries while the hardware reports motion");
        check(servo.torque, "wait for actual hardware rest");
        servo.hardware_moving = false;
        for (int i = 0; i < 13; ++i) servo.tick();
        check(!servo.torque, "release at the next check after settling");
        const int moves = servo.moving_reads, torques = servo.torque_reads;
        for (int i = 0; i < 50; ++i) servo.tick();
        check(servo.moving_reads == moves, "a released servo needs no background movement reads");
        check(servo.torque_reads > torques && servo.torque_reads - torques <= 4, "bound idle torque reads");
    }
    TestServo manual(50, 30, 870);
    manual.setAutoTorqueReleaseEnabled(false);
    manual.startGesture(4, true);
    manual.cancelGesture();
    for (int i = 0; i < 20; ++i) manual.tick();
    check(manual.torque, "respect disabled automatic release");
}

static void still_photo()
{
    auto yaw_servo = std::make_unique<TestServo>(0, -1280, 1280);
    auto pitch_servo = std::make_unique<TestServo>(50, 30, 870);
    auto& yaw = *yaw_servo;
    auto& pitch = *pitch_servo;
    stackchan::motion::Motion motion(std::move(yaw_servo), std::move(pitch_servo));
    GetHAL().now = 1000;
    motion.init();
    yaw.hardware_moving = true;
    check(!motion.tryHoldStillForPhoto(), "wait for yaw hardware");
    yaw.hardware_moving = false;
    pitch.hardware_moving = true;
    check(!motion.tryHoldStillForPhoto(), "wait for pitch hardware");
    pitch.hardware_moving = false;
    pitch.startGesture(1, true);
    check(!motion.tryHoldStillForPhoto(), "wait through a gesture reversal");
    pitch.cancelGesture();
    GetHAL().now += 20;
    motion.update();
    const auto yaw_writes = yaw.commands.size();

    auto hold = motion.tryHoldStillForPhoto();
    check(hold.owns_lock(), "allow a still photo");
    motion.moveYawWithSpeed(400, 150);
    GetHAL().now += 20;
    std::thread([&] { motion.update(); }).join();
    check(yaw.commands.size() == yaw_writes, "defer a turn during capture");
    hold.unlock();
    check(!motion.tryHoldStillForPhoto(), "wait for a queued turn");
    motion.update();
    check(yaw.commands.size() == yaw_writes + 1, "resume the turn after capture");
}

int main()
{
    still_photo();
    sweep(true, 30, {130, 50, 130, 50});
    sweep(true, 850, {770, 850, 770, 850});
    sweep(false, 0, {-80, 80, -80, 80, 0});
    sweep(false, -1280, {-1200, -1280, -1200, -1280});
    sweep(false, 1280, {1200, 1280, 1200, 1280});
    endpoint_feedback();
    loaded_strokes();
    torque_release();
    TestServo servo(100, 30, 870);
    servo.feedback = false;
    check(servo.startGesture(1, true) == "no_feedback", "refuse missing initial position");
    servo.feedback = true;
    servo.startGesture(2, true);
    check(servo.startGesture(3, true) == "busy", "concurrent start");
    check(servo.gestureStatus(3, true) == "unknown" && servo.gestureRunning(), "stale cancel");
    servo.stuck = true;
    for (int i = 0; i < 22; ++i) servo.tick();
    check(servo.gestureStatus(2, false) == "missed_target" && servo.commands.back() == 100, "stuck servo");
    servo.stuck = false;
    servo.startGesture(3, true);
    servo.ack_delay_ms = 11;  // A slow ack finishes 9 ms before the next scheduled tick.
    auto writes = servo.commands.size();
    servo.tick();
    servo.ack_delay_ms = 0;
    servo.tick(9);
    check(servo.commands.size() == writes + 2, "keep the next scheduled frame after slow ack");
    servo.tick(9);
    check(servo.commands.size() == writes + 2, "ignore an early wake");
    servo.feedback_delay_ms = 21;  // Pre-write driver feedback pushes this setpoint past the deadline.
    servo.tick(11);
    servo.feedback_delay_ms = 0;
    writes = servo.commands.size();
    servo.tick(1);
    check(servo.commands.size() == writes, "drop a bunched UART write");
    servo.tick(19);
    check(servo.commands.size() == writes + 1, "resume on the next scheduled tick");
    check(servo.gestureStatus(3, true) == "cancelled" && servo.commands.back() == servo.measured, "hold on cancel");
    servo.startGesture(4, true);
    servo.moveWithSpeed(300, 150);
    check(servo.gestureStatus(4, false) == "cancelled", "ordinary head move preempts gesture");
    servo.startGesture(5, true);
    servo.stall = true;
    servo.tick();
    check(servo.gestureStatus(5, false) == "stalled", "driver stall stops trajectory");
    TestServo limited(70, 50, 100);
    check(limited.startGesture(6, true) == "limited", "respect narrowed mechanical limits");
}
