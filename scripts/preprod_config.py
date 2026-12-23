#!/usr/bin/env python3
"""Validation PREPROD sans daemon, sans exécution du dotenv, sans sortie de secrets."""
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import subprocess
import sys
sys.dont_write_bytecode = True
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
COMPONENTS = ('socle-api tiers-api contrats-api factures-api tresorerie-api gateway '
              'socle-front tiers-front contrats-front factures-front tresorerie-front pwa erp-shell').split()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def dotenv(path):
    check(path.is_file(), f'Fichier requis absent : {path.name}')
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = re.fullmatch(r'([A-Z][A-Z0-9_]*)=(.*)', line)
        check(match is not None, f'Syntaxe dotenv invalide : {path.name}')
        key, value = match.groups()
        check(key not in values, f'Variable dupliquée : {key}')
        # Deliberately restrict to literal values; shell and Compose must agree.
        if value.startswith("'") and value.endswith("'"):
            value = value[1:-1]
            check("'" not in value, f'Quote interne interdite : {key}')
        else:
            check(not any(c in value for c in "\"'$#\\"), f'Utiliser une valeur littérale entre quotes simples : {key}')
        check('CHANGE_ME' not in value, f'Placeholder à remplacer : {key}')
        values[key] = value
    return values


def inputs(env_path):
    e = dotenv(env_path)
    v = dotenv(ROOT / 'versions/preprod.env')
    d = dotenv(ROOT / 'versions/preprod.digests')
    check(not (e.keys() & (v.keys() | d.keys())), 'Versions/digests/registre interdits dans le dotenv machine')
    check(set(v) == {'WAVY_IMAGE_REGISTRY'} | {c.upper().replace('-', '_')+'_VERSION' for c in COMPONENTS}, 'Clés du manifeste versions inattendues')
    check(set(d) == {c.upper().replace('-', '_')+'_DIGEST' for c in COMPONENTS}, 'Clés du manifeste digests inattendues')
    check(v['WAVY_IMAGE_REGISTRY'] == 'ghcr.io/fabffo', 'Registre PREPROD inattendu')
    for c in COMPONENTS:
        key = c.upper().replace('-', '_')
        check(re.fullmatch(r'\d+\.\d+\.\d+-[0-9a-f]{7,40}', v[key+'_VERSION']), f'Version invalide : {c}')
        check(re.fullmatch(r'sha256:[0-9a-f]{64}', d[key+'_DIGEST']), f'Digest invalide : {c}')
    return e, v, d


PWA_MOUNTS = {
    '/etc/nginx/templates/default.conf.template': 'docker/recette-pwa/shell.conf.template',
    '/etc/nginx/pwa-route.conf': 'docker/preprod-pwa/routes-open.conf',
    '/usr/share/nginx/html/pwa-integration.json': 'docker/recette-pwa/integration-open.json',
    '/etc/nginx/wavy-pwa/notes.conf': 'docker/recette-pwa/notes-read.conf',
}


def pwa_visible(e):
    for key in ('WAVY_PWA_ENABLED', 'WAVY_NOTES_WRITES_ENABLED'):
        check(e.get(key, 'false') in ('true', 'false'), f'{key} : true ou false requis')
    enabled = e.get('WAVY_PWA_ENABLED', 'false') == 'true'
    if enabled:
        check(e.get('WAVY_ACCESS_MODE') == 'https' and e.get('WAVY_PUBLIC_URL', '').startswith('https://'), 'PWA PREPROD : HTTPS requis')
    return enabled


def compose_args(env_path, args):
    # No inherited variable may override a manifest or the machine dotenv.
    machine = dotenv(env_path)
    enabled = pwa_visible(machine)
    writes = machine.get('WAVY_NOTES_WRITES_ENABLED', 'false') == 'true'
    extra = ['-f', str(ROOT/'docker-compose.preprod-pwa.yml')] if enabled else []
    raw = (ROOT / 'docker-compose.preprod.yml').read_text()
    if enabled: raw += (ROOT/'docker-compose.preprod-pwa.yml').read_text()
    keys = set(re.findall(r'\$\{([A-Z][A-Z0-9_]*)', raw))
    clean = {k: val for k, val in os.environ.items() if k not in keys and not k.startswith('COMPOSE_')}
    # Valeurs derivees du dotenv, jamais d'un override du shell appelant.
    clean['WAVY_NOTES_NGINX_CONFIG'] = 'notes-write.conf' if writes else 'notes-read.conf'
    clean['WAVY_NOTES_STORAGE_READ_ONLY'] = 'false' if writes else 'true'
    return (['docker', 'compose', '--env-file', str(env_path), '--env-file', str(ROOT / 'versions/preprod.env'), '--env-file', str(ROOT / 'versions/preprod.digests'),
             '-p', 'wavy-preprod', '-f', str(ROOT / 'docker-compose.preprod.yml')] + extra + args, clean)


def pwa_storage_check(env_path):
    e, v, d = inputs(env_path)
    if not pwa_visible(e): return
    volume = 'wavy-preprod_documents-preprod'
    obj = json.loads(subprocess.check_output(['docker','volume','inspect',volume], stderr=subprocess.DEVNULL))[0]
    labels = obj.get('Labels', {})
    check(obj.get('Driver') == 'local' and not obj.get('Options')
          and labels.get('com.docker.compose.project') == 'wavy-preprod'
          and labels.get('com.docker.compose.volume') == 'documents-preprod', 'Stockage Notes hors PREPROD')
    image = v['WAVY_IMAGE_REGISTRY']+'/wavy-factures-api@'+d['FACTURES_API_DIGEST']
    user = subprocess.check_output(['docker','image','inspect','-f','{{.Config.User}}',image], stderr=subprocess.DEVNULL, text=True).strip()
    check(user and user.split(':')[0] not in ('0','root'), 'Utilisateur Factures non prive')
    # Aucun mkdir/chown : sous-repertoire deja existant, monte seul et en lecture seule.
    command = ['docker','run','--rm','--pull','never','--network','none','--read-only',
               '--cap-drop','ALL','--security-opt','no-new-privileges:true',
               '--mount',f'type=volume,source={volume},target=/app/justificatifs,volume-nocopy,volume-subpath=notes-frais,readonly',
               '--entrypoint','sh',image,'-ec',
               'test -d /app/justificatifs; test -r /app/justificatifs; test -x /app/justificatifs; test ! -L /app/justificatifs']
    probe = list(command)
    probe[probe.index('--mount')+1] = f'type=volume,source={volume},target=/documents,volume-nocopy,readonly'
    probe[-1] = 'test -d /documents/notes-frais; test ! -L /documents/notes-frais'
    check(subprocess.run(probe, capture_output=True).returncode == 0,
          'Sous-repertoire Notes absent, inaccessible ou lien symbolique : aucune mutation')
    check(subprocess.run(command, capture_output=True).returncode == 0,
          'Stockage Notes absent ou illisible pour Factures : aucune creation ni correction automatique')
    print('OK stockage Notes : volume PREPROD existant, sous-repertoire prive lisible, controle en lecture seule.')


def render(env_path):
    cmd, clean = compose_args(env_path, ['config', '--quiet'])
    check(subprocess.run(cmd, env=clean, capture_output=True).returncode == 0, 'Compose config --quiet a échoué (sortie masquée pour protéger les secrets)')
    cmd, clean = compose_args(env_path, ['config', '--format', 'json'])
    result = subprocess.run(cmd, env=clean, capture_output=True)
    check(result.returncode == 0, 'Compose JSON a échoué')
    return json.loads(result.stdout)


AI_DEFAULTS = {
    'WAVY_AI_PROVIDER': '',
    'WAVY_AI_MODEL': '',
    'WAVY_AI_API_KEY': '',
    'WAVY_AI_TIMEOUT_SECONDS': '60',
    'WAVY_AI_MAX_FILE_SIZE_MB': '10',
    'WAVY_AI_ACHAT_AUTO_CREATION_ENABLED': 'false',
    'WAVY_AI_ACHAT_MINIMUM_CONFIDENCE': '0.90',
}


def validate_ai(e):
    ai = {key: e.get(key, default) for key, default in AI_DEFAULTS.items()}
    credentials = [ai[key].strip() for key in
                   ('WAVY_AI_PROVIDER', 'WAVY_AI_MODEL', 'WAVY_AI_API_KEY')]
    check(not any(ai[key] for key in ('WAVY_AI_PROVIDER', 'WAVY_AI_MODEL', 'WAVY_AI_API_KEY'))
          or all(credentials),
          'IA : provider, modèle et clé API requis ensemble')
    for key in ('WAVY_AI_TIMEOUT_SECONDS', 'WAVY_AI_MAX_FILE_SIZE_MB'):
        check(re.fullmatch(r'[0-9]+', ai[key]) and int(ai[key]) > 0,
              f'{key} : entier strictement positif requis')
    key = 'WAVY_AI_ACHAT_AUTO_CREATION_ENABLED'
    check(ai[key] in ('true', 'false'), f'{key} : true ou false requis')
    check(ai[key] != 'true' or all(credentials),
          'IA : création automatique exige provider, modèle et clé API')
    key = 'WAVY_AI_ACHAT_MINIMUM_CONFIDENCE'
    try:
        confidence = Decimal(ai[key])
    except InvalidOperation:
        raise ValueError(f'{key} : nombre entre 0 et 1 requis') from None
    check(confidence.is_finite() and 0 <= confidence <= 1,
          f'{key} : nombre entre 0 et 1 requis')
    return ai


def validate(env_path):
    e, v, d = inputs(env_path)
    check(env_path.stat().st_mode & 0o077 == 0, 'Le dotenv doit être privé : chmod 600')
    required = ['COMPOSE_PROJECT_NAME', 'WAVY_PUBLIC_URL', 'WAVY_CORS_ALLOWED_ORIGIN_PATTERNS',
                'WAVY_BOOTSTRAP_TENANT_CODE', 'WAVY_BOOTSTRAP_TENANT_NAME', 'WAVY_BOOTSTRAP_COMPANY_NAME',
                'WAVY_BOOTSTRAP_COMPANY_SIREN', 'WAVY_BOOTSTRAP_ADMIN_EMAIL', 'WAVY_BOOTSTRAP_ADMIN_PASSWORD',
                'WAVY_SESSION_SECRET', 'WAVY_BACKUP_ENCRYPTION_PASSPHRASE']
    required += ['WAVY_'+c+'_DB_PASSWORD' for c in ['SOCLE', 'TIERS', 'CONTRATS', 'FACTURES', 'TRESORERIE']]
    required += ['WAVY_TIERS_SERVICE_USERNAME', 'WAVY_TIERS_SERVICE_PASSWORD']
    for key in required:
        check(bool(e.get(key)), f'Variable obligatoire absente : {key}')
    check(e['COMPOSE_PROJECT_NAME'] == 'wavy-preprod', 'Projet différent de wavy-preprod')
    check('WAVY_IMAGE_TAG' not in e and 'WAVY_PUBLIC_HTTPS_PORT' not in e, 'Ancienne variable PREPROD interdite')
    check(e.get('WAVY_BOOTSTRAP_ENABLED') in ('true', 'false'), 'Bootstrap : true ou false requis')
    platform_admin_key = 'WAVY_BOOTSTRAP_PLATFORM_ADMIN_ENABLED'
    platform_admin = e.get(platform_admin_key, 'false')
    check(platform_admin in ('true', 'false'), f'{platform_admin_key} : true ou false requis')
    bootstrap_names = ('WAVY_BOOTSTRAP_ADMIN_FIRST_NAME', 'WAVY_BOOTSTRAP_ADMIN_LAST_NAME')
    if e['WAVY_BOOTSTRAP_ENABLED'] == 'true':
        for key in bootstrap_names:
            check(bool(e.get(key, '').strip()), f'Identité bootstrap obligatoire : {key}')
    check(re.fullmatch(r'\d{9}', e['WAVY_BOOTSTRAP_COMPANY_SIREN']), 'SIREN : 9 chiffres requis')
    check(re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', e['WAVY_BOOTSTRAP_ADMIN_EMAIL']), 'Email bootstrap invalide')
    for key, size in [('WAVY_BOOTSTRAP_ADMIN_PASSWORD', 12), ('WAVY_SESSION_SECRET', 32), ('WAVY_BACKUP_ENCRYPTION_PASSPHRASE', 32)]:
        check(len(e[key]) >= size, f'Longueur minimale {size} requise : {key}')
    passwords = [e['WAVY_'+c+'_DB_PASSWORD'] for c in ['SOCLE', 'TIERS', 'CONTRATS', 'FACTURES', 'TRESORERIE']]
    check(all(len(p) >= 12 for p in passwords) and len(set(passwords)) == 5, 'Les cinq mots de passe DB doivent être distincts et contenir au moins 12 caractères')
    check(re.fullmatch(r'[1-9][0-9]*', e.get('WAVY_BACKUP_RETENTION_DAYS', '')), 'Rétention invalide')
    port = e.get('WAVY_PUBLIC_HTTP_PORT', '24443')
    check(port.isdigit() and 1024 <= int(port) <= 65535, 'Port HTTP invalide')
    url = e['WAVY_PUBLIC_URL']
    u = urlsplit(url)
    check(u.hostname and not u.username and not u.password and not u.query and not u.fragment and u.path == '', 'URL publique : origine exacte sans chemin')
    mode = e.get('WAVY_ACCESS_MODE')
    check(mode in ('tunnel', 'https'), 'Mode accès : tunnel ou https')
    check(e.get('WAVY_COOKIE_SECURE') == ('false' if mode == 'tunnel' else 'true'), 'Cookie Secure incompatible avec le mode accès')
    if mode == 'tunnel':
        check(url == 'http://localhost:'+port, 'Tunnel : origine attendue http://localhost:<port HTTP>')
    else:
        check(u.scheme == 'https' and u.hostname not in ('localhost', '127.0.0.1') and not u.hostname.endswith('.example.com'), 'HTTPS : domaine réel dédié requis')
    check(e['WAVY_CORS_ALLOWED_ORIGIN_PATTERNS'] == url, 'CORS doit correspondre uniquement à WAVY_PUBLIC_URL')
    check(len(e['WAVY_TIERS_SERVICE_PASSWORD']) >= 12, 'Mot de passe interservice trop court')
    ai = validate_ai(e)
    visible = pwa_visible(e)
    writes = e.get('WAVY_NOTES_WRITES_ENABLED', 'false') == 'true'
    pwa_mounts = dict(PWA_MOUNTS)
    if writes:
        pwa_mounts['/etc/nginx/wavy-pwa/notes.conf'] = 'docker/recette-pwa/notes-write.conf'
    config = render(env_path)
    services = config['services']
    expected = {'wavy-'+c+'-preprod' for c in COMPONENTS} | {c+'-postgres' for c in ['socle','tiers','contrats','factures','tresorerie']}
    check(set(services) == expected and config['name'] == 'wavy-preprod', 'Services/projet inattendus')
    network = config.get('networks', {}).get('wavy-preprod', {})
    check(network.get('name') == 'wavy-preprod' and not network.get('external'), 'Réseau externe ou hors PREPROD')
    expected_volumes = {db+'-postgres-preprod-data' for db in ['socle','tiers','contrats','factures','tresorerie']} | {'documents-preprod'}
    check(set(config.get('volumes', {})) == expected_volumes, 'Volumes PREPROD inattendus')
    for key, volume in config['volumes'].items():
        check(volume.get('name') == 'wavy-preprod_'+key and not volume.get('external') and not volume.get('driver_opts'), 'Volume hors projet PREPROD')
    for db in ['socle','tiers','contrats','factures','tresorerie']:
        service = services[db+'-postgres']
        check(service['container_name'] == db+'-db-preprod', 'Nom de base hors PREPROD')
        check(re.fullmatch(r'postgres:16[.]\d+-alpine@sha256:[0-9a-f]{64}', service['image']) and service['image'] == (ROOT / 'versions/postgres.image').read_text().strip(), 'Image PostgreSQL non approuvée')
        se = service['environment']
        prefix = 'WAVY_'+db.upper()+'_DB_'
        check(se['POSTGRES_PASSWORD'] == e[prefix+'PASSWORD'] and se['POSTGRES_DB'] == e[prefix+'NAME'] and se['POSTGRES_USER'] == e[prefix+('USERNAME' if db == 'socle' else 'USER')], 'Configuration DB différente du dotenv')
    published = []
    for name, service in services.items():
        check(not any(k in service for k in ('build','privileged','network_mode','extends','volumes_from')), f'Option non autorisée : {name}')
        check(service.get('networks') and set(service['networks']) == {'wavy-preprod'}, f'Réseau inattendu : {name}')
        check(bool(service.get('healthcheck', {}).get('test')) and not service['healthcheck'].get('disable'), f'Healthcheck absent : {name}')
        for volume in service.get('volumes', []):
            if visible and name == 'wavy-erp-shell-preprod':
                target = volume.get('target')
                check(target in pwa_mounts and volume['type'] == 'bind'
                      and volume['source'] == str(ROOT/pwa_mounts[target])
                      and volume.get('read_only') is True and volume.get('bind', {}).get('create_host_path', False) is False,
                      'Montage PWA Shell non approuve')
            else:
                check(volume['type'] == 'volume' and volume['source'] in expected_volumes, f'Montage hors PREPROD : {name}')
        if service.get('ports'):
            published.append(name)
            check(len(service['ports']) == 1 and service['ports'][0]['host_ip'] == '127.0.0.1' and service['ports'][0]['target'] == 80 and str(service['ports'][0]['published']) == port, 'Publication autre que loopback HTTP ERP Shell')
    check(published == ['wavy-erp-shell-preprod'], 'ERP Shell doit être le seul port publié')
    for c in COMPONENTS:
        service = services['wavy-'+c+'-preprod']
        check(service['container_name'] == 'wavy-'+c+'-preprod', f'Conteneur inattendu : {c}')
        key = c.upper().replace('-', '_')
        check(service['image'] == v['WAVY_IMAGE_REGISTRY']+'/wavy-'+c+':'+v[key+'_VERSION']+'@'+d[key+'_DIGEST'], f'Image différente du manifeste : {c}')
        if c.endswith('-api') or c == 'gateway':
            se = service['environment']
            if c.endswith('-api'):
                for key, value in {'SPRING_JPA_HIBERNATE_DDL_AUTO': 'validate', 'SPRING_SQL_INIT_MODE': 'never', 'SPRING_FLYWAY_ENABLED': 'true', 'SPRING_FLYWAY_VALIDATE_ON_MIGRATE': 'true', 'SPRING_FLYWAY_CLEAN_DISABLED': 'true'}.items():
                    check(se.get(key) == value, f'Garde-fou DB absent : {c}/{key}')
            check(se.get('SERVER_SERVLET_SESSION_COOKIE_SECURE') == e['WAVY_COOKIE_SECURE'] and se.get('SERVER_SERVLET_SESSION_COOKIE_HTTP_ONLY') == 'true' and se.get('SERVER_SERVLET_SESSION_COOKIE_SAME_SITE') == 'Strict', f'Cookies non conformes : {c}')
            check(se.get('SPRINGDOC_API_DOCS_ENABLED') == 'false' and se.get('SPRINGDOC_SWAGGER_UI_ENABLED') == 'false', f'OpenAPI exposé : {c}')
            check(se.get('SPRING_PROFILES_ACTIVE') == 'preprod,secure', f'Profils incorrects : {c}')
            check(service.get('read_only') and 'no-new-privileges:true' in service.get('security_opt', []), f'Durcissement absent : {c}')
            check(se.get('WAVY_CORS_ALLOWED_ORIGIN_PATTERNS') == url, f'CORS incohérent : {c}')
    factures_env = services['wavy-factures-api-preprod']['environment']
    for key, value in ai.items():
        check(factures_env.get(key) == value, f'Paramètre IA non propagé : {key}')
    check(all(not (AI_DEFAULTS.keys() & service.get('environment', {}).keys())
              for name, service in services.items() if name != 'wavy-factures-api-preprod'),
          'Paramètres IA réservés à Factures')
    owners = [name for name, svc in services.items() if any(m['source'] == 'documents-preprod' for m in svc.get('volumes', []))]
    check(owners == (['wavy-contrats-api-preprod','wavy-factures-api-preprod'] if visible else ['wavy-contrats-api-preprod']), 'Volume documentaire hors isolation attendue')
    if visible:
        shell = services['wavy-erp-shell-preprod']
        check(len(shell.get('volumes', [])) == len(pwa_mounts), 'Montages PWA incomplets')
        for target, source in pwa_mounts.items():
            path = ROOT/source
            check(path.is_file() and not path.is_symlink(), 'Configuration PWA absente ou lien symbolique')
        check(json.loads((ROOT/pwa_mounts['/usr/share/nginx/html/pwa-integration.json']).read_text()) == {'enabled':True,'justificatifMaxBytes':10485760}, 'Politique PWA inattendue')
        check(shell['environment'].get('WAVY_PWA_PUBLIC_ORIGIN') == url, 'Origine PWA incoherente')
        mounts = services['wavy-factures-api-preprod'].get('volumes', [])
        check(len(mounts) == 1, 'Montage Factures inattendu')
        fm = mounts[0]
        check(fm.get('type') == 'volume' and fm.get('source') == 'documents-preprod'
              and fm.get('target') == '/app/justificatifs' and fm.get('read_only', False) is (not writes)
              and fm.get('volume', {}).get('subpath') == 'notes-frais'
              and fm.get('volume', {}).get('nocopy') is True, 'Stockage Notes : sous-repertoire prive et mode lecture/ecriture conformes requis')
        check(factures_env.get('WAVY_FACTURES_STOCKAGE_JUSTIFICATIFS') == '/app/justificatifs', 'Racine Notes incorrecte')
    mount = services['wavy-contrats-api-preprod']['volumes'][0]
    check(mount['target'] == '/app/data' and not mount.get('read_only'), 'Montage documentaire incorrect')
    check(services['wavy-contrats-api-preprod']['environment']['WAVY_CONTRATS_STOCKAGE_PIECES_JOINTES'] == '/app/data/contrats', 'Racine documentaire incorrecte')
    check(services['wavy-socle-api-preprod']['environment']['WAVY_BOOTSTRAP_ENABLED'] == e['WAVY_BOOTSTRAP_ENABLED'], 'Bootstrap non configurable')
    check(services['wavy-socle-api-preprod']['environment'].get(platform_admin_key) == platform_admin,
          f'{platform_admin_key} différent du dotenv ou du défaut false')
    check(all(platform_admin_key not in service.get('environment', {})
              for name, service in services.items() if name != 'wavy-socle-api-preprod'),
          f'{platform_admin_key} réservé au Socle')
    for key in bootstrap_names:
        check(services['wavy-socle-api-preprod']['environment'].get(key) == e.get(key, ''),
              f'Identité bootstrap différente du dotenv : {key}')
    for component in ('socle', 'tiers'):
        se = services[f'wavy-{component}-api-preprod']['environment']
        for key in ('WAVY_TIERS_SERVICE_USERNAME', 'WAVY_TIERS_SERVICE_PASSWORD'):
            check(se.get(key) == e[key], f'Credential interservice incohérent : {component}/{key}')
    endpoints = {'SOCLE': ('socle', 8080), 'TIERS': ('tiers', 8081),
                 'CONTRATS': ('contrats', 8082), 'FACTURES': ('factures', 8083),
                 'TRESORERIE': ('tresorerie', 8086)}
    dependencies = {
        'socle-api': {'WAVY_TIERS_API_URL': 'TIERS'},
        'tiers-api': {'WAVY_SOCLE_API_URL': 'SOCLE'},
        'contrats-api': {'WAVY_SOCLE_API_URL': 'SOCLE'},
        'factures-api': {'WAVY_SOCLE_API_URL': 'SOCLE', 'WAVY_TIERS_API_URL': 'TIERS',
                         'WAVY_CONTRATS_API_URL': 'CONTRATS'},
        'tresorerie-api': {'WAVY_SOCLE_API_URL': 'SOCLE', 'WAVY_TIERS_API_URL': 'TIERS',
                           'WAVY_FACTURES_API_URL': 'FACTURES'},
        'gateway': {'WAVY_ROUTES_SOCLE_URI': 'SOCLE', 'WAVY_TIERS_API_URI': 'TIERS',
                    'WAVY_CONTRATS_API_URI': 'CONTRATS', 'WAVY_FACTURES_API_URL': 'FACTURES',
                    'WAVY_TRESORERIE_API_URL': 'TRESORERIE'},
    }
    for source, targets in dependencies.items():
        se = services[f'wavy-{source}-preprod']['environment']
        for key, target in targets.items():
            name, target_port = endpoints[target]
            check(se.get(key) == f'http://wavy-{name}-api-preprod:{target_port}',
                  f'URL interservice incorrecte : {source}/{key}')
    print('OK Configuration PREPROD : 13 versions/digests, profils, secrets, CORS, isolation, Compose.')


if __name__ == '__main__':
    try:
        action = sys.argv[1]
        env_path = Path(sys.argv[2]).resolve()
        if action == 'validate':
            validate(env_path)
        elif action == 'pwa-storage':
            pwa_storage_check(env_path)
        elif action == 'value':
            print(dotenv(env_path).get(sys.argv[3], ''))
        elif action == 'compose':
            from preprod_operation import Operation
            compose_options = sys.argv[3:]
            read_only = compose_options in (['config'], ['config', '--quiet'], ['config', '--format', 'json'])
            read_only = read_only or (bool(compose_options) and compose_options[0] in ('ps', 'logs', 'images', 'version'))
            if not read_only:
                with Operation(ROOT) as operation:
                    cmd, clean = compose_args(env_path, sys.argv[3:])
                    clean['WAVY_PREPROD_LOCK_FD'] = str(operation.fd)
                    raise SystemExit(subprocess.run(cmd, env=clean, pass_fds=(operation.fd,)).returncode)
            cmd, clean = compose_args(env_path, sys.argv[3:])
            os.execvpe(cmd[0], cmd, clean)
        else:
            raise ValueError('Action inconnue')
    except subprocess.SubprocessError:
        print('ERREUR PREPROD : inspection PWA impossible, details bruts masques.', file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, OSError, IndexError) as exc:
        print('ERREUR PREPROD : '+str(exc), file=sys.stderr)
        sys.exit(1)
