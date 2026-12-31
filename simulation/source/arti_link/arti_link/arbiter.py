"""Command rules the controller applies to commands from the gateway / behavior manager (I3).

- Continuous values expire after `valid_for`; walking then switches to stand (walk at speed 0 is not a stop).
- Commander heartbeat lost for `watchdog_timeout`: zero command and switch to stand.
- Emergency / protective stop: no command moves the robot; the target drops to stand and stays there after the release.
- Joystick mode: commands from the gateway are ignored (the real joystick wins).
- Unknown or reserved requests and other message major versions are ignored; stand is kept.
- A command with a value that is not finite (NaN, Inf: velocity, pose or `valid_for`) is ignored as a whole.
- `switch_command_seq[policy]` is the command that asked for the change to that policy (0: no command behind it), so
  a policy switch that finishes after later commands is still reported with the command that requested it. While
  the backend is switching to a policy (`switching_to`), a new request for that policy joins the running switch and
  does not replace the command that started it. A stop or joystick mode ends the running switch and leaves stand with
  no command behind it, also when stand was already asked for and when no tick sees the stop.

Intended differences to the controller (controller/ros2/i3_arbiter.hpp): commands are taken before the first commander
heartbeat has arrived (after the first one a lost heartbeat refuses them, as on the robot), and the message age
(send stamp) is not checked.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from interfaces import MAJOR, Mode, PolicyRequest, StopLevel
from interfaces import ros2

WALK = ros2.REQUEST[PolicyRequest.WALK]
STAND = ros2.REQUEST[PolicyRequest.STAND]


@dataclass
class Target:
    policy: int = STAND
    walk: tuple[float, float, float] = (0.0, 0.0, 0.0)
    stand: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)


@dataclass
class Arbiter:
    watchdog_timeout: float = 0.3
    mode: Mode = Mode.AUTONOMOUS
    stop_level: StopLevel = StopLevel.NONE
    target: Target = field(default_factory=Target)
    last_command_seq: int = 0
    watchdog_tripped: bool = False
    ignored: int = 0
    # per policy: seq of the command that asked for the change to it; 0 when it came without a command
    # (start, expiry, watchdog, stop, joystick mode)
    switch_command_seq: dict[int, int] = field(default_factory=lambda: {WALK: 0, STAND: 0})
    # policy the backend is switching to (None: no switch is running); the server sets it after each backend step
    switching_to: int | None = None
    _walk_until: float = 0.0
    _pose_until: float = 0.0
    _last_heartbeat: float | None = None

    def on_heartbeat(self, now: float, msg: ros2.Heartbeat) -> None:
        if msg.major != MAJOR:
            return
        self._last_heartbeat = now

    def on_command(self, now: float, c: ros2.JoyCommand) -> bool:
        """Returns True when the command was accepted."""
        if c.major != MAJOR or self.stop_level != StopLevel.NONE or self.mode == Mode.JOYSTICK:
            self.ignored += 1
            return False
        if self._heartbeat_lost(now):  # before the first heartbeat commands are taken (not so on the controller)
            self._trip_watchdog()
            self.ignored += 1
            return False
        if (c.request not in (ros2.REQUEST_NONE, WALK, STAND) or not math.isfinite(c.valid_for)
                or c.valid_for <= 0.0):
            self.ignored += 1
            return False
        # NaN / Inf must not reach the policy input: all continuous values, also those of the other policy
        if not all(math.isfinite(v) for v in (c.vx, c.vy, c.wz, c.dz, c.roll, c.pitch, c.yaw)):
            self.ignored += 1
            return False
        self.last_command_seq = c.seq
        self.watchdog_tripped = False
        policy = self.target.policy if c.request == ros2.REQUEST_NONE else c.request
        if policy != self.target.policy and policy != self.switching_to:  # not a repeat for the running switch
            self.switch_command_seq[policy] = c.seq
        if policy == WALK:
            self.target = Target(WALK, (c.vx, c.vy, c.wz), (0.0, 0.0, 0.0, 0.0))
            self._walk_until = now + c.valid_for
        else:
            self.target = Target(STAND, (0.0, 0.0, 0.0), (c.dz, c.roll, c.pitch, c.yaw))
            self._pose_until = now + c.valid_for
        return True

    def set_stop(self, level: StopLevel) -> None:
        self.stop_level = level
        if level != StopLevel.NONE:  # the earlier command must not come back when the stop is released
            self._interrupt()

    def set_mode(self, mode: Mode) -> None:
        self.mode = mode
        if mode == Mode.JOYSTICK:  # the earlier command must not come back in autonomous mode
            self._interrupt()

    def tick(self, now: float) -> Target:
        if self._heartbeat_lost(now):
            self._trip_watchdog()
        if self.target.policy == WALK and now >= self._walk_until:
            self._stand()
        if self.target.policy == STAND and self.target.stand != (0.0, 0.0, 0.0, 0.0) and now >= self._pose_until:
            self._stand()
        return self.target

    def _heartbeat_lost(self, now: float) -> bool:
        hb = self._last_heartbeat
        return hb is not None and now - hb > self.watchdog_timeout

    def _trip_watchdog(self) -> None:
        if not self.watchdog_tripped:
            self.watchdog_tripped = True
            self._stand()

    def _interrupt(self) -> None:
        """Stop or joystick mode: stand with no command behind it, and the running switch ends at once.

        Not at the next tick: after a stop and release (joystick mode and back) between two ticks, a new request is
        a new switch with its own command. The stand is the stop's also when a command had asked for stand before
        (walk -> stand still running in the backend): that switch then finishes with 0, not with the earlier command.
        """
        self.target = Target(STAND)
        self.switch_command_seq[STAND] = 0
        self.switching_to = None
        self._walk_until = 0.0
        self._pose_until = 0.0

    def _stand(self) -> None:
        """Zero command and stand, with no command behind it (a stand a command asked for keeps its command)."""
        if self.target.policy != STAND:
            self.switch_command_seq[STAND] = 0
        self.target = Target(STAND)
