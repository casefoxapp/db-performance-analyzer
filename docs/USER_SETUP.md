# Database Performance Analyzer: installation and use

## Requirements

- A 64-bit Linux server with Docker Engine and the Compose plugin, or Windows/macOS with Docker Desktop.
- At least 2 CPU cores and 2 GB of RAM for up to about 20 monitored servers.
- Network access from the container to each database.
- A read-only monitoring account on each database (see [MONITORING_SETUP.md](MONITORING_SETUP.md)).

## Install

Copy or clone the project folder to the machine, then run:

- **Linux / macOS:** `sh install.sh`
- **Windows:** `powershell -ExecutionPolicy Bypass -File install.ps1`
- **Portainer:** see [PORTAINER.md](PORTAINER.md)

The script builds the image, starts the container and waits until it is ready. Open `http://<host>:9191`; the first visitor
creates the administrator account. To change the port, edit `DPA_PORT` in `.env` and run the script again.

Useful commands:

```sh
docker compose logs -f dpa       # application logs
docker compose down              # stop (data is kept)
docker compose up -d             # start again
sh install.sh                    # upgrade after copying a new version over the folder
docker compose exec dpa python -m app.reset_password admin   # forgotten password
```

For access from outside your network, put the app behind HTTPS (a reverse proxy such as Caddy, Traefik or Nginx) and restrict
access with a firewall.

## First steps

1. **Add a server.** Enter the connection details, then select **Test connection and permissions**. Fix anything marked as
   failed, then save. Collection starts immediately and repeats every minute; you can change the interval per server.
2. **Health** shows current values, charts for each metric, open issues, and query regressions.
3. **Queries** lists the query patterns that used the most time in the chosen window. Click a query to see its history and
   execution plan, or to have AI explain it.
4. **Index Advisor** runs automatically once a day; you can also select **Analyze** at any time. Each suggestion shows:
   - its share of total query time and its impact
   - the planner check
   - the `CREATE INDEX` statement and its rollback
   - the queries it helps

   Below the suggestions are existing indexes worth reviewing, and other findings such as tables without a primary key,
   foreign keys without an index, or functions that prevent index use.
5. **AI Assistant** (after adding a key under **Settings > AI**) runs a health diagnosis and answers questions about the server.

## Applying suggestions safely

- Read the reasons and the planner check. Suggestions marked "planner would not use it" need a second look.
- Create indexes in a quiet period. The generated DDL is online: `CONCURRENTLY` on PostgreSQL, `ALGORITHM=INPLACE, LOCK=NONE`
  on MySQL. It still adds I/O load while it runs.
- After creating an index, watch that query's mean time on the **Queries** tab.
- Before dropping an index, test with `ALTER TABLE ... ALTER INDEX ... INVISIBLE` on MySQL. On PostgreSQL, check every replica
  and any infrequent jobs first.

## Data, privacy and backups

- All data lives in the `dpa_data` volume. Back it up regularly, for example with
  `docker run --rm -v dpa_dpa_data:/d -v $PWD:/b alpine tar czf /b/dpa-backup.tgz -C /d .`
- Saved database passwords and AI keys are encrypted with the key in `secret.key` (inside the volume) or with `APP_SECRET_KEY`.
- Query text and imported logs can contain sensitive data. Only normalized query text is sent to AI, and only when you allow it.
  Imported logs and sample statements never leave the app.
