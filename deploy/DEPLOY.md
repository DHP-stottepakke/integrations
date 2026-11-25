# Deployment

All integrations run on one VM in a single Gunicorn process on
port 80. The systemd unit is [`integrations`](integrations.service), running as `www-data`.
[`services/gateway.py`](../services/gateway.py) routes by path: `/rek/*` goes to
rek-search and everything else to policy-search.

The [CD workflow](../.github/workflows/deploy.yml) rsyncs `services/` to
`/opt/integrations/services/` and `deploy/` to `/opt/integrations/deploy/`, then
restarts `integrations`. It runs on every push to `main` that touches those folders,
or manually from the Actions tab.

This guide is the **one-time server setup**.

## 1. GitHub secrets and deploy key

Generate an SSH key pair for CI only, without a passphrase:

```sh
ssh-keygen -t ed25519 -f deploy_key -C "github-actions-deploy" -N ""
```

Settings → Secrets and variables → Actions → *New repository secret*:

| Secret           | Value                                                      |
| ---------------- | ---------------------------------------------------------- |
| `DEPLOY_HOST`    | `IP`                                            |
| `DEPLOY_USER`    | `deploy_user`                                                   |
| `DEPLOY_SSH_KEY` | contents of `deploy_key` (full file, incl. header/footer)  |

`deploy_key.pub` goes on the server in step 2. Delete both local copies afterwards.

## 2. Deploy user and directories (on the server)

```sh
sudo adduser --disabled-password --gecos "" deploy
sudo install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
echo "<contents of deploy_key.pub>" | sudo tee -a /home/deploy/.ssh/authorized_keys
sudo chmod 600 /home/deploy/.ssh/authorized_keys
sudo chown deploy:deploy /home/deploy/.ssh/authorized_keys

# Targets, owned by deploy so rsync can write.
sudo install -d -o deploy -g deploy /opt/integrations /opt/integrations/services /opt/integrations/deploy
```

Synced files keep their default modes (`644`/`755`), so `www-data` can read them.

## 3. Passwordless restart (narrow sudoers grant)

The deploy user may restart the service and nothing else:

```sh
command -v systemctl   # adjust the path below if it is not /usr/bin/systemctl
echo 'deploy ALL=(root) NOPASSWD: /usr/bin/systemctl restart integrations' \
  | sudo tee /etc/sudoers.d/deploy
sudo chmod 440 /etc/sudoers.d/deploy
sudo visudo -c
```

## 4. First deploy and Python dependencies

Run the **Deploy** workflow once from the Actions tab. It syncs the files, and its
restart step fails because the unit is not installed yet; that's expected. Then install
the dependencies: Flask and gunicorn, since rek-search is stdlib-only.

```sh
sudo pip install -r /opt/integrations/services/policy-search/requirements.txt \
                 -r /opt/integrations/services/rek-search/requirements.txt
```

CD syncs `requirements.txt` but does **not** install it, so deploys need no broad sudo.
Re-run this command whenever a `requirements.txt` changes. The unit calls
`/usr/bin/gunicorn`, so make sure that path exists or change `ExecStart`.

## 5. Optional settings (server-only)

Nothing is required. To override defaults, create `/opt/integrations/.env`. CD never
syncs or deletes this file.

```sh
sudo -u deploy tee /opt/integrations/.env >/dev/null <<'EOF'
# policy-search data file; relative paths resolve against services/policy-search/
DATA_FILE=policies.json
EOF
sudo chmod 640 /opt/integrations/.env
```

## 6. Install and start the unit

```sh
sudo nano /opt/integrations/deploy/integrations.service   # fill in IP / PROXYIP
sudo cp /opt/integrations/deploy/integrations.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now integrations
journalctl -u integrations -f
```

When the unit file changes in git, repeat the `cp` and `daemon-reload`, because CD
only syncs the unit file and doesn't reinstall it.

> **Migrating from the old `policy-search` unit:** run
> `sudo systemctl disable --now policy-search` before step 6 (it holds port 80), then
> remove `/etc/systemd/system/policy-search.service`.

## 7. Verify

```sh
curl http://IP/health                  # policy-search: {"status":"ok","data_loaded":true}
curl 'http://IP/rek/search?q=HIPEC'    # rek-search: 4 hits
```

rek-search needs outbound HTTPS to `soknad.rekportalen.no`. If an HTTPS reverse
proxy fronts the VM, forward all paths (including `/rek/`) unchanged to port 80, and
allow at least 120 s read timeout for slow REK searches.
