#!/usr/bin/env python
"""Package converted openpi pi0.5 weights as a normal lerobot checkpoint that lerobot-rollout can load.

Input: the PyTorch weights from openpi's convert_jax_model_to_pytorch.py, the run's norm_stats.json and a local
PaliGemma tokenizer. Output: config.json, model.safetensors and the pre/post-processors with the training statistics.

No robot and no camera. Needs plugins/lerobot_policy_openpi_resize installed. Run with the XLeRobot Python:
    ~/determ/XLeRobot/.venv/bin/python scripts/build_vla_checkpoint.py --chunk-size 50
"""

import argparse
import json
from pathlib import Path

import torch
from lerobot_policy_openpi_resize import OpenpiImageResizeStep
from lerobot.configs.types import FeatureType, PolicyFeature
from lerobot.policies.pi05.configuration_pi05 import PI05Config
from lerobot.policies.pi05.modeling_pi05 import PI05Policy
from lerobot.policies.pi05.processor_pi05 import make_pi05_pre_post_processors

MODELS = Path(__file__).resolve().parents[1] / "models"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weights", type=Path, default=MODELS / "coffee_run_29999_pytorch")
    parser.add_argument(
        "--norm-stats", type=Path, default=MODELS / "coffee_run_29999/29999/assets/so101_follower/norm_stats.json"
    )
    parser.add_argument("--tokenizer", type=Path, default=MODELS / "paligemma_tokenizer")
    parser.add_argument("--output", type=Path, default=MODELS / "coffee_run_29999_lerobot")
    parser.add_argument(
        "--chunk-size", type=int, required=True, help="action horizon used in training; the weights do not record it"
    )
    args = parser.parse_args()

    norm = json.loads(args.norm_stats.read_text())["norm_stats"]
    stats = {
        key: {k: torch.tensor(norm[source][k], dtype=torch.float32) for k in ("mean", "std", "q01", "q99")}
        for key, source in (("observation.state", "state"), ("action", "actions"))
    }
    image = PolicyFeature(type=FeatureType.VISUAL, shape=(3, 224, 224))
    config = PI05Config(
        # openpi's camera names and order. The right wrist slot becomes one empty (masked) camera.
        input_features={
            "observation.images.base_0_rgb": image,
            "observation.images.left_wrist_0_rgb": image,
            "observation.state": PolicyFeature(type=FeatureType.STATE, shape=(6,)),
        },
        output_features={"action": PolicyFeature(type=FeatureType.ACTION, shape=(6,))},
        empty_cameras=1,
        chunk_size=args.chunk_size,
        n_action_steps=args.chunk_size,
        dtype=torch.bfloat16,
        text_tokenizer_name=str(args.tokenizer.resolve()),
        device="cuda",
        push_to_hub=False,
    )
    policy = PI05Policy.from_pretrained(str(args.weights), config=config, strict=True)
    preprocessor, postprocessor = make_pi05_pre_post_processors(config, dataset_stats=stats)
    # Shrink images as openpi does in training, before anything else sees them (the model then leaves them alone).
    preprocessor.steps = [OpenpiImageResizeStep(), *preprocessor.steps]
    policy.save_pretrained(args.output)
    preprocessor.save_pretrained(args.output)
    postprocessor.save_pretrained(args.output)
    print(f"saved {args.output}")


if __name__ == "__main__":
    main()
