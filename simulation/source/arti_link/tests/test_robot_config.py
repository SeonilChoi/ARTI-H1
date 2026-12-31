"""Policy paths of the isaac backend: from the robot yaml, or as given on the command line.

Needs numpy and pyyaml (in the Isaac Lab venv); skipped in the plain test venv.
"""

import os

import pytest

pytest.importorskip("numpy")
pytest.importorskip("yaml")

from arti_link.isaac_backend import RobotPolicyConfig  # noqa: E402

ROBOT_YAML = """\
model_file: ../config/arti_h1/agent_walk.onnx
arti_h1:
  stand_model_file: ../config/arti_h1/agent_stand.onnx
  stand_command_rate: [0.1, 0.2, 0.3, 0.4]
"""


@pytest.fixture
def robot_yaml(tmp_path):
    path = tmp_path / "config" / "robot.yaml"
    path.parent.mkdir()
    path.write_text(ROBOT_YAML, encoding="utf-8")
    return str(path)


def test_yaml_paths_are_looked_up_next_to_the_yaml(robot_yaml):
    c = RobotPolicyConfig.from_robot_yaml(robot_yaml)
    here = os.path.dirname(os.path.abspath(robot_yaml))
    assert c.walk_onnx == os.path.join(here, "agent_walk.onnx")
    assert c.stand_onnx == os.path.join(here, "agent_stand.onnx")
    assert c.stand_command_rate == (0.1, 0.2, 0.3, 0.4)


def test_command_line_paths_keep_their_directory(robot_yaml, tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    absolute = os.path.abspath(os.path.join(str(tmp_path), "elsewhere", "stand_new.onnx"))  # need not exist
    c = RobotPolicyConfig.from_robot_yaml(robot_yaml, walk_onnx=os.path.join("models", "walk_new.onnx"),
                                          stand_onnx=absolute)
    assert c.walk_onnx == os.path.join(os.getcwd(), "models", "walk_new.onnx")  # relative: to the current directory
    assert c.stand_onnx == absolute


def test_one_command_line_path_leaves_the_other_to_the_yaml(robot_yaml):
    c = RobotPolicyConfig.from_robot_yaml(robot_yaml, walk_onnx=os.path.join("models", "walk_new.onnx"))
    assert c.walk_onnx == os.path.abspath(os.path.join("models", "walk_new.onnx"))
    assert c.stand_onnx == os.path.join(os.path.dirname(os.path.abspath(robot_yaml)), "agent_stand.onnx")
