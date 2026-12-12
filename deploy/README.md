# Deploying on the Pi

The test deploy as of 2026-12-12 (#11 is still open for the full one: a separate `cinema`
user, the kiosk display, `install.sh`).

| What | Where | Owner |
|---|---|---|
| Code + venv (cinemad and cinema-mcp) | `/opt/pi-cinema`, a checkout pinned to a commit | root, nothing group/world-writable. The hearth session manages it: the gateway runs `cinema-mcp` from here as `openclaw` |
| Control socket | `/run/pi-cinema/control.sock`, dir from `/etc/tmpfiles.d/pi-cinema.conf` (2750, group `pi-cinema`) | hearth set it up |
| mpv's IPC socket | `/run/user/1000/pi-cinema-mpv/mpv.sock` (0700 dir, made by the unit) | the desktop user |
| Config | `~/.config/pi-cinema/{config.toml,addons.toml}` (addons.toml 0600, it's a secret) | the desktop user |
| Service | `~/.config/systemd/user/pi-cinema.service` (this repo's `deploy/systemd/`) | the desktop user |

## Install or update the unit

```sh
mkdir -p ~/.config/systemd/user
cp deploy/systemd/pi-cinema.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now pi-cinema
loginctl enable-linger "$USER"   # already on for the Pi's user; starts it at boot
```

The user's systemd must be in group `pi-cinema` to chgrp the socket. After adding the user
to the group, reboot, or restart `user@<uid>.service`.

## Move to a new commit

`/opt/pi-cinema` is root-owned; ask the hearth session (it pins it and may reload the
gateway), or:

```sh
sudo git -C /opt/pi-cinema fetch && sudo git -C /opt/pi-cinema checkout --detach <commit>
sudo sh -c 'cd /opt/pi-cinema && uv sync --locked --no-dev --python /usr/bin/python3'
systemctl --user restart pi-cinema
```

## Look at it

```sh
systemctl --user status pi-cinema
journalctl --user -u pi-cinema -f
```

Never stop it with `pkill -f cinemad` over ssh: the pattern matches the ssh command's own
shell.
