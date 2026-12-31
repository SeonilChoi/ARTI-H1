"""Command line: which backend is asked for, before the full parse."""

from arti_link.main import backend_of


def test_backend_of_reads_both_forms():
    assert backend_of([]) == "kinematic"
    assert backend_of(["--backend", "isaac", "--device", "cpu"]) == "isaac"
    assert backend_of(["--device", "cpu", "--backend=isaac"]) == "isaac"
    assert backend_of(["--backend", "kinematic", "--listen", "tcp/127.0.0.1:7447"]) == "kinematic"


def test_backend_of_ignores_isaac_in_other_arguments():
    assert backend_of(["--backend", "kinematic", "--robot_config", "isaac"]) == "kinematic"
    assert backend_of(["--walk_onnx", "isaac", "--listen=isaac"]) == "kinematic"
