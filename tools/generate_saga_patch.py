"""Export firmware/ for a stock M5Stack StackChan 1.6.2 checkout."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches/stackchan-v1.6.2-saga.patch"
# Local imports of M5Stack 0808a479 and XiaoZhi 49b4380b, before any Saga edits.
STACKCHAN = "0f6537891ffb60cd0bec65aaf193d5891505fa0a"
XIAOZHI = "c3a069f84278e19b7e40050cef9ac12202f2a55f"
VENDOR = "firmware/xiaozhi-esp32"
VERIFIER = "tools/verify_saga_image.py"


def git(*args, data=None, env=None):
    return subprocess.check_output(["git", *args], cwd=ROOT, input=data, env=env)


def generate():
    objects = os.fsdecode(git("rev-parse", "--path-format=absolute", "--git-path", "objects").rstrip(b"\n"))
    with tempfile.TemporaryDirectory() as tmp:
        # Hash working files in a private index and object store. Packaging must also work before git add.
        store = Path(tmp) / "objects"
        store.mkdir()
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"), GIT_OBJECT_DIRECTORY=str(store),
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)
        # Keep tracked executable bits on filesystems where Git ignores permission changes.
        tracked = git("ls-files", "--stage", "-z", "--", "firmware", VERIFIER)
        git("update-index", "-z", "--index-info", data=tracked, env=env)
        git("add", "-A", "--", "firmware", VERIFIER, env=env)

        def put(path, data):
            oid = git("hash-object", "-w", "--stdin", data=data, env=env).decode().strip()
            git("update-index", "--add", "--cacheinfo", "100644", oid, path, env=env)

        diff = (
            "-c", "diff.suppressBlankEmpty=false", "diff", "--cached", "--binary", "--full-index",
            "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv", "--diff-algorithm=myers",
            "--indent-heuristic", "--unified=3", "--inter-hunk-context=0", "-O", os.devnull,
            "--src-prefix=a/", "--dst-prefix=b/",
        )
        nested = git(*diff, f"--relative={VENDOR}", XIAOZHI, "--", VENDOR, env=env)
        put("firmware/patches/xiaozhi-esp32.patch", nested)

        # Stock fetch_repos.py checks out XiaoZhi separately and applies this nested patch.
        manifest = "firmware/repos.json"
        repos = json.loads(git("show", f":{manifest}", env=env))
        stock = json.loads(git("show", f"{STACKCHAN}:{manifest}", env=env))
        index, vendor = next((i, repo) for i, repo in enumerate(stock) if repo["path"] == "xiaozhi-esp32")
        repos.insert(index, vendor)
        put(manifest, (json.dumps(repos, indent=4) + "\n").encode())
        ignore = "firmware/.gitignore"
        put(ignore, git("show", f":{ignore}", env=env).rstrip(b"\n") + b"\n\nxiaozhi-esp32/\n")
        git("restore", f"--source={STACKCHAN}", "--staged", "--", "firmware/patches/.gitattributes", env=env)
        # The local import commit also contains the bridge and its verifier. Upstream has only its own files.
        stock_tree = git("mktree", data=git("ls-tree", STACKCHAN, "firmware", env=env), env=env).decode().strip()
        return git(*diff, stock_tree, "--", "firmware", f":(exclude){VENDOR}", VERIFIER, env=env)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report a missing or stale patch without writing it")
    args = parser.parse_args()
    patch = generate()
    if args.check:
        if not PATCH.is_file() or patch != PATCH.read_bytes():
            parser.exit(1, "Saga patch is out of date. Run python3 tools/generate_saga_patch.py\n")
    else:
        PATCH.write_bytes(patch)
