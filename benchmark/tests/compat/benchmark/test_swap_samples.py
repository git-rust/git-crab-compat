"""Offline F02 controls for the two seed trials of DB Swap."""
from copy import deepcopy
from itertools import count
import unittest
from unittest.mock import patch

import ledger
import samples
import swap_samples
import test_samples


COUNT = 8
SIDES = {"ce": "reference", "rust": "candidate"}


def fixture():
    return dict(origin_label="a" * 24, ce=ledger.CE, gitcrab="1" * 40, binary_sha256="b" * 64,
                image="gitlab/gitlab-ce@sha256:" + ledger.IMAGE_SHA256, version="19.6.2", source_dirty=False,
                runs={key: dict(target=key, phase="seed", started=False, cases={}, metrics={}) for key in SIDES})


def measure(target, tick, *, failed=False):
    payloads = list(test_samples.PAYLOADS) * 3
    if failed:
        payloads[4] = TimeoutError("private")
        payloads[11] = []
    responses = iter(payloads)

    def fetch(path, trace):
        body = next(responses)
        if isinstance(body, TimeoutError):
            raise body
        trace["received_bytes"] = 20
        return 200, body

    trial = samples.collect(target, COUNT, fetch, lambda: 10, clock=count(37, tick).__next__)
    run = dict(target=target, phase="seed", started=True, cases={})
    client = test_samples.client.Client("http://127.0.0.1:1", dict(owner="o", reader="r", temporary="t"), 22, run)
    with patch.object(samples, "collect", return_value=trial):
        client.measure(COUNT, None)
    return run


def paired(*, failed=False, missing=False):
    data = fixture()
    swap_samples.begin(data, COUNT)
    data["runs"]["ce"] = measure("ce", 1_000_007)
    swap_samples.bind(data, "ce")
    if not missing:
        data["runs"]["rust"] = measure("rust", 2_000_003, failed=failed)
    swap_samples.bind(data, "rust")
    return data


class SwapSamples(unittest.TestCase):
    def test_seed_measurements_preserve_every_request_in_nanoseconds(self):
        profile = swap_samples.profile(COUNT)
        case, = profile
        self.assertEqual((case["case_id"], case["driver"], case["legs"]), (samples.PROFILE, "db_swap", ["A"]))
        self.assertEqual({step["kind"] for step in case["steps"]}, {"measurement"})
        steps = [step for _, _, step in ledger.plan_steps(profile)]
        self.assertEqual(len(steps), 12)
        data = paired()
        data["runs"].update(B=dict(phase="replay", target="B"), C=dict(phase="replay", target="C"))
        original = deepcopy(data)
        records = swap_samples.records(data, COUNT)
        self.assertEqual(data, original)
        self.assertEqual(len(records), 24)
        ledger.validate_payloads(profile, records)
        for target, side in SIDES.items():
            rows = [(event, body) for event, body in records if event["side"] == side]
            requests = data["runs"][target]["performance"]["raw"]["requests"]
            for step, raw, (event, body) in zip(steps, requests, rows, strict=True):
                self.assertEqual(step, f'{raw["stage"]}.{raw["attempt"]}.{raw["operation"]}')
                self.assertEqual(event, dict(run_id=data["origin_label"], case_id=case["case_id"], leg="A",
                                             side=side, attempt=1, step=step, state="observed"))
                self.assertEqual(body, dict(operation=raw["operation"], start_ns=raw["start_ns"],
                                            duration_ns=raw["end_ns"] - raw["start_ns"],
                                            warmup=raw["stage"] == "warmup", completed=True))

    def test_timeout_and_semantic_failure_stay_observed(self):
        records = swap_samples.records(paired(failed=True), COUNT)
        self.assertEqual(len(records), 24)
        self.assertEqual([(event["side"], event["step"], event["state"], body["duration_ns"])
                          for event, body in records if not body["completed"]],
                         [("candidate", "timed.1.user", "observed", 2_000_003),
                          ("candidate", "timed.2.branches", "observed", 2_000_003)])

    def test_missing_series_keeps_both_sides_of_every_step(self):
        records = swap_samples.records(paired(missing=True), COUNT)
        self.assertEqual(len(records), 24)
        missing = {event["step"] for event, body in records if event["side"] == "candidate"
                   and event["state"] == "missing" and body == {"reason": "no_performance"}}
        observed = {event["step"] for event, _ in records if event["side"] == "reference"
                    and event["state"] == "observed"}
        self.assertEqual(len(missing), 12)
        self.assertEqual(missing, observed)

    def test_begin_pins_the_plan_before_collection(self):
        data = fixture()
        original = deepcopy(data)
        swap_samples.begin(data, COUNT)
        self.assertEqual({k: v for k, v in data.items() if k != "f02"}, original)
        self.assertEqual(data["f02"]["run_id"], data["origin_label"])
        self.assertEqual(data["f02"]["count"], COUNT)
        self.assertEqual(data["f02"]["bindings"], {})
        self.assertEqual(data["f02"]["profile_sha256"], ledger.digest(ledger.encode(swap_samples.profile(COUNT))))
        with self.assertRaises(ValueError):
            swap_samples.begin(data, COUNT)
        original["runs"]["ce"] = measure("ce", 1_000_007)
        with self.assertRaises(ValueError):
            swap_samples.begin(original, COUNT)
        data["runs"]["ce"] = deepcopy(original["runs"]["ce"])
        swap_samples.bind(data, "ce")
        self.assertEqual(data["runs"], original["runs"])
        self.assertEqual(set(data["f02"]["bindings"]), {"ce"})

    def test_valid_but_unbound_or_replaced_series_is_rejected(self):
        data = paired()
        with self.assertRaises(ValueError):
            swap_samples.bind(data, "ce")
        with self.assertRaises(ValueError):
            swap_samples.records({k: v for k, v in data.items() if k != "f02"}, COUNT)
        stale = deepcopy(data)
        stale["runs"]["ce"] = measure("ce", 3_000_001)
        with self.assertRaises(ValueError):
            swap_samples.records(stale, COUNT)
        data["f02"]["bindings"]["ce"] = data["f02"]["bindings"]["rust"]
        with self.assertRaises(ValueError):
            swap_samples.records(data, COUNT)
        del data["f02"]["bindings"]["ce"]
        with self.assertRaises(ValueError):
            swap_samples.records(data, COUNT)

    def test_changed_label_or_sample_count_is_rejected(self):
        data = paired()
        for changed in (dict(data, origin_label="c" * 24), dict(data, f02=dict(data["f02"], count=4))):
            with self.assertRaises(ValueError):
                swap_samples.records(changed, COUNT)
        with self.assertRaises(ValueError):
            swap_samples.records(data, 4)
        data["origin_label"] = data["f02"]["run_id"] = "d" * 24
        with self.assertRaises(ValueError):
            swap_samples.records(data, COUNT)


if __name__ == "__main__":
    unittest.main()
