"""Check stationary proportions and the unavoidable repeat rate with seeded sampling."""

import random
from collections import Counter

import pytest
from app.services.question_variants import pick_binary


@pytest.mark.parametrize("ratio", [0.0, 0.1, 0.3, 0.5, 0.7, 0.9, 1.0])
def test_sampler_keeps_ratio_and_minimum_repeat_rate(ratio):
    rng = random.Random(20261026)
    previous = rng.random() < ratio
    successes = repeats = 0
    total = 100_000
    for _ in range(total):
        current = pick_binary(ratio, previous, rng=rng)
        successes += current
        repeats += current == previous
        if ratio <= 0.5 and previous:
            assert not current
        elif ratio >= 0.5 and not previous:
            assert current
        previous = current
    assert abs(successes / total - ratio) < 0.006
    assert abs(repeats / total - abs(2 * ratio - 1)) < 0.012


def test_default_four_variants_keep_weights_without_adjacent_duplicates():
    rng = random.Random(42)
    previous = (False, False)
    counts = Counter()
    for _ in range(100_000):
        current = (pick_binary(0.3, previous[0], rng=rng), pick_binary(0.5, previous[1], rng=rng))
        assert current != previous
        counts[current] += 1
        previous = current
    for variant, probability in {
        (False, False): 0.35,
        (False, True): 0.35,
        (True, False): 0.15,
        (True, True): 0.15,
    }.items():
        assert abs(counts[variant] / 100_000 - probability) < 0.006


def test_disabled_and_forced_modes_override_old_history():
    assert not pick_binary(0.0, True)
    assert pick_binary(1.0, False)
