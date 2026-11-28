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
- provenance et SBOM.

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

Si le package est privé, le login est obligatoire. Pour le rendre public : package GHCR → Package settings → Change visibility.

## Secrets

Aucun secret SMTP n’est utilisé dans la CI. `FDB_SMTP_PASS` est uniquement une variable d’exécution locale/Docker, jamais un secret de build. Le token d’accès à l’UI est généré au démarrage et affiché dans les logs du conteneur.

## Build local

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

Cette variante construit `fdb-ui:local` au lieu de tirer l’image GHCR.
