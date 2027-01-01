"""Create a disposable private project and record CE wiki versions alongside its export."""
import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import time
from urllib import request

# Use the same API and Git helpers as the server's manual compat.export_wiki.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server/tests/compat"))
from run import api, smoke


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    base = args.base.rstrip("/")
    secret = os.environ["QA_TOKEN"]
    out = args.output
    out.mkdir(parents=True, exist_ok=False)

    def call(path, method="GET", body=None, status=200):
        code, payload = api(base, secret, path, method, body)
        if code != status:
            raise AssertionError((path, code))
        return payload

    project = call("/projects", "POST", {
        "name": "export-handbook-" + secrets.token_hex(4),
        "visibility": "private",
        "initialize_with_readme": True,
    }, 201)
    root = "/projects/" + str(project["id"])
    project = call(root, "PUT", {"wiki_access_level": "private"})
    fields = ("id", "wiki_enabled", "wiki_access_level", "visibility")
    (out / "project-api.json").write_text(json.dumps({k: project[k] for k in fields}) + "\n")
    url = project["http_url_to_repo"][:-4] + ".wiki.git"
    versions = []
    for method, tail, payload, status in (
        ("POST", "", {"title": "Home", "content": "# Home\nFrom CE\n"}, 201),
        ("POST", "", {"title": "Docs/First guide", "content": "instructions\n"}, 201),
        ("PUT", "/Docs%2FFirst-guide", {"title": "Guide/Welcome", "content": "revised guide\n"}, 200),
    ):
        page = call(root + "/wikis" + tail, method, payload, status)
        head = smoke.git(os.environ, "ls-remote", url, "refs/heads/main",
                         credentials=smoke.auth(os.environ["QA_USERNAME"], secret))
        versions.append({"sha": head.stdout.decode().split()[0], "page": page})
    (out / "versions.json").write_text(json.dumps(versions) + "\n")

    call(root + "/export", "POST", status=202)
    for _ in range(150):
        if call(root + "/export")["export_status"] == "finished":
            break
        time.sleep(0.5)
    else:
        raise TimeoutError("CE export")
    download = request.Request(base + "/api/v4" + root + "/export/download", headers={"PRIVATE-TOKEN": secret})
    with request.urlopen(download, timeout=30) as response:
        (out / "source.tar.gz").write_bytes(response.read())
    print("Downloaded export", project["id"], len(versions), "wiki commits")


if __name__ == "__main__":
    main()
