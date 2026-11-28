# CI/CD GitHub Actions

Le workflow est dans `.github/workflows/docker-publish.yml`.

## Déclencheurs

- `push` sur `main` ;
- `push` d’un tag `v*` ;
- `pull_request`.

## Jobs

### `tests`

Sur chaque push et pull request :

- preflight `python scripts/preflight.py` ;

```bash
pip install -r requirements.txt
python -m unittest -v
```

La suite couvre le CLI upstream, l’API Flask, les tests de sécurité, la persistance, les sauvegardes, le planificateur et nLPD. Le fichier `LICENSE` doit être présent.

### `docker`

Après succès des tests :

- connexion à `ghcr.io` avec `GITHUB_TOKEN` ;
- metadata `latest`, semver, SHA et branche ;
- build multi-arch `linux/amd64,linux/arm64` sur `main`/tags ;
- build `linux/amd64` sans push sur pull request ;
- cache GitHub Actions `type=gha` ;
- provenance et SBOM ;
- signature keyless avec cosign (`id-token: write`).

Le workflow signe le digest de l’image après le push. La signature est stockée
dans le registre à côté de l’image.

Image :

```text
ghcr.io/lolo1580/f-ck_data_brokers_ui
```

## Utilisation de l’image publiée

```bash
docker login ghcr.io
docker compose pull
docker compose up -d
docker compose logs -f fdb-ui
```

Le package est public. S’il repasse en privé, `docker login ghcr.io` devient
obligatoire ; pour le rendre public : package GHCR → Package settings → Change
visibility.

## Vérifier la signature

```bash
cosign verify ghcr.io/lolo1580/f-ck_data_brokers_ui:latest \
  --certificate-identity-regexp '^https://github.com/lolo1580/f-ck_data_brokers_UI/.github/workflows/docker-publish.yml@refs/(heads/main|tags/v.*)$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

Le résultat doit contenir l’identité du workflow et l’émetteur OIDC GitHub.
Sans cosign installé :

```bash
docker run --rm ghcr.io/sigstore/cosign/cosign:latest verify \
  ghcr.io/lolo1580/f-ck_data_brokers_ui:latest \
  --certificate-identity-regexp '^https://github.com/lolo1580/f-ck_data_brokers_UI/.github/workflows/docker-publish.yml@refs/(heads/main|tags/v.*)$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

## Dépendances

`.github/dependabot.yml` ouvre chaque semaine des pull requests groupées pour
pip, les GitHub Actions et l’image Docker de base. Les mises à jour passent par
la CI et la protection de `main`.

## Secrets

Aucun secret SMTP n’est utilisé dans la CI. `FDB_SMTP_PASS` est uniquement une variable d’exécution locale/Docker, jamais un secret de build. Le token d’accès à l’UI est persistant (`/app/data/ui_token`) et affiché dans les logs du conteneur.

## Build local

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

Cette variante construit `fdb-ui:local` au lieu de tirer l’image GHCR.
