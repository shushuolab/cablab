"""Correlated binary sampling with unchanged long-run proportions."""

import random

Variant = tuple[str, bool]


def pick_binary(ratio: float, previous: bool, *, rng: random.Random | None = None) -> bool:
    """Preserve the stationary ratio while minimizing consecutive equal outcomes.

    For ratio <= 1/2 a true outcome always switches to false, while false
    switches to true with probability ratio/(1-ratio). The stationary true mass
    remains ratio. The symmetric construction applies above 1/2. At exactly
    1/2 outcomes alternate; at 0 or 1 repetition is unavoidable.
    """
    source = rng if rng is not None else random
    if ratio <= 0:
        return False
    if ratio >= 1:
        return True
    if ratio <= 0.5:
        chance = 0.0 if previous else ratio / (1 - ratio)
    else:
        chance = (2 * ratio - 1) / ratio if previous else 1.0
    return source.random() < chance
