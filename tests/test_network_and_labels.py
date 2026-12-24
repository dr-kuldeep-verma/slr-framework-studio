"""A short loss of the network, and what the contradiction step tells the model."""

import pytest

from slr_studio.ai.base import ConnectionLostError
from slr_studio.ai.client import AIClient
from slr_studio.synthesis.prompts import contradiction_user


class _Flaky:
    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    def complete(self, **_):
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionLostError("Could not reach ChatGPT")
        return "answer"


def _client(provider, slept):
    client = AIClient.__new__(AIClient)
    client.provider = provider
    client.temperature = 0.0
    client._sleep = slept.append
    return client


def test_a_short_network_loss_is_waited_out():
    slept = []
    client = _client(_Flaky(3), slept)
    assert client._complete_when_online("s", "u", 10) == "answer"
    assert slept == [10.0, 20.0, 30.0]


def test_a_long_network_loss_still_stops():
    slept = []
    with pytest.raises(ConnectionLostError):
        _client(_Flaky(99), slept)._complete_when_online("s", "u", 10)
    assert sum(slept) == 180


def test_the_model_sees_what_was_tested_and_which_dataset():
    row = {"dataset": 7, "tested": "AI image -> visit intention", "country": "China",
           "design_family": "randomised_experiment", "sample_size": 100}
    text = contradiction_user("AI origin", "Visit intention", [row, dict(row)], [row])
    assert "tested: AI image -> visit intention" in text
    assert "POSITIVE relationship (1):" in text  # one dataset, not two rows
    assert text.count("dataset 7") == 2  # once a side


def test_a_large_inventory_leaves_out_links_too_thin_to_cite():
    from slr_studio.framework.prompts import render_inventory

    def link(i, grade):
        return {"id": i, "predictor_name": f"P{i}", "outcome_name": "O", "grade": grade,
                "direction": "positive", "n_datasets": 3, "n_agree": 3}

    small = [link(1, "strong"), link(2, "tentative")]
    assert "L2:" in render_inventory(small)
    big = [link(i, "tentative") for i in range(200)] + [link(999, "strong")]
    text = render_inventory(big)
    assert "L999:" in text and "L5:" not in text
    assert "200 more link(s)" in text and "3 agree" in text
