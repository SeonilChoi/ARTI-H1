"""Policy switch of the isaac backend (IsaacBackend._decide, _switch, step) without Isaac Sim.

The real IsaacBackend runs on a stand-in for the live env (the parts of ArtiH1LocoEnv the backend touches, in the env's
order within a control step) and on a numpy stand-in for the few torch calls it makes. Needs numpy only (in the Isaac
Lab venv); skipped in the plain test venv.
"""

import contextlib
import sys
import types
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")

from arti_link.arbiter import STAND, WALK, Target  # noqa: E402
from arti_link.isaac_backend import IsaacBackend, RobotPolicyConfig  # noqa: E402

DT = 1.0 / 64.0  # exact in binary, as the timeout and the tolerances below: the tick counts are exact
TIMEOUT_TICKS = 16
RESPAWN_TICKS = 4
POSE = (-0.02, 0.0, 0.0, 0.0)  # dz = -0.02: 4 steps at the stand rate below
ZERO = (0.0, 0.0, 0.0, 0.0)
TASK_ID = "ARTI-H1-Live-v0"  # the live task the backend resolves and makes (arti.tasks.direct.arti_h1)


class Tensor(np.ndarray):
    """The torch.Tensor methods the backend calls that numpy does not have."""

    def clamp(self, lo, hi):
        return np.clip(self, lo, hi)

    def abs(self):
        return np.abs(self)

    def cpu(self):
        return self

    def numpy(self):
        return np.asarray(self)


def tensor(data, device=None, dtype=np.float32):
    return np.array(data, dtype=dtype).view(Tensor)


def zeros(*shape):
    return np.zeros(shape, dtype=np.float32).view(Tensor)


class FakeEnv:
    """ArtiH1LocoEnv with cfg.live as the backend sees it (arti_h1_loco_env.py)."""

    def __init__(self):
        self.unwrapped = self
        self.device = "cpu"
        self.step_dt = DT
        self.cfg = SimpleNamespace(seed=None, est_contact_tolerance=0.01, sim=SimpleNamespace(device="cpu"))
        self.walk = False
        self.g, self.g_target, self.commands = zeros(1, 4), zeros(1, 4), zeros(1, 3)
        self.stand_lo, self.stand_hi = tensor([-0.05, -0.3, -0.3, -0.3]), tensor([0.03, 0.3, 0.3, 0.3])
        self.walk_lo, self.walk_hi = tensor([-0.3, -0.2, -0.5]), tensor([0.5, 0.2, 0.5])
        self.walk_keys = zeros(1, 3)
        self.stand_rate = tensor(ZERO)  # the backend sets it from the robot config
        self.live_fallen = np.zeros(1, dtype=bool)
        self.live_hook = None
        self.est_feet = zeros(1, 2, 3)
        still = SimpleNamespace(torch=zeros(1, 3))
        self.robot = SimpleNamespace(data=SimpleNamespace(
            root_link_lin_vel_w=still, root_ang_vel_w=still, root_quat_w=SimpleNamespace(torch=zeros(1, 4))))
        self.modes = []  # live_set_mode calls

    def feet(self, both_down: bool) -> None:
        self.est_feet[0, :, 2] = (0.0, 0.0) if both_down else (0.0, 0.05)

    def _walk_blend(self, g):  # the projection onto the reference coverage: here the command itself
        self.walk_keys = g.copy()
        return np.zeros((1, 1), dtype=int), np.ones((1, 1), dtype=np.float32)

    def live_set_mode(self, walk: bool, lowpass_hz: float) -> None:
        self.modes.append((walk, lowpass_hz))
        self.walk = walk
        gdim = 3 if walk else 4
        self.g, self.g_target = zeros(1, gdim), zeros(1, gdim)
        self.commands[:] = 0.0

    def reset(self):
        self.g[:], self.g_target[:], self.commands[:] = 0.0, 0.0, 0.0  # _sample_commands (cfg.live)
        self.feet(True)
        return {"policy": zeros(1, 8)}, {}

    def step(self, actions):
        if not self.walk:  # _pre_physics_step: g follows g_target with a rate limit
            step = self.stand_rate * self.step_dt
            self.g += np.clip(self.g_target - self.g, -step, step)
        if self.live_hook is not None:  # _get_observations, after the estimate
            self.live_hook()
        return {"policy": zeros(1, 8)}, None, None, None, None


class FakeSession:
    def __init__(self, path):
        self.path = path

    def run(self, names, feeds):
        assert names == ["actions"] and feeds["obs"].dtype == np.float32
        return [np.zeros((1, 12), dtype=np.float32)]


@pytest.fixture
def backend(monkeypatch):
    """The real IsaacBackend (its own __init__) on the stand-ins; b.u is the FakeEnv."""
    env = FakeEnv()

    def module(name, **attrs):
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, m)

    def make(name, cfg):
        assert name == TASK_ID and cfg is env.cfg
        made.append(name)
        return env

    def resolve_task_config(name, agent, overrides):
        assert name == TASK_ID
        resolved.append(name)
        return env.cfg, None

    made, resolved = [], []
    module("torch", tensor=tensor, as_tensor=tensor, float32=np.float32, minimum=np.minimum, maximum=np.maximum,
           no_grad=contextlib.nullcontext)
    module("gymnasium", make=make)
    module("onnxruntime", InferenceSession=FakeSession)
    module("isaaclab_tasks")
    module("isaaclab_tasks.utils", resolve_task_config=resolve_task_config)
    for name in ("arti", "arti.tasks", "arti.tasks.direct", "arti.tasks.direct.arti_h1"):
        module(name)
    module("arti.tasks.direct.arti_h1.arti_h1_loco_env", _yaw_of=lambda quat: np.zeros(len(quat)))

    robot = RobotPolicyConfig(walk_onnx="walk.onnx", stand_onnx="stand.onnx", walk_lowpass_hz=37.5,
                              stand_lowpass_hz=10.0, stand_switch_timeout=TIMEOUT_TICKS * DT,
                              stand_command_rate=(0.32, 1.0, 1.0, 1.0))  # dz: 0.005 per step
    b = IsaacBackend(robot, respawn_s=RESPAWN_TICKS * DT)
    assert resolved == [TASK_ID] and made == [TASK_ID]  # the live task, resolved and made once
    return b


def tick(b, policy, stand=ZERO, walk=(0.2, 0.0, 0.0), frozen=False, both_down=False):
    """One control step with the estimator contact of this step."""
    b.u.feet(both_down)
    return b.step(Target(policy=policy, walk=walk, stand=stand), DT, frozen)


def walking(b, both_down=False):
    """Stand -> walk (at once), then one more walking step; the feet are left as given."""
    s = tick(b, WALK, both_down=both_down)
    assert s.policy == WALK and not s.switching and not s.pose_settled
    s = tick(b, WALK, both_down=both_down)
    assert s.policy == WALK and s.cmd == pytest.approx((0.2, 0.0, 0.0))
    return s


def g_error(b) -> float:
    return float(np.abs(b.u.g - b.u.g_target).max())


# --- pose_settled at the switch to stand ---------------------------------------------


def test_stand_switch_with_a_pose_is_settled_only_when_the_pose_is_reached(backend):
    b = backend
    walking(b)
    s = tick(b, STAND, stand=POSE)  # request, no touchdown
    assert s.policy == WALK and s.switching and not s.pose_settled
    s = tick(b, STAND, stand=POSE, both_down=True)  # touchdown: the switch
    assert s.policy == STAND and not s.switching
    assert b.u.g_target[0].tolist() == pytest.approx(POSE)  # the pose asked for, not live_set_mode's 0
    assert b.u.g[0].tolist() == [0.0, 0.0, 0.0, 0.0]
    assert s.pose_settled is False

    settled = []
    for _ in range(6):
        s = tick(b, STAND, stand=POSE, both_down=True)
        assert s.pose_settled is (g_error(b) < b.pose_tol)
        settled.append(s.pose_settled)
    assert settled == [False, False, False, True, True, True]  # 0.02 at 0.005 per step
    assert b.u.g[0].tolist() == pytest.approx(POSE)


def test_stand_switch_with_a_pose_in_the_request_step(backend):
    b = backend
    walking(b)
    s = tick(b, STAND, stand=POSE, both_down=True)  # request and touchdown in one step
    assert s.policy == STAND and not s.switching and s.pose_settled is False
    assert b.u.g_target[0].tolist() == pytest.approx(POSE)


def test_stand_switch_with_the_nominal_pose_is_settled_at_once(backend):
    b = backend
    walking(b)
    tick(b, STAND)
    s = tick(b, STAND, both_down=True)
    assert s.policy == STAND and not s.switching and s.pose_settled is True
    assert b.u.g_target[0].tolist() == [0.0, 0.0, 0.0, 0.0]


def test_switch_sets_the_stand_target_within_the_range(backend):
    b = backend
    b._switch(WALK)
    assert b.s.policy == WALK and b.u.g.shape == (1, 3)
    b._stand_request, b._want_stand = True, (-1.0, 0.1, 0.0, 1.0)
    b._switch(STAND)
    assert b.s.policy == STAND and b._stand_request is False
    assert b.u.modes[-1] == (False, 10.0)  # the stand low-pass
    assert b.u.g_target[0].tolist() == pytest.approx([-0.05, 0.1, 0.0, 0.3])  # stand_lo / stand_hi
    assert b.u.g[0].tolist() == [0.0, 0.0, 0.0, 0.0]


# --- stop (frozen) --------------------------------------------------------------------


def test_stop_while_walking_switches_to_stand_with_a_zero_target(backend):
    b = backend
    walking(b)
    s = tick(b, WALK, stand=POSE, frozen=True)  # stop: stand asked for, whatever the target says
    assert s.policy == WALK and s.switching
    s = tick(b, WALK, stand=POSE, frozen=True, both_down=True)
    assert s.policy == STAND and not s.switching
    assert b.u.g_target[0].tolist() == [0.0, 0.0, 0.0, 0.0]
    assert s.pose_settled is True
    for _ in range(3):  # still stopped: the target stays 0, nothing moves
        s = tick(b, WALK, stand=POSE, frozen=True, both_down=True)
        assert s.policy == STAND and s.pose_settled is True
        assert b.u.g_target[0].tolist() == [0.0, 0.0, 0.0, 0.0] and b.u.g[0].tolist() == [0.0, 0.0, 0.0, 0.0]
    s = tick(b, STAND, stand=POSE, both_down=True)  # released: the pose is taken up
    assert b.u.g_target[0].tolist() == pytest.approx(POSE) and s.pose_settled is False


def test_stop_at_the_touchdown_of_a_stand_request_with_a_pose_keeps_a_zero_target(backend):
    b = backend
    walking(b)
    s = tick(b, STAND, stand=POSE)  # request with a pose, not stopped yet
    assert s.policy == WALK and s.switching
    s = tick(b, STAND, stand=POSE, frozen=True, both_down=True)  # the stop arrives in the step of the switch
    assert s.policy == STAND and s.pose_settled is True
    assert b.u.g_target[0].tolist() == [0.0, 0.0, 0.0, 0.0]


# --- touchdown and timeout of the stand request -----------------------------------------


def test_touchdown_in_the_request_step_switches_at_once(backend):
    b = backend
    walking(b, both_down=False)
    assert b._both_prev is False
    s = tick(b, STAND, both_down=True)  # the request arrives in the step of the touchdown
    assert s.policy == STAND and not s.switching
    assert s.cmd == (0.0, 0.0, 0.0)


def test_decide_takes_the_request_and_the_touchdown_in_one_call(backend):
    b = backend
    b._switch(WALK)
    b._want, b._both_prev = STAND, False
    b.u.feet(True)
    b._decide()
    assert b.s.policy == STAND and b._stand_request is False and b._both_prev is True


def test_request_without_a_touchdown_waits_for_the_next_one(backend):
    b = backend
    walking(b, both_down=True)  # both soles down before the request: no touchdown in the request step
    s = tick(b, STAND, both_down=True)
    assert s.policy == WALK and s.switching
    assert s.cmd == pytest.approx((0.2, 0.0, 0.0))  # this step still ran the walk command
    for _ in range(3):  # swing: steps in place at zero velocity
        s = tick(b, STAND, both_down=False)
        assert s.policy == WALK and s.switching and s.cmd == pytest.approx((0.0, 0.0, 0.0))
    s = tick(b, STAND, both_down=True)  # touchdown, well before the timeout
    assert s.policy == STAND and not s.switching


def test_request_without_a_touchdown_switches_at_the_timeout(backend):
    b = backend
    walking(b, both_down=False)
    for i in range(1, TIMEOUT_TICKS):  # the request step counts, as in the controller (mode.cpp)
        s = tick(b, STAND, both_down=False)
        assert s.policy == WALK and s.switching, i
    s = tick(b, STAND, both_down=False)
    assert s.policy == STAND and not s.switching


def test_walk_request_while_standing_switches_at_once(backend):
    b = backend
    s = tick(b, STAND, both_down=True)
    assert s.policy == STAND and s.pose_settled is True
    s = tick(b, WALK, both_down=True)
    assert s.policy == WALK and not s.switching and s.pose_settled is False
    assert b.u.modes[-1] == (True, 37.5)


# --- fall and respawn -------------------------------------------------------------------


def fall(b, stand=ZERO, frozen=False):
    """Walk, fall with a stand request running, and stay down until the tick before the respawn."""
    walking(b)
    s = tick(b, STAND, stand=stand, frozen=frozen)
    assert s.switching
    b.u.live_fallen[0] = True
    s = tick(b, STAND, stand=stand, frozen=frozen, both_down=True)  # fallen: no switch, although the soles touch down
    assert s.fallen and s.policy == WALK and not s.switching and not s.pose_settled
    for _ in range(RESPAWN_TICKS - 1):
        s = tick(b, STAND, stand=stand, frozen=frozen)
        assert s.fallen and not s.pose_settled


def test_respawn_with_a_pose_is_settled_only_when_the_pose_is_reached(backend):
    b = backend
    fall(b, stand=POSE)
    s = tick(b, STAND, stand=POSE)  # respawn: standing at the nominal pose, the pose asked for is the target
    assert not s.fallen and s.policy == STAND and not s.switching
    assert b._stand_request is False and b.u.live_hook == b._decide and not b.u.live_fallen[0]
    assert b.u.g[0].tolist() == [0.0, 0.0, 0.0, 0.0]
    assert b.u.g_target[0].tolist() == pytest.approx(POSE)
    assert s.pose_settled is False  # never True before the pose is reached

    settled = []
    for _ in range(6):
        s = tick(b, STAND, stand=POSE, both_down=True)
        assert s.policy == STAND and s.pose_settled is (g_error(b) < b.pose_tol)
        settled.append(s.pose_settled)
    assert settled == [False, False, False, True, True, True]  # 0.02 at 0.005 per step
    assert b.u.g[0].tolist() == pytest.approx(POSE)


def test_respawn_with_the_nominal_pose_is_settled_at_once(backend):
    b = backend
    fall(b)
    s = tick(b, STAND)  # respawn
    assert not s.fallen and s.policy == STAND and not s.switching and s.pose_settled is True
    assert b.u.g_target[0].tolist() == [0.0, 0.0, 0.0, 0.0]


def test_respawn_while_stopped_keeps_a_zero_target(backend):
    b = backend
    fall(b, stand=POSE, frozen=True)
    s = tick(b, STAND, stand=POSE, frozen=True)  # respawn under a stop: the pose is not taken up
    assert not s.fallen and s.policy == STAND and s.pose_settled is True
    assert b.u.g_target[0].tolist() == [0.0, 0.0, 0.0, 0.0]
    s = tick(b, STAND, stand=POSE, both_down=True)  # released: the pose is taken up
    assert b.u.g_target[0].tolist() == pytest.approx(POSE) and s.pose_settled is False
