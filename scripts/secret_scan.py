import subprocess
import sys


needles = (b"sk" + b"-or-", b"api" + b" " + b"key")


def git(*args):
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def clean(data):
    lowered = data.lower()
    return not any(needle in lowered for needle in needles)


def scan_index():
    names = git("diff", "--cached", "--name-only", "-z").split(b"\0")
    for raw_name in names:
        if not raw_name:
            continue
        name = raw_name.decode("utf-8", "surrogateescape")
        blob = subprocess.run(["git", "show", ":" + name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if blob.returncode == 0 and not clean(blob.stdout):
            return False
    return True


def scan_history():
    commits = git("rev-list", "--all").splitlines()
    for commit in commits:
        names = git("ls-tree", "-r", "--name-only", "-z", commit).split(b"\0")
        for raw_name in names:
            if not raw_name:
                continue
            name = raw_name.decode("utf-8", "surrogateescape")
            blob = subprocess.run(["git", "show", commit.decode() + ":" + name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            if blob.returncode == 0 and not clean(blob.stdout):
                return False
    return True


if not scan_index() or not scan_history():
    print("SECRET_SCAN_FAILED")
    sys.exit(1)

print("SECRET_SCAN_OK")
