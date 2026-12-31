"""arXiv 2512.16705-style walking and standing policies for the ARTI-H1 knee-bent robot."""

import gymnasium as gym

from . import agents

_KW = {"default_agent": "skrl", "skrl_cfg_entry_point": f"{agents.__name__}:skrl_arti_h1_ppo_cfg.yaml"}

for _name, _cfg in (
    ("ARTI-H1-Walk-v0", "ArtiH1WalkEnvCfg"),
    ("ARTI-H1-Walk-Play-v0", "ArtiH1WalkEnvCfg_PLAY"),
    ("ARTI-H1-Stand-v0", "ArtiH1StandEnvCfg"),
    ("ARTI-H1-Stand-Play-v0", "ArtiH1StandEnvCfg_PLAY"),
    ("ARTI-H1-Live-v0", "ArtiH1LiveEnvCfg"),
):
    gym.register(
        id=_name,
        entry_point=f"{__name__}.arti_h1_loco_env:ArtiH1LocoEnv",
        disable_env_checker=True,
        kwargs={**_KW, "env_cfg_entry_point": f"{__name__}.arti_h1_loco_env_cfg:{_cfg}"},
    )
