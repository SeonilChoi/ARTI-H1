"""I3 over Zenoh: receive commands and heartbeats, run the arbiter and backend, publish status."""

from __future__ import annotations

import json
import threading
import time
from typing import Optional

import zenoh

from interfaces import MAJOR, MINOR, Mode, StopLevel
from interfaces import ros2

from .arbiter import Arbiter
from .backend import Backend, BackendState


def zenoh_config(listen: Optional[str] = None, connect: Optional[str] = None) -> zenoh.Config:
    """Peer mode on explicit endpoints only: no multicast scouting onto the LAN."""
    cfg = {"mode": "peer", "scouting": {"multicast": {"enabled": False}}}
    if listen:
        cfg["listen"] = {"endpoints": [listen]}
    if connect:
        cfg["connect"] = {"endpoints": [connect]}
    return zenoh.Config.from_json5(json.dumps(cfg))


class RobotLinkServer:
    def __init__(self, backend: Backend, listen: str = "tcp/127.0.0.1:7447", rate: float = 50.0,
                 watchdog_timeout: float = 0.3, battery_soc: float = 0.8):
        self.backend = backend
        self.arbiter = Arbiter(watchdog_timeout=watchdog_timeout)
        self.dt = 1.0 / rate
        self.battery_soc = battery_soc
        self.listen = listen
        self.state = BackendState()
        self.switch_log: list[tuple[float, int]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._seq = 0
        self._hb = 0
        self.late_ticks = 0  # control ticks that ended after their deadline

    # --- lifecycle ---------------------------------------------------------

    def start(self, thread: bool = True) -> "RobotLinkServer":
        """Open the link. thread=False: the caller runs the loop with serve() (Isaac Sim steps on the main thread)."""
        self.session = zenoh.open(zenoh_config(listen=self.listen))
        self._subs = [
            self.session.declare_subscriber(ros2.KEY_JOY_COMMAND, self._on_command),
            self.session.declare_subscriber(ros2.KEY_GATEWAY_HEARTBEAT, self._on_heartbeat),
        ]
        self._pub_status = self.session.declare_publisher(ros2.KEY_ROBOT_STATUS)
        self._pub_switched = self.session.declare_publisher(ros2.KEY_POLICY_SWITCHED)
        self._pub_hb = self.session.declare_publisher(ros2.KEY_ROBOT_HEARTBEAT)
        if thread:
            self._thread = threading.Thread(target=self.serve, name="robot_link", daemon=True)
            self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(2.0)
        self.session.close()

    # --- fault injection (what the controller / safety layer would do) ------

    def set_stop(self, level: StopLevel) -> None:
        with self._lock:
            entering = self.arbiter.stop_level == StopLevel.NONE and level != StopLevel.NONE
            self.arbiter.set_stop(level)
            if entering:
                self._abort_switch()

    def set_mode(self, mode: Mode) -> None:
        with self._lock:
            entering = self.arbiter.mode != Mode.JOYSTICK and mode == Mode.JOYSTICK
            self.arbiter.set_mode(mode)
            if entering:
                self._abort_switch()

    def _abort_switch(self) -> None:
        """The stop or joystick mode ends the backend's running switch as it ends the arbiter's (lock held).

        Without it a stop and release between two ticks (no frozen step) would let the next request go on with the
        time left of the interrupted switch. Backends without `abort_switch` keep their own rule (see Backend).

        Only on entering the stop or joystick mode: a stop or mode that is set again every tick must not abort the
        walk -> stand switch it started itself, which would then never finish.
        """
        abort = getattr(self.backend, "abort_switch", None)
        if abort is not None:
            abort()

    # --- callbacks ----------------------------------------------------------

    def _on_command(self, sample: zenoh.Sample) -> None:
        try:
            c = ros2.JoyCommand.deserialize(sample.payload.to_bytes())
        except Exception:
            self.arbiter.ignored += 1
            return
        with self._lock:
            self.arbiter.on_command(time.monotonic(), c)

    def _on_heartbeat(self, sample: zenoh.Sample) -> None:
        try:
            hb = ros2.Heartbeat.deserialize(sample.payload.to_bytes())
        except Exception:
            return
        with self._lock:
            self.arbiter.on_heartbeat(time.monotonic(), hb)

    # --- loop -----------------------------------------------------------------

    def serve(self) -> None:
        next_t = time.monotonic()
        while not self._stop.is_set():
            status, switched = self.step(time.monotonic())
            if switched is not None:
                self._pub_switched.put(switched.serialize())
            self._pub_status.put(status.serialize())
            if self._seq % 5 == 0:
                self._hb += 1
                self._pub_hb.put(ros2.heartbeat("sim_robot", self._hb).serialize())
            next_t += self.dt
            late = time.monotonic() - next_t
            if late > 0.0:
                self.late_ticks += 1
                if late > 5 * self.dt:  # the backend runs slower than real time: do not burst to catch up
                    next_t = time.monotonic()
            time.sleep(max(0.0, next_t - time.monotonic()))

    def step(self, now: float) -> tuple[ros2.RobotStatus, Optional[ros2.PolicySwitched]]:
        """One control tick without I/O: the status, and the policy switch if the policy changed in this tick.

        The switch carries the command that asked for the change to the new policy, not the latest command: a
        walk -> stand switch can finish many commands after its request, and a request repeated while the backend
        keeps that switch running (IsaacBackend: until the touchdown, also when walk was asked for in between) does
        not replace it. It is 0 when no command asked for it (expiry, watchdog, stop, joystick mode, the respawn
        after a fall).
        """
        with self._lock:
            target = self.arbiter.tick(now)
            frozen = self.arbiter.stop_level != StopLevel.NONE
            before, respawn = self.state.policy, self.state.fallen  # the backend may update its state in place
            self.state = self.backend.step(target, self.dt, frozen)
            status = self._status()
            policy = self.state.policy
            command_seq = 0 if respawn else self.arbiter.switch_command_seq.get(policy, 0)
            # tell the arbiter which switch the backend is running, so that a repeated request does not take it over
            stale = frozen and target.policy == policy  # a stopped backend can still show the switch it froze in
            if policy != before or not self.state.switching or stale:
                self.arbiter.switching_to = None
            elif self.arbiter.switching_to is None and target.policy != policy:
                self.arbiter.switching_to = target.policy
        if policy == before:
            return status, None
        self.switch_log.append((now, policy))
        return status, ros2.PolicySwitched(major=MAJOR, minor=MINOR, stamp=time.time(), policy=policy,
                                           command_seq=command_seq)

    def _status(self) -> ros2.RobotStatus:
        self._seq += 1
        a, s = self.arbiter, self.state
        return ros2.RobotStatus(
            major=MAJOR, minor=MINOR, stamp=time.time(), seq=self._seq,
            mode=ros2.MODE[a.mode], policy=s.policy, stop_level=ros2.STOP[a.stop_level],
            switching=s.switching, fallen=s.fallen, pose_settled=s.pose_settled,
            watchdog_tripped=a.watchdog_tripped, last_command_seq=a.last_command_seq,
            cmd_vx=s.cmd[0], cmd_vy=s.cmd[1], cmd_wz=s.cmd[2],
            meas_vx=s.meas[0], meas_vy=s.meas[1], meas_wz=s.meas[2], battery_soc=self.battery_soc,
        )
