"""Verify project-local issue identity and access after membership revocation."""

SIDES = ("ce", "forge")
PHASES = ("before", "revoked", "reloaded")
USERS = ("owner", "reporter", "developer")
PROJECTS = ("alpha", "beta", "gamma", "delta")


def validate(pair):
    def fields(row, names, stage):
        if type(row) is not dict or row.keys() != set(names):
            raise ValueError(stage)

    fields(pair, SIDES, "pair")
    for side in SIDES:
        data = pair[side]
        fields(data, ("users", "projects", *PHASES), side)
        for group, names in (("users", USERS), ("projects", PROJECTS)):
            ids = data[group]
            fields(ids, names, f"{side}.{group}")
            seen = set()
            for name in names:
                value = ids[name]
                if type(value) is not int or value <= 0 or value in seen:
                    raise ValueError(f"{side}.{group}.{name}")
                seen.add(value)

        for phase in PHASES:
            fields(data[phase], PROJECTS, f"{side}.{phase}")
            for alias in PROJECTS:
                row = data[phase][alias]
                expected = dict(project_id=data["projects"][alias], iid=1, marker=f"{side}-origin-{alias}",
                                reporter=200 if phase == "before" else 404, developer=200)
                fields(row, expected, f"{side}.{phase}.{alias}")
                for key, value in expected.items():
                    if type(row[key]) is not type(value) or row[key] != value:
                        raise ValueError(f"{side}.{phase}.{alias}.{key}")

    for alias in PROJECTS:
        if pair["ce"]["projects"][alias] == pair["forge"]["projects"][alias]:
            raise ValueError(f"projects.{alias}")
