# openmediavault-qnap: QNAP fan control, LEDs and buttons for OpenMediaVault

**[🌐 Project website](https://nader-eloshaiker.github.io/omv-qnap-plugin/)** ·
[⬇️ Download](https://github.com/nader-eloshaiker/omv-qnap-plugin/releases/latest) ·
[📖 Moving from QTS to OMV](docs/guide/qts-to-omv.md) ·
[💬 Forum thread](https://forum.openmediavault.org/index.php?thread/59641-openmediavault-qnap-fan-control-leds-and-hardware-settings-for-qnap-nas-omv-8-te/)

**Leaving QNAP QTS? This free plugin makes your QNAP NAS hardware work
properly in [OpenMediaVault](https://www.openmediavault.org/) (OMV).**

When you replace QTS with a normal Linux NAS system such as
OpenMediaVault, the QNAP hardware doesn't know what to do. The fans
often run at full speed and are loud, or never speed up at all. The
status and disk lights stay off or show the wrong thing, and the front
buttons do nothing.

This plugin fixes that from inside the OpenMediaVault web interface, with
no command line needed:

- ✅ **Quiet, automatic fan control** like QTS Smart Fan (Quiet, Normal,
  Performance or your own curve), based on CPU, system, hard disk and
  NVMe temperatures.
- ✅ **Working LEDs**: status light, disk bay lights, locate a disk, front
  panel brightness.
- ✅ **Buttons and beeps**: USB Copy and Reset buttons, QTS-style beeps.
- ✅ **Temperature graphs, dashboard gauges and email alerts.**
- ✅ **QM2 expansion cards** (M.2 NVMe) with their own fan and slot lights.

It is free and open source (GPL), built on the open source
[qnap8528](https://github.com/0xGiddi/qnap8528) and
[qnap-qm2](https://github.com/0xGiddi/qnap-qm2) drivers. It never uses
QNAP's own software. If anything goes wrong, the fans go to full speed so
your NAS stays cool.

> **Status: feature complete (8.0.8).** Every feature below is verified on
> the reference **TS-253D** with a QM2-2P-244A-A1 card (OMV 8.5). The
> qnap8528 driver supports many more QNAP models (TS-x51, TS-x53, TS-x64,
> TS-x73A, TVS and others), so they should work, but they have not been
> tested with this plugin yet: see [docs/hardware/models.md](docs/hardware/models.md)
> and please send a [model test report](docs/testing/model-testing.md).

## Quick start

Already running OpenMediaVault 8 on your QNAP? Log in to it as root
(at its keyboard, or with `ssh root@NAS_ADDRESS`) and run one command:

```sh
wget -O - https://nader-eloshaiker.github.io/omv-qnap-plugin/install | bash
```

It installs the drivers first and goes on only if the driver recognises
your QNAP model; on any other machine it removes what it added. Then it
installs the plugin and turns on fan control. Then sign in to the OMV web
interface, reload the page, and open **System › QNAP › Status** to watch
the fans and temperatures. New versions show up in **System › Update
Management** like any other update. The script counts each new install
with one anonymous hit (nothing about the NAS is sent); end the command
with `| bash -s -- --no-count` to skip it.

> **On 8.0.10 or older?** Those versions don't get updates through
> Update Management. Switch over once by running the command above, or by
> uploading the latest `.deb` under **System › Plugins**. From 8.0.11 on,
> updates arrive on their own.

Prefer not to use a command line? Use the web interface instead:

1. Download **one file**, `openmediavault-qnap_<version>_all.deb`, from the
   [latest release](https://github.com/nader-eloshaiker/omv-qnap-plugin/releases/latest).
2. In the OMV web interface open **System › Plugins**, click **Upload**,
   choose the file, then select the plugin and click **Install**.
3. Open **System › QNAP › Drivers** and click **Set up drivers**. This
   installs the drivers and everything they need, and turns on fan
   control.
4. Open **System › QNAP › Status** to watch the fans and temperatures.

Either way, the plugin adds its own package repository, so later updates
arrive through **Update Management**.

Still on QTS? Read **[Moving from QNAP QTS to OpenMediaVault](docs/guide/qts-to-omv.md)**:
a step-by-step guide to backing up, installing OMV on your QNAP and
setting up this plugin.

The [project website](https://nader-eloshaiker.github.io/omv-qnap-plugin/)
has the same information as a friendly walk-through with screenshots.

**Community:** see what others are saying, ask questions and share your
results on [Reddit (r/qnap)](https://www.reddit.com/r/qnap/comments/1xcasqd/openmediavaultqnap_fan_control_leds_and_buttons/) or in the [OMV forum thread](https://forum.openmediavault.org/index.php?thread/59641-openmediavault-qnap-fan-control-leds-and-hardware-settings-for-qnap-nas-omv-8-te/). Bugs
and model test reports go to
[GitHub issues](https://github.com/nader-eloshaiker/omv-qnap-plugin/issues).
The story behind it, for QNAP owners thinking about leaving QTS:
[Run OpenMediaVault on your QNAP NAS](https://medium.com/@nader.eloshaiker/run-openmediavault-on-your-qnap-nas-quiet-fans-working-leds-and-buttons-92e8fa514411) on Medium.

## Features

**Fan control**
- QTS-style Smart Fan: Quiet, Normal and Performance presets, a Custom
  curve (ramp-up and full-speed temperature per source, fan speed range,
  hysteresis) and Manual.
- Temperature sources: CPU (coretemp / k10temp), the embedded controller's
  system sensors, hard disks (S.M.A.R.T., sleeping disks are never woken)
  and NVMe SSDs. USB disks are ignored, since the chassis fans can't cool
  them.
- Hysteresis, CPU spike smoothing, critical-temperature override,
  fan-failure detection and PWM read-back checks.
- Fail safe: if the daemon stops, crashes or hangs (a systemd watchdog
  catches a stuck disk check), the chassis fans go to full speed.
- Models with more than one fan group get a curve per group. On the
  TS-877 the CPU fans follow the processor and the system fans follow
  the case sensors, with the disks driving both.
- QM2 expansion cards: each card's fan follows its own M.2 slot and NVMe
  temperatures, or can be left to the card.
- Idle disks are left alone so they can spin down
  ([what else keeps disks awake](docs/disk-sleep.md)).

**LEDs**
- Status LED following system and storage health, QTS style: green when
  healthy, solid red for a fan or sensor fault or a failed or full volume,
  blinking red for a degraded pool or array or a crashed daemon,
  green/red alternating while a pool resilvers or an array rebuilds. A
  scrub doesn't change it.
- Disk bay and QM2 slot LEDs: present, activity and error (S.M.A.R.T.,
  faulted ZFS or md member). On the TS-877 that includes the 2.5" SSD
  bays and the M.2 slots.
- Locate: blink a bay's or QM2 slot's LED red for 10 minutes from the
  Disks page.
- Front panel brightness with an optional night schedule.
- USB LED feedback for USB Copy.

**Front LCD** (TS-877)
- Pages for the name and status, temperatures, fan speeds, CPU and
  memory use, GPU use (NVIDIA or AMD), each pool, the IP address, disk
  temperatures by bay, date and time, uptime and versions. Pick which
  ones to show and which one it starts on.
- Select and Enter page through them. It turns off after a set time
  (30 seconds to 30 minutes, or never), can stay dark outside set hours,
  and can change page by itself.

**Buttons and sounds**
- USB Copy runs a chosen OMV Scheduled Task; Reset held 3 seconds runs
  another. Chassis open is logged and mailed.
- Optional QTS beeps through the buzzer: at boot, every 5 minutes while a
  fan has stopped, when a pool turns degraded, failed, full or rebuilding,
  and when USB Copy fails.

**Monitoring and notifications**
- Status page (fans, duty, every temperature, storage health) and a Disks
  page (bays, QM2 slots, devices, LED state).
- Dashboard: a fans and temperatures grid, a device widget, history graphs
  and round gauges for fan duty and CPU, system, disk and NVMe
  temperatures.
- Performance graphs (Diagnostics › Performance statistics › QNAP):
  temperatures, fan speed and fan duty, by hour, day, week, month and year.
- Fault emails through OMV's own notifications ("QNAP hardware" event):
  fan, temperature, disk or pool problems that last a minute, when they
  clear, and when the daemon stops unexpectedly.

**Hardware settings and drivers**
- Power recovery after a power failure, EuP mode and the `reboot=efi`
  kernel option (QNAP x86 boxes hang on reboot without it).
- System page: model, serial number, BIOS, EC firmware, boards, QM2 cards;
  processor and memory slots; PCIe and USB devices and the speed they run at.
- The drivers come inside the plugin: **Set up drivers** on the Drivers
  page installs them with everything they need in one click, and is only
  clickable when something needs doing. Kernel updates rebuild the
  drivers automatically.

The plugin never talks to the EC from userspace and never runs QNAP
binaries: all hardware access goes through the open source drivers.

## Screenshots

From the reference TS-253D; serial numbers, host name and addresses are
blurred.

| | |
|-|-|
| ![Dashboard](docs/images/dashboard.jpg) Dashboard | ![Dashboard gauges](docs/images/dashboard-gauges.jpg) Dashboard gauges |
| ![System › QNAP](docs/images/overview.jpg) System › QNAP | ![Status](docs/images/status.jpg) Status |
| ![Fan control](docs/images/fan-control.jpg) Fan control | ![Custom fan curve](docs/images/fan-custom.jpg) Custom fan curve |
| ![Front panel](docs/images/front-panel.jpg) Front panel | ![Disks](docs/images/disks.jpg) Disks |
| ![Buttons](docs/images/buttons.jpg) Buttons | ![Power](docs/images/power.jpg) Power |
| ![Drivers](docs/images/drivers.jpg) Drivers | ![Device widget](docs/images/dashboard-device.jpg) Device widget |
| ![System: processor and memory](docs/images/system-memory.jpg) System › Processor & memory | ![System: expansion](docs/images/system.jpg) System › Expansion |
| ![Temperature graphs](docs/images/graphs-temperatures.jpg) Temperature graphs | ![Fan speed graphs](docs/images/graphs-fan-speed.jpg) Fan speed graphs |
| ![Notification events](docs/images/notifications.jpg) Notification events | |

<img src="docs/images/navbar.jpg" alt="Navigation" width="180"> Navigation

## Requirements

- OpenMediaVault 8 (Debian 13), tested on a TS-253D and a TS-877. OMV 7
  is not supported (it would need a separate 7.x release line).
- Headers for the running kernel, so DKMS can build the drivers. The
  plugin's Drivers page shows whether they are installed and installs them
  with one click (also for future kernel updates).

## Install

The [Quick start](#quick-start) above is all most people need. Either:

- run `wget -O - https://nader-eloshaiker.github.io/omv-qnap-plugin/install | bash` as root (the
  [script](docs/install) adds the package repository, installs and loads
  the drivers, and installs the plugin only if the driver recognises the
  board; it counts new installs with one anonymous
  [GoatCounter](https://www.goatcounter.com/) hit, skipped with
  `| bash -s -- --no-count`), or
- download `openmediavault-qnap_<version>_all.deb` from the
  [latest release](https://github.com/nader-eloshaiker/omv-qnap-plugin/releases/latest),
  **System › Plugins › Upload**, **Install**, then **System › QNAP ›
  Drivers › Set up drivers**: installs the
  [qnap8528](https://github.com/0xGiddi/qnap8528) and
  [qnap-qm2](https://github.com/0xGiddi/qnap-qm2) driver packages and the
  kernel headers DKMS needs, and turns on fan control.

The plugin installs `/etc/apt/sources.list.d/omv-qnap.sources`, a signed
apt repository on the project website, so updates of the plugin and the
driver packages appear in **System › Update Management**.

Then, under **System › QNAP**:

- **Fan control**: pick a mode (Quiet, Normal, Performance, Custom or
  Manual), then Save and Apply.
- **Status**: watch the fan speed and temperatures live.
- **Front panel** / **Power**: status LED and brightness; power recovery,
  EuP mode and `reboot=efi`.
- **System**: model, serial number and firmware versions.

New to OpenMediaVault? See
[Moving from QNAP QTS to OpenMediaVault](docs/guide/qts-to-omv.md).

### Advanced: command line

The release also has the driver packages, built from upstream releases.
They replace a hand-made `dkms install` of the same driver. To install
all three over SSH instead:

```sh
apt install ./qnap8528-dkms_<version>_all.deb ./qm2mod-dkms_<version>_all.deb \
            ./openmediavault-qnap_<version>_all.deb
```

Then check **System › QNAP › Drivers** shows the driver as *Loaded*, tick
*Load the qnap8528 module at boot* (and *qm2mod* for QM2 cards), and
enable fan control on the **Fan control** page.

### Fail safe

When the service stops or crashes, the chassis fans go to **full speed**:
qnap8528 has no way to hand the fan back to the EC's automatic mode. QM2 card
fans go back to the card's own controller on a clean stop (full speed after
a crash), and you can leave them to the card permanently by unticking
*Control QM2 expansion card fans*.

### Disks that don't spin down

The plugin never wakes sleeping disks and lets idle ones sleep. Other
software often doesn't: OMV's S.M.A.R.T. power mode *Never*, the
`drivetemp` module, other fan or temperature tools. See
[docs/disk-sleep.md](docs/disk-sleep.md) for what to change and how to
find what wakes a disk.

### Reboot hangs

Some QNAP x86 units hang on reboot under Linux. **Power ›
Use the EFI reboot method** (on by default) adds `reboot=efi` to the kernel command line.
The plugin writes this to `/etc/default/grub.d/openmediavault-qnap.cfg` and
runs `update-grub`, so your own `/etc/default/grub` is not edited. The
change takes effect after the next reboot.

## Development

```sh
make test                      # unit tests against a fake sysfs (any OS with python3)
make docker-deb                # build dist/*.deb in Docker (macOS or any host)
make deb                       # or on a Debian 13 host with debhelper
make deploy NAS=root@NAS_HOST  # install on a test NAS over SSH
```

Documentation starts at [docs/README.md](docs/README.md): architecture,
hardware facts and measurements, fan control, LEDs, OMV integration,
dependencies, build and release, and testing on hardware and in the UI.
[docs/PLAN.md](docs/PLAN.md) has the roadmap.

Using an AI coding assistant? [AGENTS.md](AGENTS.md) routes it to the
right documents, roles and runbooks; see [docs/ai-context.md](docs/ai-context.md).

Useful on the NAS: `qnapd status`, `qnapd info`, `journalctl -u qnapd -f`.

## Credits

- [0xGiddi](https://github.com/0xGiddi) for qnap8528 and qnap-qm2
- Prior art: [omv-panq-plugin](https://github.com/Dag-Rui/omv-panq-plugin),
  [QNAP-EC](https://github.com/Stonyx/QNAP-EC),
  [QNAP_Fan_Control](https://github.com/edddeduck/QNAP_Fan_Control), and the
  [OMV forum guide](https://forum.openmediavault.org/index.php?thread/57619-qnap-temperatures-fan-control/)

Not affiliated with QNAP. Use at your own risk.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and the
[code of conduct](CODE_OF_CONDUCT.md). Report security problems privately:
see [SECURITY.md](SECURITY.md).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
