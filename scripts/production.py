"""Paramètres et opérations Compose de la cible PROD du moteur commun."""

import hashlib
import json
import os
import re
import socket
import subprocess as sp
import time
from pathlib import Path

from preprod_config import check, dotenv
from preprod_operation import atomic_json
from release_images import release, verify

ETC = Path("/etc/wavy")
STATE = Path("/var/lib/wavy")
DB = ("socle", "tiers", "contrats", "factures", "tresorerie")
ORIGIN = "https://erp.wavyservices.fr"
PROJECT = "wavy-prod"
SHELL = "wavy-erp-shell-prod"
CLEAN = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/root",
    "DOCKER_HOST": "unix:///var/run/docker.sock",
}


def output(*args, **kw):
    return sp.check_output(args, text=True, env=CLEAN, **kw).strip()


def host():
    check(Path(__file__).resolve().parents[1] == Path("/opt/wavy-devops"), "Chemin PROD requis")
    check(os.geteuid() == 0 and socket.gethostname() == "wavy-erp-prod", "Hôte PROD requis")
    check(
        (ETC / "machine-id").read_text().strip() == Path("/etc/machine-id").read_text().strip(),
        "Identité PROD",
    )
    check(not (ETC / "machine-id").stat().st_mode & 0o022, "Marqueur modifiable")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)


def read_operator():
    # Identité fixée localement, jamais par les manifestes promus depuis GitHub.
    operator = ETC / "operator"
    check(
        not operator.is_symlink() and operator.stat().st_uid == 0 and not operator.stat().st_mode & 0o077,
        "Identité locale non protégée",
    )
    return operator.read_text().strip()


def authorize_install():
    name = read_operator()
    check(os.isatty(0) and os.isatty(1), "Terminal personnel requis")
    check(
        name == "fabrice"
        and os.environ.get("SUDO_USER") == name
        or name == "initialisation"
        and (ETC / "empty").is_file()
        and not (STATE / "initialized").exists(),
        "Livraison réservée à l’administrateur",
    )
    output("/usr/local/sbin/wavy-check-release")


def secret(path):
    check(
        not path.is_symlink() and path.stat().st_uid == 0 and not path.stat().st_mode & 0o077,
        "Secret non protégé",
    )
    return dotenv(path)


def application(values):
    for k, v in {
        "COMPOSE_PROJECT_NAME": PROJECT,
        "WAVY_COOKIE_SECURE": "true",
        "WAVY_PUBLIC_URL": ORIGIN,
        "WAVY_CORS_ALLOWED_ORIGIN_PATTERNS": ORIGIN,
        "WAVY_PUBLIC_HTTP_PORT": "14443",
        "WAVY_PWA_ENABLED": "true",
        "WAVY_AI_ACHAT_AUTO_CREATION_ENABLED": "false",
        "WAVY_BOOTSTRAP_ENABLED": "false",
        "WAVY_BOOTSTRAP_PLATFORM_ADMIN_ENABLED": "false",
    }.items():
        check(values.get(k) == v, k)
    passwords = [values["WAVY_" + db.upper() + "_DB_PASSWORD"] for db in DB]
    passwords.extend(values["WAVY_" + db.upper() + "_PG_ADMIN_PASSWORD"] for db in DB)
    check(not any("CHANGE_ME" in v for v in values.values()), "Configuration incomplète")
    passwords += [
        values["WAVY_" + key]
        for key in ("SESSION_SECRET", "TIERS_SERVICE_PASSWORD", "BOOTSTRAP_ADMIN_PASSWORD")
    ]
    check(
        len(set(passwords)) == len(passwords) and min(map(len, passwords)) >= 32, "Secrets distincts requis"
    )
    check(values["WAVY_NOTES_WRITES_ENABLED"] in ("true", "false"), "Droits Notes")
    check(
        (values["WAVY_AI_PROVIDER"] == "anthropic" and values["WAVY_AI_API_KEY"])
        or (
            not values["WAVY_AI_PROVIDER"] and not values["WAVY_AI_API_KEY"] and not values["WAVY_AI_MODEL"]
        ),
        "Configuration IA incomplète",
    )
    check(all(k.startswith("WAVY_") or k == "COMPOSE_PROJECT_NAME" for k in values), "Variables étrangères")
    return values


def model(root, values):
    import yaml

    # Utiliser uniquement les modèles versionnés, jamais la configuration machine PREPROD.
    def template(name):
        return (
            (root / name)
            .read_text()
            .replace("-preprod", "-prod")
            .replace("preprod,secure", "production,secure")
        )

    spec = yaml.safe_load(template("docker-compose.preprod.yml"))
    # Les ancres YAML peuvent désigner le même dictionnaire.
    spec = json.loads(json.dumps(spec))
    services = spec["services"]
    pwa = json.loads(template("docker-compose.preprod-pwa.yml"))["services"]
    writes = values["WAVY_NOTES_WRITES_ENABLED"] == "true"
    for name, item in pwa.items():
        services[name]["environment"].update(item["environment"])
        services[name]["volumes"] = item["volumes"]
    for mount in services[SHELL]["volumes"]:
        path = mount["source"]
        if path.endswith("routes-open.conf"):
            path = "./prod/routes.conf"
        if "NOTES_NGINX_CONFIG" in path:
            path = "./docker/recette-pwa/notes-" + ("write" if writes else "read") + ".conf"
        mount["source"] = path
    services["wavy-factures-api-prod"]["volumes"][0]["read_only"] = not writes
    spec["networks"] = {"web": {}, "api": {"internal": True}, "sortie": {}}
    pg = (root / "versions/postgres.image").read_text().strip()
    check(re.fullmatch(r"postgres:16[.]\d+-alpine@sha256:[a-f0-9]{64}", pg), "PostgreSQL")
    for name, s in services.items():
        if name.endswith("-postgres"):
            network = "db-" + name.split("-")[0]
            spec["networks"][network] = {"internal": True}
            env = s["environment"]
            env.update(
                WAVY_DB_ROLE=env["POSTGRES_USER"],
                WAVY_DB_PASSWORD=env["POSTGRES_PASSWORD"],
                POSTGRES_USER="postgres",
                POSTGRES_PASSWORD="${WAVY_" + name.split("-")[0].upper() + "_PG_ADMIN_PASSWORD:?required}",
            )
            s["volumes"].append(
                {
                    "type": "bind",
                    "source": "./prod/init-db.sh",
                    "target": "/docker-entrypoint-initdb.d/init-db.sh",
                    "read_only": True,
                }
            )
            s["networks"] = [network]
            check(s["image"] == pg, "Référence PostgreSQL non conforme")
        elif "-api-" in name:
            db = name.split("-")[1]
            s["networks"] = ["api", "db-" + db]
            if db == "factures":
                s["networks"].append("sortie")
            s["environment"]["SPRING_JPA_HIBERNATE_DDL_AUTO"] = "validate"
        else:
            s["networks"] = ["web"]
            if name in ("wavy-gateway-prod", "wavy-socle-front-prod"):
                s["networks"].append("api")
        if name == "wavy-gateway-prod":
            s["environment"]["SPRING_APPLICATION_JSON"] = json.dumps(
                {
                    "spring.cloud.gateway.server.webflux.globalcors.cors-configurations.[/**].allowed-origins": ORIGIN
                }
            )
        if name != SHELL:
            check(not s.get("ports"), "Port interne publié")
        if "healthcheck" in s:
            s["healthcheck"]["start_period"] = "180s"
        s["stop_grace_period"] = "90s"
        s["logging"] = {"driver": "local", "options": {"max-size": "10m", "max-file": "4"}}
    services[SHELL]["ports"] = ["127.0.0.1:14443:80"]
    services[SHELL]["stop_signal"] = "SIGQUIT"
    services[SHELL]["labels"] = {
        "fr.wavy.config": hashlib.sha256(
            b"".join((root / m["source"]).read_bytes() for m in services[SHELL]["volumes"])
        ).hexdigest()
    }
    return spec


def compose(root, values, *args):
    spec = model(root, values)
    cmd = [
        "docker",
        "compose",
        "--project-directory",
        str(root),
        "--env-file",
        "/dev/null",
        "-p",
        PROJECT,
        "-f",
        "-",
        *args,
    ]
    env = {**CLEAN, **values, **release(root, "prod")[0], **release(root, "prod")[1]}
    return sp.check_output(cmd, input=json.dumps(spec), env=env, text=True, stderr=sp.PIPE)


def healthy(names):
    for item in json.loads(output("docker", "inspect", *names)):
        check(item["Config"]["Labels"]["com.docker.compose.project"] == PROJECT, "Conteneur étranger")
        check(item["State"]["Health"]["Status"] == "healthy", "Santé " + item["Name"])


def required(changed, images, reviewed, recent, before=None):
    need_recent = False
    for key in changed:
        if key.endswith("-postgres"):
            return True
        if key.endswith("-api") or key == "gateway":
            if before is not None and before[key]["reference"] == images[key]:
                return True
            if reviewed.get(key) != images[key].split("@")[1]:
                return True
            need_recent = True
    return need_recent and not recent()


def plan(root, images):
    host()
    check(images == release(root, "preprod")[2] and len(images) == 13, "Promotion différente")
    check(
        not output(
            "git",
            "-C",
            str(root),
            "status",
            "--porcelain",
            "--",
            "scripts",
            "versions/prod*",
            "versions/preprod.*",
            "prod",
            "docker",
            "docker-compose*",
            "versions/postgres.image",
            "wavy",
        ),
        "Dépôt modifié",
    )
    revision = output("git", "-C", str(root), "rev-parse", "--short", "HEAD")
    check(
        input("Pour installer en production, saisir PROD " + revision + " : ") == "PROD " + revision,
        "Confirmation",
    )
    values = application(secret(ETC / "application.env"))
    spec = json.loads(compose(root, values, "config", "--format", "json"))
    names = {f"wavy-{c}-prod": c for c in images}
    names.update({db + "-postgres": db + "-postgres" for db in DB})
    check(set(spec["services"]) == set(names), "Services inattendus")
    for name, key in names.items():
        if key in images:
            check(spec["services"][name]["image"] == images[key], "Image non conforme")
    volumes = set(output("docker", "volume", "ls", "--format", "{{.Name}}").splitlines())
    expected = {v["name"] for v in spec["volumes"].values()}
    containers = output(
        "docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=" + PROJECT
    ).splitlines()
    initial = not containers and not volumes.intersection(expected)
    if initial:
        check(
            not output(
                "docker", "volume", "ls", "--filter", "label=com.docker.compose.project=" + PROJECT, "-q"
            ),
            "Volumes résiduels",
        )
        check(
            not (STATE / "initialized").exists() and (ETC / "empty").read_text().strip() == revision,
            "Initialisation non autorisée",
        )
        changed = list(names.values())
    else:
        check(len(containers) == len(names), "Nombre de conteneurs inattendu")
        check(
            expected <= volumes and (STATE / "initialized").exists(),
            "Volumes absents ou première installation incomplète",
        )
        previous = json.loads((STATE / "active.json").read_text())
        for key, value in previous["values"].items():
            if "_DB_" in key or "_PG_ADMIN_" in key:
                check(values.get(key) == value, "Rotation SQL à effectuer séparément")
        objects = json.loads(output("docker", "inspect", *containers))
        active = {c["Config"]["Labels"]["com.docker.compose.service"]: c for c in objects}
        check(set(active) == set(names), "Parc incomplet")
        hashes = dict(line.split() for line in compose(root, values, "config", "--hash", "*").splitlines())
        changed = []
        for name, key in names.items():
            obj = active[name]
            conf = obj["Config"]
            if key in ("factures-api", "contrats-api"):
                check(
                    any(
                        m.get("Name") == spec["volumes"]["documents-prod"]["name"]
                        and m["Destination"]
                        == ("/app/justificatifs" if key == "factures-api" else "/app/data")
                        for m in obj["Mounts"]
                    ),
                    "Volume documentaire",
                )
            if key.endswith("-postgres"):
                check(
                    any(
                        m.get("Name") == spec["volumes"][name + "-prod-data"]["name"]
                        and m["Destination"] == "/var/lib/postgresql/data"
                        for m in obj["Mounts"]
                    ),
                    "Volume PostgreSQL",
                )
            if (
                conf["Image"] != spec["services"][name]["image"]
                or conf["Labels"]["com.docker.compose.config-hash"] != hashes[name]
            ):
                changed.append(key)
        healthy([c["Name"] for c in objects])
    if changed:
        verify(root, "prod", {c: images[c] for c in changed if c in images})
        if any(c.endswith("-postgres") for c in changed):
            output("docker", "pull", (root / "versions/postgres.image").read_text().strip())
    return values, spec, changed, initial


def apply(root, values, spec, changed, initial, paused=False):
    if not changed:
        return
    services = spec["services"]
    db = [c for c in changed if c.endswith("-postgres")]
    if initial:
        volume = spec["volumes"]["documents-prod"]["name"]
        output(
            "docker",
            "volume",
            "create",
            "--label",
            "com.docker.compose.project=" + PROJECT,
            "--label",
            "com.docker.compose.volume=documents-prod",
            volume,
        )
        cmd = ["docker", "run", "--rm", "--network", "none", "--pull", "never", "--entrypoint", "sh"]
        for api, folder in [("contrats", "contrats"), ("factures", "notes-frais")]:
            image = services["wavy-" + api + "-api-prod"]["image"]
            owner = output(*cmd, image, "-ec", 'echo "$(id -u):$(id -g)"')
            check(re.fullmatch("[1-9][0-9]*:[0-9]+", owner), "UID applicatif")
            output(
                *cmd,
                "-v",
                volume + ":/docs",
                (root / "versions/postgres.image").read_text().strip(),
                "-ec",
                f"mkdir /docs/{folder}; chmod 700 /docs/{folder}; chown {owner} /docs/{folder}",
            )
        (ETC / "empty").unlink()

    def up(names):
        if names:
            compose(
                root,
                values,
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "--pull",
                "never",
                "--wait",
                "--wait-timeout",
                "600",
                *names,
            )

    up(db)
    apps = ["wavy-" + c + "-prod" for c in changed if c not in db]
    up([name for name in apps if "-api-" in name])
    up([name for name in apps if name == "wavy-gateway-prod"])
    up([name for name in apps if "-front-" in name or name == "wavy-pwa-prod"])
    if paused and SHELL not in apps:
        output("docker", "start", SHELL)
        for _ in range(60):
            if output("docker", "inspect", "-f", "{{.State.Health.Status}}", SHELL) == "healthy":
                break
            time.sleep(1)
    up([SHELL] if SHELL in apps else [])
    if SHELL not in apps and apps and not paused:
        output("docker", "exec", SHELL, "nginx", "-t")
        output("docker", "exec", SHELL, "nginx", "-s", "reload")
    healthy([v["container_name"] for v in services.values()])
    for name in apps + db:
        s = services[name]
        obj = json.loads(output("docker", "inspect", s["container_name"]))[0]
        check(obj["Config"]["Image"] == s["image"], "Image inattendue")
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
    atomic_json(
        STATE / "active.json",
        {
            "values": values,
            "git": output("git", "-C", str(root), "rev-parse", "HEAD"),
            "manifests": {
                n: (root / "versions" / n).read_text()
                for n in ("prod.env", "prod.digests", "postgres.image", "prod.stateless.json")
            },
        },
    )
    if initial:
        (STATE / "initialized").touch(mode=0o600)
