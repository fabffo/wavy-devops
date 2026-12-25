# Administration personnelle de Wavy PROD

**Projet de transfert à valider avant exécution.** Les exemples supposent un poste Linux personnel isolé et un compte serveur nommé `fabrice`. Aucun transfert de données avant signature du procès-verbal de reprise des accès. Les contrôles locaux complètent la séparation des accès. Ils ne protègent pas d’un administrateur qui détient encore root.

## 1. Préparer deux accès personnels

Utiliser un autre appareil administré exclusivement par Fabrice. Ni Codex, ni WSL du MSI, ni synchronisation OneDrive, ni agent partagé, ni outil de prise en main du poste de développement. Réserver à Fabrice les comptes de récupération de messagerie, Scaleway, OVH et GitHub avec MFA et codes hors ligne. Retirer les délégations, clés API, sessions cloud et clés de réinstallation inconnues. Vérifier la procédure réelle de secours Dedibox avec le support avant la coupure. Un simple changement du mot de passe root ne réactive pas SSH root.

Sur le poste personnel, créer une clé de sécurité FIDO2 avec PIN et présence physique. Conserver une deuxième clé indépendante de secours sous coffre, testée séparément. Si le matériel ne prend pas en charge Ed25519-SK, utiliser ECDSA-SK ou une clé Ed25519 chiffrée par phrase de passe personnelle.

```bash
umask 077
mkdir -p ~/.ssh
ssh-keygen -t ed25519-sk -O verify-required -f ~/.ssh/wavy_prod -C fabrice-prod
# Avec une deuxième clé physique
ssh-keygen -t ed25519-sk -O verify-required -f ~/.ssh/wavy_prod_secours -C fabrice-secours
```

Ne transmettre que les fichiers .pub. Valider l’empreinte hôte RSA via une console indépendante ou le support. Sur le poste personnel, comparer `ssh-keyscan -t rsa 46.16.128.5 2>/dev/null | ssh-keygen -lf -` à cette source. Enregistrer seulement la clé publique effectivement comparée dans ~/.ssh/known_hosts. Refuser toute divergence. Exemple dans ~/.ssh/config après transfert :

```
Host wavy-prod
    HostName 46.16.128.5
    User fabrice
    IdentityFile ~/.ssh/wavy_prod
    IdentitiesOnly yes
    IdentityAgent none
    ForwardAgent no
    ControlMaster no
    ControlPath none
    StrictHostKeyChecking yes
```

## 2. Vérifier avant toute révocation

Garder la session d’installation active. Depuis un accès administrateur de confiance, créer le compte avec `adduser --disabled-password --gecos "" fabrice`, sans groupe docker. Installer les deux clés publiques validées dans /home/fabrice/.ssh/authorized_keys (répertoire 0700, fichier 0600, propriétaire fabrice). Pour les clés FIDO, préfixer chaque ligne par `verify-required`. Configurer aussi le futur emplacement root avec `install -d -m755 /etc/ssh/wavy-keys` puis `install -o root -g root -m644 /home/fabrice/.ssh/authorized_keys /etc/ssh/wavy-keys/fabrice`. Ne pas y copier la clé temporaire.

Fabrice définit son propre mot de passe système hors de la session de Codex, avec une console de confiance ou un mot de passe initial à usage unique à remplacer immédiatement. Exécuter `visudo -cf prod/sudo-personal`, puis `install -m440 prod/sudo-personal /etc/sudoers.d/99-wavy-personal` et `visudo -c`. Vérifier `sudo -l -U fabrice` et exclure toute règle NOPASSWD. Vérifier que le pare-feu autorise l’adresse personnelle avant de retirer une ancienne règle.

Depuis deux sessions neuves, sans multiplexage, tester séparément chaque clé et `sudo -k id -u` avec saisie personnelle obligatoire et résultat 0. Pour la clé de secours utiliser `ssh -F /dev/null -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o IdentityAgent=none -i ~/.ssh/wavy_prod_secours fabrice@46.16.128.5`. Confirmer le secours hors bande, les codes MFA et une restauration isolée. **Si un test échoue, conserver l’accès temporaire et corriger.**

## 3. Coupure définitive par Fabrice après accord

1. Vérifier la révision, le contrôleur installé hors Git, les unités et les droits. Inventorier `who`, `loginctl list-sessions`, `getent passwd`, `getent group sudo docker lxd`, `sudo ss -lntup`, `systemctl list-timers --all`, les services, crontabs, VPN, tunnels, clés, sudoers et règles cloud-init. Vérifier indépendamment l’absence de runner, outil de télémaintenance, socket Docker réseau, webhook entrant, compte applicatif temporaire, accès SSH via certificat ou autre port. Conserver les comptes système nécessaires sans accès humain.
2. En root dans /opt/wavy-devops, enregistrer `printf '%s\n' fabrice > /etc/wavy/operator`, mode 0600. Vérifier l’absence du visa /etc/wavy/empty. Conserver une session personnelle ouverte. Sauvegarder la configuration SSH actuelle dans /root. Installer ensemble les deux modèles avec `cat prod/ssh.conf prod/ssh-personal.conf > /etc/ssh/sshd_config.d/00-wavy.conf`. Vérifier `sshd -t` et `sshd -T -C user=fabrice,host=wavy-erp-prod,addr=IP_PERSONNELLE` avec la vraie IP. Rechercher aussi les directives Match, Include et AllowUsers cumulées. Exiger exclusivement fabrice, les clés du fichier root, aucun mot de passe ni root, aucun agent transféré et seulement le tunnel local 127.0.0.1:443. Recharger avec `systemctl reload ssh` puis retester les deux accès personnels et sudo. En cas d’échec rétablir la configuration précédente depuis la session conservée.
3. Retirer du VPS, des métadonnées et des clés de déploiement Scaleway la clé temporaire d’empreinte SHA256:fPjY8YW5rVrkMPittWmP+GbkymRzzNzSpW9mnT6+qG0. Ne pas supprimer la clé locale utilisée en PREPROD. Retirer les anciens authorized_keys et délégations sudo des comptes d’installation identifiés, désactiver leur accès et leurs tâches. Terminer uniquement leurs sessions avec `loginctl terminate-session ID`. Retirer les accès au coffre, au stockage, au registre et aux consoles cloud depuis le développement. Fermer les anciens comptes humains après vérification des fichiers nécessaires. Ne jamais supprimer le compte système root.
4. Redémarrer en fenêtre de maintenance après test des deux accès et du secours. Ceci ferme aussi les tunnels et sessions root restés ouverts. En cas de doute sur l’intégrité après accès root temporaire, reconstruire le VPS depuis une image de confiance sous le seul contrôle de Fabrice avant tout secret définitif. Un audit seul ne garantit pas l’absence de persistance.
5. Depuis le poste personnel seulement, renouveler le mot de passe sudo, les clés hôte si elles ont été accessibles (revalider alors les empreintes hors bande), les jetons GHCR en lecture seule, clés Anthropic, SMTP, alertes, sessions, comptes de service, comptes administrateurs et secrets applicatifs. Invalider les sessions ERP. Ne pas saisir les nouveaux secrets dans une commande, un chat ou Git. Recréer les identifiants S3 sous contrôle personnel. Si une clé Restic a pu être lue, initialiser un dépôt distinct avec une nouvelle clé maîtresse, tester une sauvegarde et une restauration avant de retirer les anciens accès. Conserver les anciens lots protégés selon leur rétention. Changer seulement le mot de passe Restic ne suffit pas.
6. Sur cette première installation vide, privilégier la génération des secrets définitifs par Fabrice dès le départ. Pour une rotation PostgreSQL sur volumes existants, prévoir maintenance, lot vérifié et retour arrière. Changer chaque rôle applicatif et postgres par `\password` dans psql, répercuter dans application.env et vérifier la connexion. Le moteur bloque volontairement une divergence SQL avec active.json. N’actualiser les seules valeurs SQL du relevé actif sous contrôle root qu’après validation des cinq bases et de la procédure de rotation, puis recréer les services concernés par la livraison approuvée. Ne jamais effacer les volumes pour contourner ce verrou.
7. Vérifier les listes de clés par `sudo ssh-keygen -lf /etc/ssh/wavy-keys/fabrice`, les événements `sudo journalctl -u ssh -b`, le pare-feu, les comptes cloud, les groupes et les sessions. Depuis le développement, un essai unique avec l’ancienne clé, en mode BatchMode et contrôle strict de l’hôte, doit échouer. Un blocage réseau seul ne prouve pas la révocation de la clé. Vérifier également l’absence de droits via GitHub, API fournisseur, sauvegardes, navigateur et agent SSH. Consigner date, révision, empreintes publiques, refus, tests de secours et rotation. Fabrice décide ensuite séparément de la reprise métier.

## 4. Livraison personnelle

Le VPS conserve une copie Git autonome appartenant à root sous /opt/wavy-devops, sans remote, sans hook de déploiement ni processus de mise à jour Git. Aucun secret serveur dans GitHub. Les tâches systemd utilisent la copie locale approuvée. Protéger /etc/wavy, /var/lib/wavy, /usr/local/sbin/wavy-check-release et /etc/systemd/system. Le vérificateur et les unités ne sont jamais réinstallés automatiquement lors d’une livraison.

Sur le poste personnel, après validation PREPROD, examiner le diff complet depuis la révision installée, y compris scripts, vérificateur, unités, Compose, images, Dockerfiles des projets et maturité des migrations. Comparer les treize digests aux résultats indépendants de PREPROD et le digest PostgreSQL. Vérifier les droits de publication GHCR. Un digest fixe identifie le contenu sans certifier son innocuité. N’approuver aucune image contenant un accès de maintenance ou une sortie non autorisée. Garder hors du dépôt une copie des digests et de la révision complète retenue.

Exemple depuis la copie personnelle de Wavy DevOps, HEAD positionné sur la révision revue :

```bash
git rev-parse HEAD
git diff REVISION_PRECEDENTE HEAD
git show HEAD:versions/prod.digests
git bundle create ../wavy-prod.bundle HEAD
scp ../wavy-prod.bundle wavy-prod:~/wavy-prod.bundle
ssh wavy-prod
```

Sur le VPS, hors sauvegarde ou restauration, depuis le compte fabrice, utiliser `sudo -i` pour la seule mise à jour de la copie locale. Ne pas se placer sur une branche suivie. Copier la révision exacte depuis le relevé personnel, jamais depuis un message distant automatique. Exécuter chaque étape seulement si la précédente a réussi.

```bash
cd /opt/wavy-devops
git remote -v
git rev-parse HEAD
git bundle verify /home/fabrice/wavy-prod.bundle
git -c core.hooksPath=/dev/null fetch --no-tags /home/fabrice/wavy-prod.bundle HEAD
read -r -p "Révision complète personnellement approuvée ? " revision
test "$(git rev-parse FETCH_HEAD)" = "$revision" &&
git -c core.hooksPath=/dev/null checkout --detach "$revision" &&
printf '%s\n' "$revision" > /etc/wavy/approved-commit &&
/usr/local/sbin/wavy-check-release
exit
```

Ne jamais poursuivre après erreur. Restaurer la révision et le visa précédents si la préparation échoue, contrôler immédiatement les timers. Quitter le shell root. Depuis le compte personnel, utiliser la même commande de livraison dans une session sudo authentifiée :

```bash
cd /opt/wavy-devops
sudo -k /bin/bash -c '/usr/local/sbin/wavy-check-release && exec ./wavy install prod'
```

Confirmer la révision à l’écran. Le contrôle externe précède le chargement du moteur. GitHub seul ne change ni le dépôt serveur ni le visa. Seul Fabrice peut administrer le serveur et donc approuver la révision. Aucun compte de développement ne doit pouvoir se connecter avec son identité. Ne jamais lancer un script provenant d’une révision non approuvée, y compris bootstrap.sh.

## 5. Contrôles et maintenance

Depuis `ssh wavy-prod`, consulter les informations suivantes sans exporter les secrets :

```bash
cd /opt/wavy-devops
sudo /usr/local/sbin/wavy-check-release
sudo git rev-parse HEAD
sudo docker ps -a --filter label=com.docker.compose.project=wavy-prod --format '{{.Names}} {{.Status}} {{.Image}}'
sudo docker stats --no-stream
free -h
df -h /
timedatectl
sudo ufw status verbose
sudo docker logs --since 30m --tail 100 wavy-gateway-prod
sudo journalctl -u ssh -u caddy --since today
sudo systemctl list-timers 'wavy*'
sudo journalctl -u wavy@night -u wavy@restore-test -u wavy@monitor --since yesterday
sudo cat /var/lib/wavy/backup.json
```

Comparer les références actives au relevé approuvé et vérifier les 18 états healthy. Les bilans de livraison sont dans deployments. Ne pas imprimer active.json, application.env ou un inspect Docker complet. Pour les correctifs, vérifier d’abord la santé et la sauvegarde, puis `sudo apt update`, `apt list --upgradable`, `sudo apt upgrade`. Examiner les changements Docker et SSH avant confirmation. En cas de redémarrage nécessaire, vérifier le secours, planifier `sudo reboot`, puis refaire les contrôles ci-dessus.

## 6. Sauvegarde et restauration

La nuit reste autonome. Aucun accès entrant requis. Le webhook sortant doit appartenir à Fabrice et recevoir seulement le statut technique. Vérifier chaque mois la restauration isolée. Pour un contrôle ponctuel, `sudo systemctl start wavy@restore-test.service` puis `sudo journalctl -u wavy@restore-test -n 40`. La rotation conserve sept jours, la semaine et le mois civils précédents et le point protégé avant migration.

En environnement de secours isolé, charger les variables Restic depuis le coffre personnel. Choisir le point avec `restic snapshots --host wavy-prod`, examiner `restic ls ID` puis restaurer vers une cible privée vide avec `restic restore ID --verify --target /srv/secours`. Suivre [les étapes par document, base ou environnement](README.md#sauvegarde-et-reprise-sur-incident). Comparer les cinq bases et les documents avant toute bascule. Ne jamais restaurer directement sur les données actives.

En cas de perte de clé, utiliser la seconde clé physique, retirer la clé perdue puis en tester une nouvelle. En cas de perte des deux, utiliser exclusivement le canal de récupération prévalidé chez Dedibox. Si aucun accès système de secours n’est disponible, reconstruire sur serveur isolé depuis le coffre et les sauvegardes validées en préservant les disques d’origine. Ne jamais réinstaller à l’aveugle le serveur existant.
