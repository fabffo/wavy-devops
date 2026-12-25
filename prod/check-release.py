#!/usr/bin/python3 -I
"""Contrôle local installé hors du dépôt, sans réseau ni chargement de code Wavy."""

import hashlib
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path("/opt/wavy-devops")
ETC = Path("/etc/wavy")


def protected(path, uid):
    info = path.lstat()
    if info.st_uid != uid or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
        raise ValueError(f"Propriétaire ou droits non conformes : {path}")
    return info


def verify(root, approval, uid):
    for path in (root.parent, root, root / ".git", approval.parent, approval):
        protected(path, uid)
    revision = approval.read_text().strip()
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Révision complète requise")

    def git(*args):
        return subprocess.check_output(
            ["/usr/bin/git", "--no-replace-objects", *args],
            cwd=root,
            env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        )

    if git("rev-parse", "HEAD").decode().strip() != revision:
        raise ValueError("HEAD différent du visa local")
    tracked = set()
    for entry in git("ls-tree", "-rz", revision).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, expected = meta.split()
        rel = Path(os.fsdecode(name))
        if rel.is_absolute() or ".." in rel.parts or mode not in (b"100644", b"100755") or kind != b"blob":
            raise ValueError("Entrée Git non autorisée")
        path = root / rel
        for parent in rel.parents:
            protected(root / parent, uid)
        info = protected(path, uid)
        if not stat.S_ISREG(info.st_mode) or bool(info.st_mode & 0o111) != (mode == b"100755"):
            raise ValueError(f"Type ou exécution incorrects : {rel}")
        content = path.read_bytes()
        blob = b"blob %d\0" % len(content) + content
        if hashlib.sha1(blob).hexdigest().encode() != expected:
            raise ValueError(f"Fichier différent de la révision approuvée : {rel}")
        tracked.add(path)

    def fail(error):
        raise error

    for folder, dirs, files in os.walk(root, onerror=fail):
        base = Path(folder)
        if base == root:
            dirs.remove(".git")
        for name in dirs:
            protected(base / name, uid)
        for name in files:
            path = base / name
            if path in tracked:
                continue
            if (
                base == root / "deployments"
                and re.fullmatch(r"prod-delivery-[0-9a-f]{32}\.private\.json", name)
                and stat.S_ISREG(protected(path, uid).st_mode)
            ):
                continue
            raise ValueError(f"Fichier supplémentaire : {path}")


if __name__ == "__main__":
    try:
        verify(ROOT, ETC / "approved-commit", 0)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"PROD refusée : {exc}")
