# Copyright (c) 2022-2026, The Isaac Lab Project Developers (https://github.com/isaac-sim/IsaacLab/blob/main/CONTRIBUTORS.md).
# All rights reserved.
#
# SPDX-License-Identifier: BSD-3-Clause

"""
Train ARTI-H1 with skrl through Isaac Lab's unified training backend.

Accepts the same arguments as ``isaaclab train --rl_library skrl`` and trains the same way; it registers the ARTI-H1
tasks itself, for example::

    python scripts/skrl/train.py --task ARTI-H1-Walk-v0 physics=isaacsim_physx --num_envs 4096
    python scripts/skrl/train.py --task ARTI-H1-Walk-v0 physics=newton_mjwarp --viz newton_gl

Runs are written under logs/skrl/<agent.experiment.directory>/, as by ``isaaclab train``.
"""

import sys

import warp as wp

wp.config.enable_backward = False

from isaaclab_rl.entrypoints.backends import train_skrl  # noqa: E402

import arti.tasks  # noqa: F401, E402


def main(argv: list[str] | None = None) -> None:
    train_skrl.run(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    main()
