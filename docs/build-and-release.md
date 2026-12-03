# Build and release

## Everyday commands

```sh
make test          # unit tests (python3 -m unittest), no hardware needed
make docker-deb    # build dist/openmediavault-qnap_<version>_all.deb in debian:trixie
make docker-drivers   # build dist/qnap8528-dkms_*.deb, dist/qm2mod-dkms_*.deb
make deb           # same, on a Debian 13 host with debhelper installed
make deploy NAS=root@NAS_HOST   # copy dist/*.deb to a NAS and install it (tools/nas-deploy.sh)
```

Extra checks before committing. CI (`.github/workflows/ci.yml`) runs all of
these in `debian:trixie` on every push and pull request, plus shell syntax,
the build and lintian (`--fail-on error`; the two known warnings are
`no-manual-page` and `uses-implicit-await-trigger`), and uploads the .deb as
a workflow artifact:

```sh
docker run --rm -v "$PWD":/r:ro php:8.2-cli php -l /r/usr/share/openmediavault/engined/rpc/qnap.inc
python3 -c "import json; [json.load(open(f'usr/share/openmediavault/datamodels/{f}')) for f in ('conf.service.qnap.json','rpc.qnap.json')]"
# YAML: every file under usr/share/openmediavault/workbench must parse
```

When a test command is piped (e.g. `| tail`), use `set -o pipefail`, or a
failing `make test` will not stop the build.

## Versions

- Native package, version `8.0.N`: major = OMV major (omv-extras style).
  The plugin targets OMV 8 only; 7.0.x were pre-releases. OMV 7 support
  would be a separate 7.x release line with its own testing.
- **Versions must be PEP 440 compatible: digits and dots only.**
  `omv-confdbadm migrate` parses the previous version and every migration
  file name with Python `packaging.version`; `7.0~alpha2` failed every
  upgrade with "No valid version". `TestPackaging` in `tests/test_qnapd.py`
  enforces this.
- Bump the version (new `debian/changelog` entry) whenever a release adds
  config fields, and add a migration for them.

## Config migrations

`usr/share/openmediavault/confdb/migrations.d/conf.service.qnap_<version>.sh`
runs on upgrade when `<version>` is newer than the installed one. Add keys
idempotently:

```sh
xpath="/config/services/qnap"
if ! omv_config_exists "${xpath}/newfield"; then
	omv_config_add_key "${xpath}" "newfield" "1"
fi
```

Booleans are stored as `1`/`0`. Fresh installs get defaults from the
datamodel via `confdb/create.d/conf.service.qnap.sh` instead.

## postinst / postrm (verified on OMV 8.5)

- postinst `configure`: trigger `update-workbench`, `omv-confdbadm create`,
  `migrate` with `${2%%~*}` (old versions may carry a `~`), deploy salt
  states `qnap` and `collectd`, draw placeholder graphs.
- **`dh_installsystemd --no-start` does not run `daemon-reload`.** The
  postinst reloads systemd itself, after `#DEBHELPER#`, before
  `try-restart qnapd` on upgrade; otherwise the restart uses the old unit.
- Salt (not dpkg) enables and starts `qnapd`.
- The postinst `touch`es the plugin's salt files first: salt only re-reads
  states whose mtime changed, and dpkg stamps files with the changelog
  date, so rebuilding the same version would otherwise keep a stale state.
- prerm `remove`/`deconfigure`: stop `qnapd` (its ExecStopPost failsafe
  sets full speed), run `qnapd release` to hand the fan groups back to
  the EC's automatic mode (`pwmN_enable` = 2, qnap8528 1.28+; older
  drivers leave full speed) and QM2 fans to their cards, then disable the
  unit. `--no-start` means debhelper adds no stop of its own: up to 8.0.16
  `apt remove` left qnapd running from the deleted binary until reboot.
- postrm `remove`: drop the collectd config and restart collectd. `purge`:
  config node, `/etc/qnapd`, RRD data, graph images, module-load and grub
  files (+ `update-grub`).

## Packaging layout

`Architecture: all`; `debian/install` copies `etc/`, `srv/` and `usr/`;
`debian/openmediavault-qnap.qnapd.service` is the unit (installed to
`/usr/lib/systemd/system` on Trixie). `Build-Depends: debhelper-compat
(= 13)`: stock Trixie's debhelper (13.24) provides up to 13; compat 14,
which some OMV 8 plugins use, needs debhelper from trixie-backports and
brings nothing for an `Architecture: all` package. Keep `__pycache__` out of
`usr/` (tests set `sys.dont_write_bytecode`).

## Releasing

1. Changelog entry, version bump, migration if needed.
2. `make test`, the extra checks, `make docker-deb`.
3. Deploy to a test NAS and run the relevant parts of
   [testing/hardware-testing.md](testing/hardware-testing.md).
4. Tick the items in PLAN.md, commit, push, then
   `git tag v<version> && git push origin v<version>`. CI checks the tag
   matches `debian/changelog`, builds, and publishes the GitHub release
   with the .deb and the driver packages (`qnap8528-dkms`, `qm2mod-dkms`,
   from `drivers/`; see [dependencies.md](dependencies.md)); the notes are
   the changelog entry plus the driver versions. The release job then
   starts the Pages workflow on `main`, which rebuilds the apt repository
   from the new release. Check that
   `https://nader-eloshaiker.github.io/omv-qnap-plugin/apt/Packages` lists
   the new version a few minutes later.

`debian/changelog` is the single source of the version (migrations are
named after it when the feature is written), so releases are tag-driven
rather than generated from commit messages.

Commit messages: imperative subject, a body explaining why; no tool
attribution trailers.

## Install script and apt repository

GitHub Pages (`.github/workflows/pages.yml`, source: GitHub Actions)
publishes three things under <https://nader-eloshaiker.github.io/omv-qnap-plugin/>:

- the website, built by Jekyll from `docs/` exactly as the old "deploy
  from /docs" setting did;
- `install`, the one-command installer (`docs/install`), run as
  `wget -O - …/install | bash`. The qnap8528 driver is the hardware
  gate, so the plugin can't end up on a machine it doesn't support:
  1. checks root, amd64 and OMV 8; a non-QNAP-looking BIOS (QNAP leaves
     most DMI fields as "Default string", so `bios_version` like
     `Q04WAR09` is the hint) only prints a warning;
  2. if the installed plugin doesn't ship the repository yet, copies the
     package's own `omv-qnap.sources` and key (published next to the
     repository) to the paths the package uses, so apt never sees two
     entries with different keys (apt refuses that, and OMV's dpkg
     trigger would fail mid-install);
  3. installs the kernel headers (same choice as `header_packages()` in
     qnapd) and `qnap8528-dkms`/`qm2mod-dkms` from the repository, noting
     which were not installed before; checks with `modinfo` that the
     module was built for the running kernel;
  4. stops qnapd, `modprobe -r qm2mod qnap8528`, plain `modprobe
     qnap8528` and requires a hwmon device named `qnap8528`. A plain load
     is safe on any PC: the driver checks the SuperIO chip ID (0x8528)
     and matches the model from the EC's VPD, and refuses otherwise.
     Skipped when the driver was already running and the driver
     packages didn't change, so reruns don't touch the fans;
  5. on failure: unloads the modules, purges only the packages this run
     added, removes the repository files if no package owns them,
     restarts qnapd if it was running and exits non-zero with "nothing
     was added to OpenMediaVault";
  6. installs `openmediavault-qnap` with `--force-confold`, sets
     `enable`, `loadmodule`, `loadqm2` (and `skiphwcheck`) only where
     they differ, and runs `omv-salt deploy run qnap`.

  `--skip-hw-check` is an explicit opt-in for ENE-controller models
  (TS-464, TR-464, Qu-X05 and others), never automatic: on a non-QNAP PC
  it would make the driver poke EC ports 0x68/0x6c on unknown hardware.
  A stored `skiphwcheck=true` counts as the opt-in on reruns. (The Set up
  drivers button still falls back to `skip_hw_check=true` by itself; it
  runs only once the plugin is installed.) `--yes` is accepted and
  ignored.

  After a *new* install (the plugin wasn't installed before the run) it
  sends one hit to GoatCounter, `omv-qnap-plugin.goatcounter.com/count?p=install&e=true`,
  so the dashboard's `install` event counts installs. The User-Agent is
  `openmediavault-qnap-install/<version> (OpenMediaVault <major>)`: it
  needs a space and a slash and must not look like `Wget/`, or
  GoatCounter's bot filter drops the hit. Reruns, updates, refusals and
  `--no-count` send nothing; a failed hit never fails the install. The
  script header, README, site and QTS guide say so. CI runs `bash -n`
  and shellcheck on it;
- `apt/`, a flat, signed apt repository with the `.deb` files of the
  latest GitHub release, built with
  `apt-ftparchive` and signed (`InRelease`, `Release.gpg`) with the key in
  the `APT_SIGNING_KEY` Actions secret.

The plugin installs `etc/apt/sources.list.d/omv-qnap.sources` (a
conffile) and the public key `usr/share/keyrings/omv-qnap.asc`, so every
install, by script or by upload, gets updates in Update Management. It
also installs `etc/apt/preferences.d/omv-qnap.pref`, which pins the
repository (Release `Origin: openmediavault-qnap`) to the plugin and its
two driver packages (priority 500) and every other package to -1: a
compromised repository or key cannot replace Debian or OMV packages
(checked with a fake repository offering `bash 99.0`). OMV's
apt salt state only removes files it names itself, so the source file
survives `omv-salt deploy run apt`. Don't name it `openmediavault-*`.

Pages runs on pushes to `main` that touch `docs/`, the key, the source
file or the workflow, on demand (`gh workflow run pages.yml --ref main`),
and after each release: a release made with the workflow token triggers
no other workflow, so the release job starts it with `gh workflow run`.

The workflow never downloads the release assets, so their download
counts (the only install count for web uploads) only count people. After
a release it takes the packages from the release run's
`openmediavault-qnap-deb` artifact (the release job passes
`-f release_run=<run id>`); on other runs it copies them from the live
`apt/` when its file names match the latest release's assets. Only if
the live site is behind and no run ID was given does it fall back to
`gh release download`. Whichever way the files came, they are signed
only if they match the SHA-256 GitHub recorded for each release asset
(`digest` in `gh release view --json assets`): a pull request's build
has the same file names, so a mistyped `release_run` would otherwise get
it signed. The signing key (`APT_SIGNING_KEY`) is a secret of the
`apt-signing` environment, which only `main` may use; the build job
runs in it. Before this (8.0.11) each Pages run added one
download to every asset.
Always deploy from `main`: for 8.0.11 a deployment from the tag reported
success but GitHub Pages kept serving the previous one.

**Signing key**: ed25519, fingerprint
`9D86 7FB1 E064 1C86 78E1  5D2D ECD0 FBAF F87B 4AA9`, no expiry. The
private key is only in the `APT_SIGNING_KEY` secret and in the
maintainer's offline backup. Losing it means a new key, and every
install would have to replace `/usr/share/keyrings/omv-qnap.asc` by hand
before it sees another update, so keep the backup.

