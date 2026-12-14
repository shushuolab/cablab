"""图解清单的私有资源映射与内容版本。"""

import hashlib
import json


def visual_assets(manifest: dict) -> dict[str, str]:
    keys = set()
    for scene in manifest.get("scenes", []):
        keys.add(scene["image_key"])
        keys.update(part["mask_key"] for part in scene.get("parts", []))
        keys.update(part["image_key"] for part in scene.get("parts", []) if part.get("image_key"))
    return {hashlib.sha256(key.encode()).hexdigest()[:24]: key for key in keys}


def visual_revision(manifest: dict | None) -> str | None:
    if not manifest:
        return None
    return hashlib.sha256(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:24]
