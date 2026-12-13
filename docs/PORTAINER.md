# Running on a Docker host managed by Portainer (port 9191)

The app listens on port 8080 inside the container. Both options below publish it on port **9191** of the Docker host.

## Option 0: from the single download file (easiest)

The download `dpa-0.5.0-docker.tar.gz` is a ready-built Docker image. It also contains the complete source code under
`/app/source`.

1. In Portainer go to **Images > Import**, upload `dpa-0.5.0-docker.tar.gz`, and select **Upload**. This creates the image
   `dpa:0.5.0`. Without Portainer, run `docker load -i dpa-0.5.0-docker.tar.gz` on the host instead.
2. Go to **Stacks > Add stack > Web editor**, name it `dpa`, paste the stack below, and select **Deploy the stack**.
3. Open `http://<docker-host>:9191` and create the administrator account.

```yaml
services:
  dpa:
    image: dpa:0.5.0
    container_name: dpa
    restart: unless-stopped
    ports: ["9191:8080"]
    volumes: ["dpa_data:/data"]
    extra_hosts: ["host.docker.internal:host-gateway"]
volumes:
  dpa_data:
```

To get the source code out of the image:
`docker run --rm dpa:0.5.0 tar -C /app/source -czf - . > dpa-source.tgz`

## Updating to a new version (e.g. 0.4.0 → 0.5.0)

All data lives in the `dpa_data` volume, so an update only swaps the image.

1. **Images → Build a new image**: name `dpa:0.5.0`, **Upload** tab, choose `casefox-dpa-0.5.0-portainer.tar.gz`, then
   **Build the image**. Or use **Images → Import** with the ready-built image file, if you have one.
2. **Stacks → dpa → Editor**: change `image: dpa:0.4.0` to `image: dpa:0.5.0`, then select **Update the stack**.
   Leave **Re-pull image and redeploy** off: the image only exists on this host, not in a registry, and with that option on
   Portainer tries to pull it and fails with `unable to get image 'dpa:0.4.0:latest' … invalid reference format`.
3. Open the app and check **Settings → About**, which should now show v0.5.0. The database upgrades itself on first start.
4. Optional: in **Images**, remove the old `dpa:0.4.0` image once you're happy with the update.

Coming from 0.3.0 or earlier, the first start upgrades the app's database (0.4.0 added tables for alerts, releases, locks
and more); older versions are not tested on an upgraded database. 0.5.0 makes no database changes. To be able to go back, back up the `dpa_data` volume before updating; restore that backup together with the old tag.

## Option A: let Portainer build from a Git repository

1. Push this project to a Git repository that Portainer can reach (GitHub, GitLab, Gitea, Azure DevOps...).
2. In Portainer go to **Stacks > Add stack**, name it `dpa`, and choose **Repository**.
3. Fill in the repository URL and branch, plus credentials if the repository is private. Set **Compose path** to
   `docker-compose.yml`.
4. Optional: under **Environment variables**, add:
   - `DPA_PORT` = `9191` (the default)
   - `APP_SECRET_KEY` (see below)
   - `OPENAI_API_KEY`: AI keys can also be entered later in the app.
5. Select **Deploy the stack**. Portainer builds the image and starts the container.
6. Open `http://<docker-host>:9191` and create the administrator account.

To upgrade, push the new version to the repository, then select **Pull and redeploy** on the stack (or turn on GitOps
automatic updates).

## Option B: build the image on the Docker host, then paste the stack

1. Copy the project folder to the Docker host and build the image there:
   ```sh
   docker build -t dpa:0.5.0 .
   ```
   To use a private registry instead, build and push the image to it, then change `image:` in the stack file.
2. In Portainer go to **Stacks > Add stack > Web editor**, name it `dpa`, and paste the contents of
   [`portainer-stack.yml`](../portainer-stack.yml).
3. Select **Deploy the stack**, then open `http://<docker-host>:9191`.

To upgrade, build the new image with a new tag, change the tag in the stack, and select **Update the stack**. The data volume
is kept.

## Notes

- **Data**: everything is in the `dpa_data` volume (Portainer: **Volumes > dpa_dpa_data**). Don't remove the volume when you
  remove the stack.
- **Encryption key**: if `APP_SECRET_KEY` is empty, a key is generated on first start and stored in the volume. That is fine as
  long as you back up the volume. If you set the key yourself, never change it afterwards.
- **Firewall**: allow inbound TCP 9191 on the Docker host, ideally only from your admin network or VPN. For access from the
  internet, put the app behind an HTTPS reverse proxy (Nginx Proxy Manager, Traefik, Caddy).
- **Databases on the same host**: use `host.docker.internal` as the host name. The stack maps it to the host's gateway.
- **Forgotten password**: open **Containers > dpa > Console**, connect with `/bin/sh`, and run
  `python -m app.reset_password admin`.
- **Logs**: **Containers > dpa > Logs**.
