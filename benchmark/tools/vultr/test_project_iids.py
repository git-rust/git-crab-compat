"""Offline checks for project-scoped issue IDs and membership revocation."""
import unittest

import project_iids


PHASES = ("before", "revoked", "reloaded")


def pair():
    result = {}
    for side, start in (("ce", 1), ("forge", 2)):
        projects = dict(alpha=start, beta=start + 1, gamma=start + 2, delta=start + 3)
        users = dict(owner=11, reporter=12, developer=13)
        result[side] = dict(users=users, projects=projects)
        for phase in PHASES:
            result[side][phase] = {
                alias: dict(project_id=pid, iid=1, marker=f"{side}-origin-{alias}",
                            reporter=200 if phase == "before" else 404, developer=200)
                for alias, pid in projects.items()
            }
    return result


class ProjectIIDs(unittest.TestCase):
    def test_same_iid_and_overlapping_ids_for_different_projects(self):
        self.assertIsNone(project_iids.validate(pair()))

    def test_swapping_two_projects_with_the_same_iid_is_detected(self):
        for phase in PHASES:
            data = pair()
            rows = data["forge"][phase]
            a, b = rows["alpha"], rows["beta"]
            a["project_id"], b["project_id"] = b["project_id"], a["project_id"]
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                project_iids.validate(data)

    def test_consistent_rows_cannot_hide_invalid_project_or_user_ids(self):
        for alias, pid in (("alpha", 0), ("alpha", True), ("alpha", 1.0), ("alpha", 2), ("delta", 5)):
            data = pair()
            data["ce"]["projects"][alias] = pid
            for phase in PHASES:
                data["ce"][phase][alias]["project_id"] = pid
            with self.subTest(alias=alias, project=pid), self.assertRaises(ValueError):
                project_iids.validate(data)
        for uid in (0, True, 12):
            data = pair()
            data["forge"]["users"]["owner"] = uid
            with self.subTest(owner=uid), self.assertRaises(ValueError):
                project_iids.validate(data)

    def test_every_phase_requires_all_projects_and_roles(self):
        for phase in PHASES:
            for path in ((phase,), (phase, "gamma"), (phase, "delta", "developer")):
                data = pair()
                target = data["ce"]
                for key in path[:-1]:
                    target = target[key]
                del target[path[-1]]
                with self.subTest(path=path), self.assertRaises(ValueError):
                    project_iids.validate(data)

    def test_origin_access_and_exact_observation_fields(self):
        for phase in PHASES:
            for field, value in (("iid", 2), ("iid", True), ("marker", "ce-origin-alpha"),
                                 ("marker", "forge-origin-beta"), ("raw", "unexpected"),
                                 ("reporter", 404 if phase == "before" else 200),
                                 ("developer", 404), ("developer", 200.0)):
                data = pair()
                data["forge"][phase]["alpha"][field] = value
                with self.subTest(phase=phase, field=field, value=value), self.assertRaises(ValueError):
                    project_iids.validate(data)


if __name__ == "__main__":
    unittest.main()
