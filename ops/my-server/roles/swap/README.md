# swap

A swap file on the host, plus a low `vm.swappiness`. Host bootstrap, not
app-specific: applied by `setup.yml`'s "Provision swap" play.

The VPS had no swap at all. On 2026-12-20 the production API grew until
RAM was full: the kernel evicted every program's code pages, the whole
host froze for ~9 minutes (every site timed out, SSH included) before the
global OOM killer stepped in. Swap gives the kernel somewhere to put cold
anonymous pages under pressure, so a spike slows the host down instead of
freezing it. It is a cushion, not the fix: each FastAPI service also has
its own `MemoryMax=` (`fastapi_backend_memory_max`), and the request that
caused the spike was fixed in `barrins_api` itself. See
`docs/content/ops/incidents/2026-12-20-api-oom-staples.md`.

## What it does

1. Allocates `swap_path` with `fallocate`, mode `0600`, and `mkswap`s it,
   in one step skipped once the file exists. If that step fails midway,
   delete the file before re-running.
2. `swapon` it unless `swapon --show` already lists it.
3. Adds it to `/etc/fstab` so it survives a reboot.
4. Writes `vm.swappiness` to `/etc/sysctl.d/99-swap.conf` and applies it.

Idempotent: a second run reports no change.

## Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `swap_path` | no | `/swapfile` | Swap file location. |
| `swap_size` | no | `2G` | `fallocate -l` size. Only used when the file is created: changing it later does not resize an existing swap file (`swapoff`, delete the file, re-run). |
| `swap_swappiness` | no | `10` | `vm.swappiness`. |

## Running it

```bash
# from ops/my-server, only this play (setup.yml's other plays run a full
# apt upgrade -- not what you want on a live host just for swap)
ansible-playbook setup.yml --tags swap
```

## Validation

```bash
swapon --show        # /swapfile  file  2G ...
sysctl vm.swappiness # vm.swappiness = 10
grep swapfile /etc/fstab
```

## Rollback

```bash
sudo swapoff /swapfile
sudo sed -i '\#^/swapfile #d' /etc/fstab
sudo rm /etc/sysctl.d/99-swap.conf /swapfile
sudo sysctl vm.swappiness=60
```
