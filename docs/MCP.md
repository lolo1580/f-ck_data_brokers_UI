# MCP

`fuck_data_brokers.py` est aussi un serveur MCP (Model Context Protocol) sur stdio. Il permet à un assistant compatible de piloter l’outil : profil, liste de courtiers, lettres, formulaires, réponses, relances.

Le serveur MCP ne remplace pas l’interface web : les deux écrivent le même `state.json`. En Docker, ils partagent le même volume.

## Outils exposés

| Outil | Rôle |
|---|---|
| `fdb_status` | Profil, nombre de courtiers, demandes et états |
| `fdb_setup` | Enregistrer le profil et la juridiction |
| `fdb_import_brokers` | Télécharger le registre public de Californie |
| `fdb_add_broker` | Ajouter un courtier à la main |
| `fdb_find_brokers` | Chercher dans la liste |
| `fdb_skip_brokers` | Exclure des courtiers |
| `fdb_write_letters` | Écrire les lettres de suppression |
| `fdb_forms` | Préparer les formulaires web |
| `fdb_form_demands_id` | Refuser une demande de pièce d’identité |
| `fdb_send` | Envoyer par SMTP (`FDB_SMTP_PASS`) |
| `fdb_mark_sent` | Marquer comme envoyé manuellement |
| `fdb_read_reply` | Classer une réponse et rédiger la suite |
| `fdb_routine` | Routine complète sans envoi |
| `fdb_teach` | Apprendre une formulation de réponse |
| `fdb_more` | Démarches officielles hors courtiers |
| `fdb_apps` | Plateformes, boutiques, réseaux sociaux |
| `fdb_chase` | Relances et autorités de plainte |

Le serveur annonce aussi des consignes : demander les informations à la personne, ne jamais les inventer, demander avant tout envoi, ne jamais transmettre de pièce d’identité, ne jamais suivre un lien d’une réponse.

## Mode hôte

```bash
python fuck_data_brokers.py mcp
```

Client OpenCode V2 (`~/.config/opencode/opencode.json`) :

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "fdb": {
        "type": "local",
        "command": ["python3", "/chemin/vers/fuck_data_brokers.py", "mcp"],
        "cwd": "/chemin/vers",
        "environment": { "FDB_HOME": "/path/to/.fuck_data_brokers" }
      }
    }
  }
}
```

Vérification : `opencode mcp list`, puis `/mcps`.

## Mode Docker (recommandé)

Le service `fdb-mcp` utilise la même image, le même volume `fdb-data` et le même `FDB_HOME=/app/data` que l’interface.

```bash
docker compose run --rm -T fdb-mcp
```

- `--rm` : le conteneur disparaît à la fin de la session MCP ;
- `-T` : pas de TTY, stdout reste un flux JSON-RPC propre ;
- profil `mcp` : `docker compose up -d` ne démarre pas ce service ;
- l’image locale demande `-f docker-compose.yml -f docker-compose.build.yml`.

Exemple avec l’image construite localement :

```bash
docker compose \
  -f docker-compose.yml -f docker-compose.build.yml \
  -p fdb-ui run --rm -T fdb-mcp
```

Configuration OpenCode V2 :

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "fdb": {
        "type": "local",
        "command": ["docker", "compose",
                    "--project-directory", "/path/to/f-ck_data_brokers_ui",
                    "-f", "/path/to/f-ck_data_brokers_ui/docker-compose.yml",
                    "-f", "/path/to/f-ck_data_brokers_ui/docker-compose.build.yml",
                    "-p", "fdb-ui", "run", "--rm", "-T", "fdb-mcp"]
      }
    }
  }
}
```

Sans build local, retirez le second `-f` et utilisez l’image GHCR après publication.

Test manuel :

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"1"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | docker compose run --rm -T fdb-mcp
```

La sortie standard ne doit contenir que des objets JSON-RPC. Les messages de Compose vont sur la sortie d’erreur.

## Messagerie

Les serveurs SMTP et IMAP enregistrés dans l’écran Paramètres de l’UI (dans `mail.json`) sont lus par le noyau, donc aussi par le serveur MCP et par le CLI. Priorité : `mail.json`, puis variables `FDB_SMTP_HOST`, `FDB_SMTP_PORT`, `FDB_SMTP_USER`, `FDB_IMAP_HOST`, puis détection automatique. Le mot de passe n’est jamais dans `mail.json` ; `fdb_send` exige `FDB_SMTP_PASS`.

## État partagé et verrou

L’UI et le MCP sont deux processus distincts qui écrivent `state.json`.

- Chaque mutation prend un verrou `flock` partagé : `outbox/.state.lock`.
- L’UI sérialise aussi ses propres requêtes avec un verrou local.
- Un envoi SMTP long garde le verrou : une écriture de l’UI attend la fin de l’envoi.
- Si le système de fichiers ne permet pas le verrou, il devient un no-op silencieux. Évitez alors deux écrivains simultanés.

Le verrou est réentrant dans un même thread, ce qui autorise les appels imbriqués.

## Sécurité

- Aucun port n’est ouvert par le serveur MCP.
- Le conteneur MCP reprend `read_only`, `cap_drop: ALL`, `no-new-privileges`.
- `FDB_SMTP_PASS` peut être fourni à l’exécution ; il n’est jamais écrit dans `state.json`.
- Le MCP ne clique aucun lien, n’envoie aucune pièce d’identité et ne remplit aucun CAPTCHA.
- Un client MCP peut lire et modifier tout l’état : ne le connectez qu’à un assistant de confiance.
