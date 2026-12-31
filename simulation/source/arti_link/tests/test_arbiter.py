"""Controller command rules on the simulated robot (no network)."""

from interfaces import MAJOR, Mode, StopLevel
from interfaces import ros2
from arti_link.arbiter import STAND, WALK, Arbiter, Target
from arti_link.backend import KinematicBackend


def cmd(seq, request=WALK, vx=0.1, valid_for=1.0, major=MAJOR, **kw):
    base = dict(major=major, minor=0, stamp=0.0, seq=seq, source=2, request=request, vx=vx, vy=0.0, wz=0.0,
                dz=0.0, roll=0.0, pitch=0.0, yaw=0.0, valid_for=valid_for)
    base.update(kw)
    return ros2.JoyCommand(**base)


def hb(major=MAJOR):
    return ros2.Heartbeat(major=major, minor=0, stamp=0.0, component="gw", counter=1)


def test_walk_expires_to_stand():
    a = Arbiter()
    assert a.on_command(0.0, cmd(1, valid_for=1.0))
    assert a.tick(0.5).policy == WALK
    t = a.tick(1.01)
    assert t.policy == STAND and t.walk == (0.0, 0.0, 0.0)


def test_watchdog_trips_on_lost_heartbeat():
    a = Arbiter(watchdog_timeout=0.3)
    a.on_heartbeat(0.0, hb())
    a.on_command(0.0, cmd(1, valid_for=10.0))
    assert a.tick(0.2).policy == WALK
    t = a.tick(0.31)
    assert a.watchdog_tripped and t.policy == STAND and t.walk == (0.0, 0.0, 0.0)


def test_stop_and_joystick_ignore_commands():
    a = Arbiter()
    a.set_stop(StopLevel.EMERGENCY)
    assert not a.on_command(0.0, cmd(1))
    a.set_stop(StopLevel.NONE)
    a.set_mode(Mode.JOYSTICK)
    assert not a.on_command(0.0, cmd(2))
    assert a.last_command_seq == 0


def test_unknown_reserved_and_other_major_ignored():
    a = Arbiter()
    assert not a.on_command(0.0, cmd(1, request=3))  # e-stop is never taken from a command
    assert not a.on_command(0.0, cmd(2, request=9))
    assert not a.on_command(0.0, cmd(3, major=MAJOR + 1))
    assert a.tick(0.1).policy == STAND


def test_kinematic_backend_switch_and_track():
    b = KinematicBackend(switch_time=0.2, tau=0.1)
    a = Arbiter()
    a.on_command(0.0, cmd(1, vx=0.1, valid_for=5.0))
    t, s = 0.0, None
    for _ in range(100):
        t += 0.02
        s = b.step(a.tick(t), 0.02, frozen=False)
    assert s.policy == WALK and abs(s.meas[0] - 0.1) < 0.002


def test_frozen_backend_does_not_move():
    # 100 steps = 2.0 s, well past the default switch_time (0.4 s): not frozen, the robot walks by then
    def steps(frozen):
        b = KinematicBackend()
        a = Arbiter()
        assert a.on_command(0.0, cmd(1, valid_for=10.0))
        for i in range(1, 101):
            target = a.tick(0.02 * i)
            assert target.policy == WALK and target.walk == (0.1, 0.0, 0.0)  # walk is asked for the whole time
            yield b.step(target, 0.02, frozen=frozen)

    for s in steps(frozen=True):
        assert s.policy == STAND and s.meas == (0.0, 0.0, 0.0) and s.cmd == (0.0, 0.0, 0.0)
    *_, s = steps(frozen=False)  # the same command moves the robot: only the stop held it
    assert s.policy == WALK and s.meas[0] > 0.09


def test_released_stop_does_not_resume_walk():
    a = Arbiter()
    assert a.on_command(0.0, cmd(1, valid_for=10.0))
    assert a.tick(0.1).policy == WALK
    a.set_stop(StopLevel.EMERGENCY)
    assert a.tick(0.2) == Target(STAND)
    a.set_stop(StopLevel.NONE)  # released well inside valid_for of command 1
    for now in (0.3, 5.0, 9.9):
        t = a.tick(now)
        assert t.policy == STAND and t.walk == (0.0, 0.0, 0.0)
    assert a.on_command(10.0, cmd(2, valid_for=1.0)) and a.tick(10.1).policy == WALK  # a new command walks again


def test_released_stop_does_not_resume_stand_pose():
    a = Arbiter()
    assert a.on_command(0.0, cmd(1, request=STAND, dz=-0.05, valid_for=10.0))
    assert a.tick(0.1).stand == (-0.05, 0.0, 0.0, 0.0)
    a.set_stop(StopLevel.PROTECTIVE)
    a.set_stop(StopLevel.NONE)
    assert a.tick(0.2) == Target(STAND)


def test_non_finite_valid_for_refused():
    a = Arbiter()
    for seq, valid_for in enumerate((float("nan"), float("inf"), float("-inf")), start=1):
        assert not a.on_command(0.0, cmd(seq, valid_for=valid_for))
    assert a.ignored == 3 and a.last_command_seq == 0
    assert a.tick(0.1) == Target(STAND)


def test_command_refused_after_heartbeat_lost():
    a = Arbiter(watchdog_timeout=0.3)
    a.on_heartbeat(0.0, hb())
    assert a.on_command(0.1, cmd(1, valid_for=10.0))
    # no tick between the loss and the command: the command itself must not get through
    assert not a.on_command(0.5, cmd(2, valid_for=10.0))
    assert a.watchdog_tripped and a.ignored == 1 and a.last_command_seq == 1
    assert a.tick(0.5) == Target(STAND)
    assert not a.on_command(0.6, cmd(3, valid_for=10.0))  # still lost after the trip
    assert a.watchdog_tripped and a.tick(0.6).policy == STAND
    a.on_heartbeat(0.7, hb())  # back: commands are taken again
    assert a.on_command(0.7, cmd(4, valid_for=1.0)) and not a.watchdog_tripped
    assert a.tick(0.8).policy == WALK and a.last_command_seq == 4


def test_command_taken_before_first_heartbeat():
    # intended difference to the controller (controller/ros2/i3_arbiter.hpp refuses these)
    a = Arbiter(watchdog_timeout=0.3)
    assert a.on_command(5.0, cmd(1, valid_for=1.0))
    assert a.tick(5.5).policy == WALK and not a.watchdog_tripped


def test_switch_command_seq_keeps_the_requesting_command():
    a = Arbiter()
    assert a.switch_command_seq == {WALK: 0, STAND: 0}
    assert a.on_command(0.0, cmd(5, request=WALK, valid_for=5.0))
    assert a.on_command(0.1, cmd(6, request=ros2.REQUEST_NONE, valid_for=5.0))  # same policy, new values
    assert a.on_command(0.2, cmd(7, request=WALK, valid_for=5.0))
    assert a.last_command_seq == 7 and a.switch_command_seq[WALK] == 5
    assert a.on_command(0.3, cmd(8, request=STAND, valid_for=5.0))
    assert a.on_command(0.4, cmd(9, request=ros2.REQUEST_NONE, dz=-0.02, valid_for=5.0))
    assert a.last_command_seq == 9 and a.switch_command_seq == {WALK: 5, STAND: 8}
    assert not a.on_command(0.5, cmd(10, request=WALK, valid_for=0.0))  # a refused command changes nothing
    assert a.switch_command_seq == {WALK: 5, STAND: 8}


def test_switch_command_seq_is_zero_without_a_command():
    def walking(**kw):  # stand was once asked for by command 2: that seq must not stay behind a later stand
        a = Arbiter(**kw)
        assert a.on_command(0.0, cmd(1, valid_for=1.0))
        assert a.on_command(0.0, cmd(2, request=STAND, valid_for=1.0))
        assert a.on_command(0.0, cmd(3, valid_for=1.0))
        assert a.target.policy == WALK and a.switch_command_seq == {WALK: 3, STAND: 2}
        return a

    a = walking()  # valid_for over
    assert a.tick(1.01).policy == STAND and a.switch_command_seq[STAND] == 0
    a = walking(watchdog_timeout=0.3)  # heartbeat lost
    a.on_heartbeat(0.0, hb())
    assert a.tick(0.31).policy == STAND and a.switch_command_seq[STAND] == 0
    a = walking()  # stop
    a.set_stop(StopLevel.EMERGENCY)
    assert a.target.policy == STAND and a.switch_command_seq[STAND] == 0
    a = walking()  # joystick mode
    a.set_mode(Mode.JOYSTICK)
    assert a.target.policy == STAND and a.switch_command_seq[STAND] == 0
    # stand asked for by a command, values expire: the policy was still requested by that command
    a = walking()
    assert a.on_command(0.5, cmd(4, request=STAND, dz=-0.02, valid_for=0.2))
    assert a.tick(0.8) == Target(STAND) and a.switch_command_seq[STAND] == 4


def test_stop_or_joystick_takes_over_a_stand_already_asked_for():
    # walk -> stand asked for by command 2 and still running in the backend: the target is stand already, and the
    # stop (joystick mode) must still leave stand with no command behind it, also when it is over before the next tick
    def stand_asked():
        a = Arbiter()
        assert a.on_command(0.0, cmd(1, valid_for=60.0))
        assert a.on_command(0.1, cmd(2, request=STAND, dz=-0.02, valid_for=60.0))
        a.switching_to = STAND  # set by the server while the backend switches
        assert a.target.policy == STAND and a.switch_command_seq == {WALK: 1, STAND: 2}
        return a

    a = stand_asked()
    a.set_stop(StopLevel.EMERGENCY)
    a.set_stop(StopLevel.NONE)
    assert a.switch_command_seq[STAND] == 0 and a.switching_to is None
    assert a.tick(0.2) == Target(STAND)  # the pose of command 2 does not come back
    a = stand_asked()
    a.set_mode(Mode.JOYSTICK)
    a.set_mode(Mode.AUTONOMOUS)
    assert a.switch_command_seq[STAND] == 0 and a.switching_to is None
    assert a.tick(0.2) == Target(STAND)
    # no stop and autonomous mode (the release itself) change nothing
    a = stand_asked()
    a.set_stop(StopLevel.NONE)
    a.set_mode(Mode.AUTONOMOUS)
    assert a.switch_command_seq[STAND] == 2 and a.switching_to == STAND
    assert a.tick(0.2).stand == (-0.02, 0.0, 0.0, 0.0)


def test_non_finite_values_refused():
    nan, inf = float("nan"), float("inf")
    bad = [
        dict(vx=nan), dict(vy=nan), dict(wz=nan), dict(vx=inf), dict(vy=-inf), dict(wz=inf),
        dict(request=STAND, dz=nan), dict(request=STAND, roll=nan), dict(request=STAND, pitch=nan),
        dict(request=STAND, yaw=nan), dict(request=STAND, dz=inf), dict(request=STAND, yaw=-inf),
        dict(request=WALK, dz=nan), dict(request=STAND, vx=inf),  # a value of the other policy
        dict(request=ros2.REQUEST_NONE, pitch=nan),
    ]
    a = Arbiter()
    for seq, kw in enumerate(bad, start=1):
        assert not a.on_command(0.0, cmd(seq, **kw)), kw
    assert a.ignored == len(bad) and a.last_command_seq == 0
    assert a.switch_command_seq == {WALK: 0, STAND: 0} and a.tick(0.1) == Target(STAND)

    # refused while walking: the accepted command stays as it is, with its own valid_for
    assert a.on_command(0.2, cmd(50, vx=0.1, valid_for=1.0))
    assert not a.on_command(0.3, cmd(51, vx=nan, valid_for=60.0))
    assert not a.on_command(0.3, cmd(52, request=STAND, dz=nan, valid_for=60.0))
    assert a.tick(0.4) == Target(WALK, (0.1, 0.0, 0.0)) and a.last_command_seq == 50
    assert a.switch_command_seq == {WALK: 50, STAND: 0}
    assert a.tick(1.21) == Target(STAND)


def test_kinematic_backend_interrupted_switch_starts_again():
    walk = Target(WALK, (0.1, 0.0, 0.0))

    def steps_to_walk(b):
        for n in range(1, 200):
            if b.step(walk, 0.02, frozen=False).policy == WALK:
                return n
        raise AssertionError("no switch to walk")

    def half_switched():
        b = KinematicBackend(switch_time=0.2)
        for _ in range(5):
            s = b.step(walk, 0.02, frozen=False)
            assert s.policy == STAND and s.switching
        return b

    full = steps_to_walk(KinematicBackend(switch_time=0.2))
    assert full >= 10  # switch_time / dt
    assert steps_to_walk(half_switched()) == full - 5  # not interrupted: the switch goes on

    b = half_switched()  # stop and release between two steps: no frozen step
    b.abort_switch()
    assert b.s.policy == STAND and not b.s.switching
    assert steps_to_walk(b) == full

    b = half_switched()  # a frozen step
    s = b.step(walk, 0.02, frozen=True)
    assert s.policy == STAND and not s.switching
    assert steps_to_walk(b) == full
