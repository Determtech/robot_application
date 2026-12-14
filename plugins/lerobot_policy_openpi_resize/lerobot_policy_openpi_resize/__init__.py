"""Shrink camera images the way openpi does in training (PIL bilinear, antialiased, padded to a square).

lerobot's pi05 shrinks with torch bilinear without antialiasing. On a 1280x720 image that changes the policy's
commands: up to 17 degrees at the wrist for coffee_run_29999, against about 1 degree with this step. lerobot finds
this package by its name prefix and the checkpoint's policy_preprocessor.json names the step, so a checkpoint built
with it does not load where the package is missing.
"""

from dataclasses import dataclass
from typing import Any

import numpy as np
import torch
from lerobot.processor import ObservationProcessorStep, ProcessorStepRegistry
from PIL import Image


def resize_with_pad(image: np.ndarray, height: int, width: int) -> np.ndarray:
    """HWC uint8 in and out. Same arithmetic as openpi_client.image_tools.resize_with_pad."""
    if image.shape[:2] == (height, width):
        return image
    ratio = max(image.shape[1] / width, image.shape[0] / height)
    new_height, new_width = int(image.shape[0] / ratio), int(image.shape[1] / ratio)
    small = np.asarray(Image.fromarray(image).resize((new_width, new_height), resample=Image.Resampling.BILINEAR))
    out = np.zeros((height, width, 3), dtype=np.uint8)
    top, left = int((height - new_height) / 2), int((width - new_width) / 2)
    out[top : top + new_height, left : left + new_width] = small
    return out


@ProcessorStepRegistry.register(name="openpi_image_resize")
@dataclass
class OpenpiImageResizeStep(ObservationProcessorStep):
    """Resizes every ``observation.images.*`` tensor, [..., 3, H, W] float in [0, 1]."""

    height: int = 224
    width: int = 224

    def observation(self, observation: dict[str, Any]) -> dict[str, Any]:
        return {
            key: self._resize(value) if key.startswith("observation.images.") and torch.is_tensor(value) else value
            for key, value in observation.items()
        }

    def _resize(self, images: torch.Tensor) -> torch.Tensor:
        if not images.is_floating_point() or images.ndim < 3 or images.shape[-3] != 3:
            raise ValueError(f"expected float [..., 3, H, W] images, got {images.dtype} {tuple(images.shape)}")
        flat = (images.detach().reshape(-1, *images.shape[-3:]) * 255).round().clamp(0, 255)
        arrays = flat.to(torch.uint8).permute(0, 2, 3, 1).cpu().numpy()
        small = np.stack([resize_with_pad(np.ascontiguousarray(a), self.height, self.width) for a in arrays])
        out = torch.from_numpy(small).permute(0, 3, 1, 2).to(images.device, images.dtype) / 255
        return out.reshape(*images.shape[:-2], self.height, self.width)

    def get_config(self) -> dict[str, Any]:
        return {"height": self.height, "width": self.width}

    def transform_features(self, features):
        return features  # the checkpoint already declares its images at the resized size
