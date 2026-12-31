"""PolicySwitched.command_seq of the server tick (no network: the server is not started)."""

import math
from types import SimpleNamespace

from interfaces import Mode, StopLevel
from interfaces import ros2
from arti_link.arbiter import STAND, WALK
from arti_link.backend import BackendState, KinematicBackend
from arti_link.server import RobotLinkServer

from test_arbiter import cmd, hb

DT = 0.02


def run(server, t, ticks):
    """Step the server; returns the time, the last status and the policy switches."""
    switches, status = [], None
    for _ in range(ticks):
        t += DT
        status, switched = server.step(t)
        if switched is not None:
            switches.append(switched)
    return t, status, switches


def test_switch_reports_the_requesting_command_not_the_latest():
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(5, request=WALK, valid_for=5.0))
    t, _, switches = run(s, 0.0, 3)
    assert switches == []  # still switching
    assert s.arbiter.on_command(t, cmd(6, request=0, valid_for=5.0))
    assert s.arbiter.on_command(t, cmd(7, request=WALK, valid_for=5.0))
    t, status, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 5)]
    assert status.policy == WALK and status.last_command_seq == 7

    assert s.arbiter.on_command(t, cmd(8, request=STAND, valid_for=5.0))
    t, _, _ = run(s, t, 3)
    assert s.arbiter.on_command(t, cmd(9, request=0, dz=-0.02, valid_for=5.0))
    t, status, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 8)]
    assert status.policy == STAND and status.last_command_seq == 9


def test_switch_without_a_command_reports_zero():
    # walk expires: stand again with no command behind the switch
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(5, valid_for=1.0))
    t, status, switches = run(s, 0.0, 100)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 5), (STAND, 0)]
    assert status.last_command_seq == 5

    # commander heartbeat lost
    s = RobotLinkServer(KinematicBackend(switch_time=0.2), watchdog_timeout=0.3)
    s.arbiter.on_heartbeat(0.0, hb())
    assert s.arbiter.on_command(0.0, cmd(6, valid_for=60.0))
    _, status, switches = run(s, 0.0, 100)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 6), (STAND, 0)]
    assert status.watchdog_tripped


def test_stop_and_release_reports_zero_and_does_not_walk_again():
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(5, valid_for=60.0))
    t, _, switches = run(s, 0.0, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 5)]
    s.set_stop(StopLevel.EMERGENCY)
    t, _, _ = run(s, t, 5)
    s.set_stop(StopLevel.NONE)
    _, status, switches = run(s, t, 50)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 0)]
    assert status.policy == STAND and (status.cmd_vx, status.cmd_vy, status.cmd_wz) == (0.0, 0.0, 0.0)


class Scripted:
    """Backend that returns the given states, like IsaacBackend around a fall (a fresh state on the respawn)."""

    def __init__(self, states):
        self.states = list(states)

    def step(self, target, dt, frozen):
        return self.states.pop(0)


def test_respawn_after_a_fall_reports_zero():
    s = RobotLinkServer(Scripted([
        BackendState(policy=WALK),
        BackendState(policy=WALK, fallen=True),
        BackendState(policy=STAND),  # respawn standing, the walk command is still valid
        BackendState(policy=WALK),
    ]))
    assert s.arbiter.on_command(0.0, cmd(1, request=WALK, valid_for=60.0))
    assert s.arbiter.on_command(0.0, cmd(2, request=STAND, valid_for=60.0))
    assert s.arbiter.on_command(0.0, cmd(3, request=WALK, valid_for=60.0))
    _, _, switches = run(s, 0.0, 4)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 3), (STAND, 0), (WALK, 3)]


def test_cancelled_switch_reports_the_command_that_asked_again():
    # KinematicBackend drops a switch when its request is withdrawn; the next request starts a new one
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(5, request=WALK, valid_for=60.0))
    t, status, switches = run(s, 0.0, 3)
    assert switches == [] and status.switching
    assert s.arbiter.on_command(t, cmd(6, request=STAND, valid_for=60.0))
    t, status, switches = run(s, t, 3)
    assert switches == [] and status.policy == STAND and not status.switching
    assert s.arbiter.on_command(t, cmd(7, request=WALK, valid_for=60.0))
    t, _, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 7)]

    assert s.arbiter.on_command(t, cmd(8, request=STAND, valid_for=60.0))
    t, _, _ = run(s, t, 3)
    assert s.arbiter.on_command(t, cmd(9, request=WALK, valid_for=60.0))
    t, status, switches = run(s, t, 3)
    assert switches == [] and status.policy == WALK and not status.switching
    assert s.arbiter.on_command(t, cmd(10, request=STAND, valid_for=60.0))
    _, _, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 10)]


def test_stop_during_a_switch_drops_its_command():
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(5, request=WALK, valid_for=60.0))
    t, status, _ = run(s, 0.0, 3)
    assert status.switching
    s.set_stop(StopLevel.EMERGENCY)
    t, _, switches = run(s, t, 5)
    assert switches == []
    s.set_stop(StopLevel.NONE)
    assert s.arbiter.on_command(t, cmd(6, request=WALK, valid_for=60.0))  # before the first tick after the release
    _, _, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 6)]


def test_stop_and_release_between_two_ticks_drops_the_switch_command():
    # no tick sees the stop: the switch of command 5 must still end with the stop, not be joined by command 6
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(5, request=WALK, valid_for=60.0))
    t, status, switches = run(s, 0.0, 3)
    assert switches == [] and status.switching and s.arbiter.switching_to == WALK
    s.set_stop(StopLevel.EMERGENCY)
    assert s.arbiter.switching_to is None and s.arbiter.target.policy == STAND
    s.set_stop(StopLevel.NONE)  # released before the next tick
    assert s.arbiter.on_command(t, cmd(6, request=WALK, valid_for=60.0))
    assert s.arbiter.switch_command_seq[WALK] == 6
    _, status, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 6)]
    assert status.policy == WALK and status.last_command_seq == 6


def test_joystick_mode_and_back_between_two_ticks_drops_the_switch_command():
    # no tick sees the joystick mode: the switch of command 5 must still end with it, not be joined by command 6
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(5, request=WALK, valid_for=60.0))
    t, status, switches = run(s, 0.0, 3)
    assert switches == [] and status.switching and s.arbiter.switching_to == WALK
    s.set_mode(Mode.JOYSTICK)
    assert s.arbiter.switching_to is None and s.arbiter.target.policy == STAND
    assert not s.arbiter.on_command(t, cmd(6, request=WALK, valid_for=60.0))  # ignored in joystick mode
    s.set_mode(Mode.AUTONOMOUS)  # back before the next tick
    assert s.arbiter.on_command(t, cmd(7, request=WALK, valid_for=60.0))
    assert s.arbiter.switch_command_seq[WALK] == 7
    _, status, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 7)]
    assert status.policy == WALK and status.last_command_seq == 7


class Touchdown:
    """Backend with the switch rule of IsaacBackend: stand -> walk at once; walk -> stand is requested and waits for
    the touchdown, and the request is kept when walk is asked for again before it."""

    def __init__(self):
        self.s = BackendState()
        self.touchdown = False  # set for one step

    def step(self, target, dt, frozen):
        s = self.s
        want = STAND if frozen else target.policy
        if s.policy == STAND and want == WALK:
            s.policy = WALK
        elif s.policy == WALK and want == STAND and not s.switching:
            s.switching = True
        elif s.policy == WALK and s.switching and self.touchdown:
            s.policy, s.switching = STAND, False
        self.touchdown = False
        return s


def kept_stand_switch(requests):
    """Commands seq 1.. with ticks in between, on a walking robot whose stand switch waits for the touchdown."""
    b = Touchdown()
    s = RobotLinkServer(b)
    t, seen = 0.0, []
    for seq, (request, valid_for) in enumerate(requests, start=1):
        assert s.arbiter.on_command(t, cmd(seq, request=request, valid_for=valid_for))
        t, status, switches = run(s, t, 10)
        seen += switches
    assert [(e.policy, e.command_seq) for e in seen] == [(WALK, 1)]
    assert status.policy == WALK and status.switching and status.last_command_seq == len(requests)
    return b, s, t


def test_kept_switch_reports_the_command_that_started_it():
    # the stand switch asked for by command 2 is kept while walk (3) and stand (4) are asked for: it is not 4's
    b, s, t = kept_stand_switch([(WALK, 60.0), (STAND, 60.0), (WALK, 60.0), (STAND, 60.0)])
    b.touchdown = True
    t, status, switches = run(s, t, 3)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 2)]
    assert status.policy == STAND and not status.switching and status.last_command_seq == 4

    # that switch is over: the next one belongs to its own command
    assert s.arbiter.on_command(t, cmd(5, request=WALK, valid_for=60.0))
    t, _, switches = run(s, t, 3)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 5)]
    assert s.arbiter.on_command(t, cmd(6, request=STAND, valid_for=60.0))
    t, _, _ = run(s, t, 3)
    b.touchdown = True
    _, _, switches = run(s, t, 3)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 6)]


def test_kept_switch_ends_while_walk_is_asked_for():
    b, s, t = kept_stand_switch([(WALK, 60.0), (STAND, 60.0), (WALK, 60.0)])
    b.touchdown = True
    _, status, switches = run(s, t, 3)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 2), (WALK, 3)]
    assert status.policy == WALK and not status.switching


def test_kept_switch_reports_zero_after_a_stand_without_a_command():
    # walk (3) expires while the stand switch of command 2 is kept: the robot now stands with no command behind it
    b, s, t = kept_stand_switch([(WALK, 60.0), (STAND, 60.0), (WALK, 0.1)])
    b.touchdown = True
    _, status, switches = run(s, t, 3)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 0)]
    assert status.policy == STAND and status.last_command_seq == 3


# --- stop / joystick mode between two ticks, values that are not finite ----------------------------------------


def stop_and_release(s):
    s.set_stop(StopLevel.EMERGENCY)
    s.set_stop(StopLevel.NONE)


def joystick_and_back(s):
    s.set_mode(Mode.JOYSTICK)
    s.set_mode(Mode.AUTONOMOUS)


def stand_switch_running():
    """A walking robot (command 1) in the walk -> stand switch asked for by command 2."""
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(1, request=WALK, valid_for=60.0))
    t, _, switches = run(s, 0.0, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 1)]
    assert s.arbiter.on_command(t, cmd(2, request=STAND, valid_for=60.0))
    t, status, switches = run(s, t, 3)
    assert switches == [] and status.policy == WALK and status.switching
    assert s.arbiter.switching_to == STAND and s.arbiter.switch_command_seq[STAND] == 2
    return s, t


def test_stand_switch_reports_its_command_when_nothing_interrupts_it():
    s, t = stand_switch_running()
    _, _, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 2)]


def test_stop_and_release_between_two_ticks_during_a_stand_switch_reports_zero():
    # the target is stand already when the stop comes: the stand is still the stop's, not command 2's
    s, t = stand_switch_running()
    stop_and_release(s)  # no tick sees the stop
    assert s.arbiter.switch_command_seq[STAND] == 0 and s.arbiter.switching_to is None
    _, status, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 0)]
    assert status.policy == STAND and status.last_command_seq == 2

    s, t = stand_switch_running()  # the same with ticks during the stop
    s.set_stop(StopLevel.PROTECTIVE)
    t, status, switches = run(s, t, 5)
    assert switches == [] and status.policy == WALK
    s.set_stop(StopLevel.NONE)
    _, status, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 0)]


def test_joystick_mode_and_back_between_two_ticks_during_a_stand_switch_reports_zero():
    s, t = stand_switch_running()
    joystick_and_back(s)  # no tick sees the joystick mode
    assert s.arbiter.switch_command_seq[STAND] == 0 and s.arbiter.switching_to is None
    _, status, switches = run(s, t, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 0)]
    assert status.policy == STAND and status.last_command_seq == 2


def test_stop_between_two_ticks_during_a_kept_stand_switch_reports_zero():
    # backend with the IsaacBackend rule and no abort_switch: the stand request is kept, its command is not
    for interrupt in (stop_and_release, joystick_and_back):
        b, s, t = kept_stand_switch([(WALK, 60.0), (STAND, 60.0)])
        interrupt(s)
        b.touchdown = True
        _, status, switches = run(s, t, 3)
        assert [(e.policy, e.command_seq) for e in switches] == [(STAND, 0)]
        assert status.policy == STAND and not status.switching


def ticks_to_switch(s, t, limit=200):
    """Step the server until the policy switches; returns the number of ticks and the switch."""
    for n in range(1, limit + 1):
        t += DT
        _, switched = s.step(t)
        if switched is not None:
            return n, switched
    raise AssertionError("no policy switch")


def walk_switch_ticks(interrupt, progress=5):
    """Ticks the walk switch of command 6 takes, asked for after `interrupt` in a half done stand -> walk switch."""
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(5, request=WALK, valid_for=60.0))
    t, status, switches = run(s, 0.0, progress)
    assert switches == [] and status.policy == STAND and status.switching
    t = interrupt(s, t) or t
    assert s.arbiter.on_command(t, cmd(6, request=WALK, valid_for=60.0))
    n, switched = ticks_to_switch(s, t)
    return n, (switched.policy, switched.command_seq)


def test_interrupted_switch_does_not_leave_its_time_to_the_next_one():
    s = RobotLinkServer(KinematicBackend(switch_time=0.2))
    assert s.arbiter.on_command(0.0, cmd(6, request=WALK, valid_for=60.0))
    full, _ = ticks_to_switch(s, 0.0)
    assert full >= 10  # switch_time / DT

    # not interrupted: command 6 joins the switch of command 5, which goes on
    assert walk_switch_ticks(lambda s, t: None) == (full - 5, (WALK, 5))
    # stop and release, joystick mode and back between two ticks (no frozen step): the full switch_time again
    assert walk_switch_ticks(lambda s, t: stop_and_release(s)) == (full, (WALK, 6))
    assert walk_switch_ticks(lambda s, t: joystick_and_back(s)) == (full, (WALK, 6))

    def stop_with_ticks(s, t):
        s.set_stop(StopLevel.EMERGENCY)
        t, status, switches = run(s, t, 5)
        assert switches == [] and status.policy == STAND and not status.switching
        s.set_stop(StopLevel.NONE)
        return t

    assert walk_switch_ticks(stop_with_ticks) == (full, (WALK, 6))


def walking(switch_time=0.2):
    s = RobotLinkServer(KinematicBackend(switch_time=switch_time))
    assert s.arbiter.on_command(0.0, cmd(1, request=WALK, valid_for=60.0))
    t, status, switches = run(s, 0.0, 20)
    assert [(e.policy, e.command_seq) for e in switches] == [(WALK, 1)]
    assert status.policy == WALK and not status.switching
    return s, t


def test_joystick_mode_set_again_every_tick_still_finishes_the_stand_switch():
    # the mode is set again before every tick (a joystick that keeps reporting it): only entering it aborts the
    # backend's switch, so the walk -> stand switch it started finishes within switch_time
    s, t = walking()
    seen, status = [], None
    for n in range(1, 12):  # switch_time / DT = 10 ticks, one more for the rounding
        s.set_mode(Mode.JOYSTICK)
        t, status, switches = run(s, t, 1)
        seen += [(n, e.policy, e.command_seq) for e in switches]
    assert [e[1:] for e in seen] == [(STAND, 0)] and seen[0][0] >= 10
    assert status.policy == STAND and not status.switching and status.switching is False
    assert s.state.switching is False and s.arbiter.mode == Mode.JOYSTICK

    # and it stays there, with the mode still set every tick
    for _ in range(20):
        s.set_mode(Mode.JOYSTICK)
        t, status, switches = run(s, t, 1)
        assert switches == [] and status.policy == STAND and not status.switching


def test_stop_set_again_between_two_ticks_aborts_the_switch_once():
    # only entering the stop aborts the backend's switch: a stop repeated or changed in level does not do it again
    b = KinematicBackend(switch_time=0.2)
    aborts, abort = [], b.abort_switch
    b.abort_switch = lambda: (aborts.append(1), abort())[1]
    s = RobotLinkServer(b)
    s.set_stop(StopLevel.PROTECTIVE)
    s.set_stop(StopLevel.PROTECTIVE)
    s.set_stop(StopLevel.EMERGENCY)
    assert len(aborts) == 1
    s.set_stop(StopLevel.NONE)
    assert len(aborts) == 1
    s.set_stop(StopLevel.EMERGENCY)
    assert len(aborts) == 2
    s.set_stop(StopLevel.NONE)

    s.set_mode(Mode.JOYSTICK)
    s.set_mode(Mode.JOYSTICK)
    assert len(aborts) == 3
    s.set_mode(Mode.AUTONOMOUS)
    s.set_mode(Mode.AUTONOMOUS)
    assert len(aborts) == 3
    s.set_mode(Mode.JOYSTICK)
    assert len(aborts) == 4


def test_non_finite_command_is_refused_and_does_not_reach_the_backend():
    nan, inf = float("nan"), float("inf")
    bad = [
        dict(vx=nan), dict(vy=inf), dict(wz=inf), dict(wz=-inf),
        dict(request=STAND, dz=nan), dict(request=STAND, roll=nan), dict(request=STAND, pitch=nan),
        dict(request=STAND, yaw=nan), dict(request=WALK, vx=nan, vy=nan, wz=nan, dz=nan, roll=nan, pitch=nan, yaw=nan),
    ]

    def values(status):
        return (status.cmd_vx, status.cmd_vy, status.cmd_wz, status.meas_vx, status.meas_vy, status.meas_wz)

    # standing: nothing switches, nothing moves
    b = KinematicBackend(switch_time=0.2)
    s = RobotLinkServer(b)
    for seq, kw in enumerate(bad, start=1):
        assert not s.arbiter.on_command(0.0, cmd(seq, valid_for=60.0, **kw)), kw
    t, status, switches = run(s, 0.0, 50)
    assert switches == [] and status.policy == STAND and not status.switching and status.pose_settled
    assert status.last_command_seq == 0 and s.arbiter.ignored == len(bad)
    assert values(status) == (0.0,) * 6 and b._pose == [0.0, 0.0, 0.0, 0.0]

    # walking: the robot keeps the accepted command
    assert s.arbiter.on_command(t, cmd(20, vx=0.1, valid_for=60.0))
    t, status, _ = run(s, t, 100)
    assert status.policy == WALK and abs(status.meas_vx - 0.1) < 1e-3
    for seq, kw in enumerate(bad, start=21):
        assert not s.arbiter.on_command(t, cmd(seq, valid_for=60.0, **kw)), kw
    # also as received from the link (NaN survives the serialization): the payload deserializes, and it is the
    # arbiter that refuses the decoded command, not a deserialize error that drops it
    payload = cmd(40, vx=nan, valid_for=60.0).serialize()
    decoded = ros2.JoyCommand.deserialize(payload)
    assert decoded.seq == 40 and math.isnan(decoded.vx) and decoded.valid_for == 60.0
    calls, on_command = [], s.arbiter.on_command

    def spy(now, c):
        calls.append((c, on_command(now, c)))
        return calls[-1][1]

    s.arbiter.on_command = spy
    try:
        s._on_command(SimpleNamespace(payload=SimpleNamespace(to_bytes=lambda: payload)))
    finally:
        del s.arbiter.on_command
    assert len(calls) == 1
    received, accepted = calls[0]
    assert isinstance(received, ros2.JoyCommand) and received.seq == 40 and math.isnan(received.vx)
    assert accepted is False
    assert s.arbiter.ignored == 2 * len(bad) + 1
    _, status, switches = run(s, t, 50)
    assert switches == [] and status.policy == WALK and status.last_command_seq == 20
    assert all(math.isfinite(v) for v in values(status))
    assert (status.cmd_vx, status.cmd_vy, status.cmd_wz) == (0.1, 0.0, 0.0) and abs(status.meas_vx - 0.1) < 1e-3
