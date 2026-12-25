"""Lot coordonné PROD. Un dépôt Restic dédié, un seul instantané par opération."""

import concurrent.futures
import datetime as dt
import fcntl
import json
import os
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

from preprod_operation import atomic_json
from production import (
    CLEAN,
    DB,
    ETC,
    PROJECT,
    SHELL,
    STATE,
    check,
    healthy,
    host,
    output,
    secret,
)

UTC = dt.UTC
LAST = STATE / "backup.json"


def external(env):
    repo = env["RESTIC_REPOSITORY"]
    if repo.startswith("s3:https://"):
        return True
    check(
        repo == str(STATE / "restic-local") and env.get("WAVY_LOCAL_TEST") == "true",
        "Destination S3 privée requise",
    )
    return False


def recent_external():
    return external(secret(ETC / "restic.env")) and recent()


def restic(*args):
    env = secret(ETC / "restic.env")
    external(env)
    return sp.check_output(["restic", *args], env={**CLEAN, **env}, text=True)


def snapshots():
    return json.loads(restic("snapshots", "--host", PROJECT, "--json"))


def previous(rows, now):
    """Dernier point de la semaine et du mois civils précédents en UTC."""
    daily = sorted(
        (
            (dt.datetime.fromisoformat(r["time"]).astimezone(UTC), r["id"])
            for r in rows
            if r.get("tags") == ["daily"]
        ),
        reverse=True,
    )
    week = now.date() - dt.timedelta(days=now.weekday())
    month = now.date().replace(day=1)
    first = (month - dt.timedelta(days=1)).replace(day=1)
    keep = {}
    for stamp, key in daily:
        day = stamp.date()
        keep.setdefault(day, key)
    chosen = set(list(keep.values())[:7])
    for start, end in ((week - dt.timedelta(days=7), week), (first, month)):
        pick = next((key for day, key in keep.items() if start <= day < end), None)
        if pick:
            chosen.add(pick)
    return [key for _, key in daily if key not in chosen]


def recent():
    try:
        last = json.loads(LAST.read_text())
        return 0 <= time.time() - last["verified"] < 86400 and any(
            r["id"] == last["id"] for r in snapshots()
        )
    except (OSError, ValueError, KeyError, sp.CalledProcessError):
        return False


def export(db, stage):
    start = time.monotonic()
    name = db + "-db-prod"
    path = stage / (db + ".dump")
    with path.open("wb") as stream:
        sp.run(
            ["docker", "exec", name, "sh", "-ec", 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -Z0'],
            env=CLEAN,
            stdout=stream,
            check=True,
        )
    with path.open("rb") as stream:
        sp.run(
            ["docker", "exec", "-i", name, "pg_restore", "-l"],
            env=CLEAN,
            stdin=stream,
            stdout=sp.DEVNULL,
            check=True,
        )
    return round(time.monotonic() - start, 2)


def capture(stage, pause):
    vol = json.loads(output("docker", "volume", "inspect", "wavy-prod_documents-prod"))[0]
    check(vol["Labels"]["com.docker.compose.project"] == PROJECT, "Volume étranger")
    docs = Path(vol["Mountpoint"])
    check(
        all((docs / d).is_dir() and not (docs / d).is_symlink() for d in ("contrats", "notes-frais")),
        "Documents absents",
    )
    check(docs.stat().st_dev == stage.stat().st_dev, "Documents et zone temporaire sur disques différents")
    healthy([SHELL] + [db + "-db-prod" for db in DB] + ["wavy-" + db + "-api-prod" for db in DB])
    # Nginx reçoit SIGQUIT et finit les requêtes. Les API restent démarrées.
    # Les originaux sont immuables. Figer les liens avant de rouvrir les entrées.
    start = time.monotonic()
    try:
        output("docker", "stop", "--time", "120", SHELL)
        check(output("docker", "inspect", "-f", "{{.State.ExitCode}}", SHELL) == "0", "Arrêt forcé")
        for db in DB:
            count = output(
                "docker",
                "exec",
                db + "-db-prod",
                "psql",
                "-U",
                "postgres",
                "-Atc",
                "select count(*) from pg_stat_activity where backend_type='client backend' and pid<>pg_backend_pid() and xact_start is not null",
            )
            check(count == "0", "Transaction en cours")
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            jobs = [pool.submit(export, db, stage) for db in DB]
            begin = time.monotonic()
            shutil.copytree(
                docs,
                stage / "documents",
                copy_function=os.link,
                symlinks=True,
                ignore=shutil.ignore_patterns(".depot-*.tmp"),
            )
            check(
                not any(f.is_symlink() for f in (stage / "documents").rglob("*")),
                "Lien documentaire non autorisé",
            )
            elapsed = time.monotonic() - begin
            times = [j.result() for j in jobs]
    finally:
        if not pause:
            output("docker", "start", SHELL)
    return {
        "export_s": dict(zip(DB, times)),
        "documents_s": round(elapsed, 3),
        "pause_s": round(time.monotonic() - start, 2),
    }


def create(tag):
    host()
    check(tag in ("daily", "migration"), "Type de lot")
    remote = external(secret(ETC / "restic.env"))
    if tag == "migration":
        check(remote, "Une migration exige une sauvegarde externe")
        check(
            not any("migration" in r.get("tags", []) for r in snapshots()),
            "Point avant migration encore protégé",
        )
    start = time.monotonic()
    # Chemin stable pour le cache de déduplication. Pas de purge récursive du volume source.
    stage = STATE / "snapshot"
    stage.mkdir(mode=0o700)
    try:
        shutil.copyfile(STATE / "active.json", stage / "active.json")
        shutil.copyfile(ETC / "alert.env", stage / "alert.env")
        if Path("/etc/caddy/Caddyfile").is_file():
            shutil.copyfile("/etc/caddy/Caddyfile", stage / "Caddyfile")
        metrics = capture(stage, tag == "migration")
        if tag == "daily":
            for _ in range(60):
                if output("docker", "inspect", "-f", "{{.State.Health.Status}}", SHELL) == "healthy":
                    break
                time.sleep(1)
            else:
                raise RuntimeError("Shell indisponible après sauvegarde")
        (stage / "runtime.json").write_text(
            output(
                "docker",
                "ps",
                "--filter",
                "label=com.docker.compose.project=wavy-prod",
                "--format",
                "{{.Names}} {{.Image}}",
            )
        )
        begin = time.monotonic()
        result = restic(
            "--json", "--compression", "auto", "backup", "--host", PROJECT, "--tag", tag, str(stage)
        )
        summary = json.loads(result.splitlines()[-1])
        check(summary["message_type"] == "summary", "Transfert incomplet")
        metrics.update(
            upload_compression_s=round(time.monotonic() - begin, 2),
            bytes_read=summary["total_bytes_processed"],
            bytes_added=summary.get("data_added"),
            bytes_packed=summary.get("data_added_packed"),
        )
        snap = next(s for s in snapshots() if s["id"].startswith(summary["snapshot_id"]))
        members = restic("ls", snap["id"]).splitlines()
        check(
            all(
                str(stage / n) in members
                for n in ["active.json", "documents"] + [db + ".dump" for db in DB]
            ),
            "Lot incomplet",
        )
        restic("check")
        metrics.update(
            external=remote,
            id=snap["id"],
            verified=time.time(),
            duration_s=round(time.monotonic() - start, 2),
            tag=tag,
        )
        print(json.dumps(metrics), flush=True)
        atomic_json(LAST, metrics)
        return snap["id"]
    except BaseException:
        if tag == "migration":
            output("docker", "start", SHELL)
        raise
    finally:
        shutil.rmtree(stage)


def rotate():
    rows = snapshots()
    now = dt.datetime.now(UTC)
    check(
        recent()
        and any(r.get("tags") == ["daily"] and r["id"] == json.loads(LAST.read_text())["id"] for r in rows),
        "Aucun nouveau lot quotidien vérifié",
    )
    expired = previous(rows, now)
    # Le visa explicite porte sur l’identifiant complet du seul lot avant migration.
    approval = ETC / "validated-snapshot"
    if approval.exists():
        key = approval.read_text().strip()
        check(
            any(r["id"] == key and r.get("tags") == ["migration"] for r in rows),
            "Visa de migration incorrect",
        )
        expired.append(key)
    if expired:
        restic("forget", *expired)
        if approval.exists():
            approval.unlink()
        restic("prune")
    print("Points conservés", [(r["id"][:12], r["time"]) for r in snapshots()])


def restore_test():
    check(recent(), "Dernier point indisponible")
    with tempfile.TemporaryDirectory(dir=STATE) as folder:
        start = time.monotonic()
        restic("restore", json.loads(LAST.read_text())["id"], "--target", folder, "--verify")
        data = Path(folder) / (STATE / "snapshot").relative_to("/")
        image = json.loads((data / "active.json").read_text())["manifests"]["postgres.image"].strip()
        check(
            image == json.loads((STATE / "active.json").read_text())["manifests"]["postgres.image"].strip(),
            "Image de restauration non validée",
        )
        check(
            (data / "documents/notes-frais").is_dir() and (data / "documents/contrats").is_dir(),
            "Archive documentaire",
        )
        cid = output(
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--memory=1g",
            "--tmpfs",
            "/var/lib/postgresql/data:size=700m",
            "--pull",
            "never",
            "-e",
            "POSTGRES_PASSWORD=" + uuid.uuid4().hex,
            "-d",
            image,
        )
        try:
            for _ in range(60):
                if not sp.call(
                    ["docker", "exec", cid, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                    env=CLEAN,
                    stdout=sp.DEVNULL,
                ):
                    break
                time.sleep(1)
            for db in DB:
                output("docker", "exec", cid, "createdb", "-U", "postgres", db)
                with (data / (db + ".dump")).open("rb") as f:
                    sp.run(
                        [
                            "docker",
                            "exec",
                            "-i",
                            cid,
                            "pg_restore",
                            "-U",
                            "postgres",
                            "-d",
                            db,
                            "--no-owner",
                            "--no-acl",
                            "--exit-on-error",
                            "--single-transaction",
                        ],
                        env=CLEAN,
                        check=True,
                        stdin=f,
                    )
                output(
                    "docker",
                    "exec",
                    cid,
                    "psql",
                    "-U",
                    "postgres",
                    db,
                    "-c",
                    "select count(*) from flyway_schema_history",
                )
            print("Restauration isolée en secondes", round(time.monotonic() - start, 2))
        finally:
            output("docker", "rm", "-f", cid)


def monitor():
    for path in (STATE, Path("/var/lib/docker")):
        usage = shutil.disk_usage(path)
        check(usage.free > usage.total * 0.2, "Disque saturé")
    mem = {
        line.split(":")[0]: int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
    }
    check(mem["MemAvailable"] > mem["MemTotal"] * 0.1, "Mémoire disponible faible")
    from release_images import COMPONENTS

    healthy([db + "-db-prod" for db in DB] + ["wavy-" + c + "-prod" for c in COMPONENTS])
    for path in ("/", "/pwa/"):
        output(
            "curl",
            "-fsS",
            "--max-time",
            "10",
            "-H",
            "Host: erp.wavyservices.fr",
            "http://127.0.0.1:14443" + path,
            "-o",
            "/dev/null",
        )
    check(0 <= time.time() - json.loads(LAST.read_text())["verified"] < 87000, "Sauvegarde trop ancienne")


def alert(job):
    check(job in ("night", "restore-test", "monitor"), "Tâche inconnue")
    marker = STATE / ("alert-" + job)
    if marker.exists() and time.time() - marker.stat().st_mtime < 21600:
        return
    url = secret(ETC / "alert.env")["WEBHOOK_URL"]
    if not url:
        print("Alerte locale Wavy PROD", job, file=sys.stderr)
        return
    check(url.startswith("https://"), "HTTPS requis")
    data = json.dumps(
        {"text": "Wavy PROD : échec " + job + " — consulter journalctl -u wavy@" + job}
    ).encode()
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            check(200 <= response.status < 300, "Notification refusée")
    except (OSError, ValueError):
        raise RuntimeError("Notification impossible") from None
    marker.touch(mode=0o600)


def interrupted(*args):
    raise SystemExit(143)


if __name__ == "__main__":
    os.umask(0o077)
    host()
    signal.signal(signal.SIGTERM, interrupted)
    if len(sys.argv) == 3 and sys.argv[1] == "alert":
        alert(sys.argv[2])
        sys.exit(0)
    with (STATE / "operation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if sys.argv[1:] == ["night"]:
            create("daily")
            rotate()
        elif sys.argv[1:] == ["restore-test"]:
            restore_test()
        elif sys.argv[1:] == ["monitor"]:
            monitor()
        else:
            raise SystemExit(2)
        (STATE / ("alert-" + sys.argv[1])).unlink(missing_ok=True)
