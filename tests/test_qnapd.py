"""Unit tests for qnapd against a fake sysfs tree.

Run with: python3 -m unittest discover -s tests -v
"""

import glob
import importlib.machinery
import importlib.util
import json
import os
import re
import select
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
QNAPD = os.path.join(HERE, os.pardir, "usr", "sbin", "qnapd")

# Do not drop a __pycache__ into usr/sbin (it would end up in the .deb).
sys.dont_write_bytecode = True
_loader = importlib.machinery.SourceFileLoader("qnapd", QNAPD)
_spec = importlib.util.spec_from_loader("qnapd", _loader)
qnapd = importlib.util.module_from_spec(_spec)
_loader.exec_module(qnapd)


def put(root, rel, value):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(str(value))


def get(root, rel):
    with open(os.path.join(root, rel)) as f:
        return f.read().strip()


class FakeSysfs(unittest.TestCase):
    """Emulates a TS-253D: one fan, one PWM, status LED, coretemp."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        qnapd.SYSFS = self.root
        qnapd.STATUS_FILE = os.path.join(self.root, "run", "status.json")
        qnapd.IDENTITY_FILE = os.path.join(self.root, "identity.json")
        qnapd.KERNEL_LOG_COMMANDS = ()  # Never read the real dmesg.
        qnapd.LOCATE_FILE = os.path.join(self.root, "run", "locate.json")
        qnapd.MOUNTS_FILE = os.path.join(self.root, "mounts")  # None.
        qnapd.INPUT_DIR = os.path.join(self.root, "input")  # No devices.
        qnapd.CPUINFO_FILE = os.path.join(self.root, "cpuinfo")  # None.
        ec = "class/hwmon/hwmon3"
        put(self.root, ec + "/name", "qnap8528")
        put(self.root, ec + "/fan1_input", "1300\n")
        put(self.root, ec + "/pwm1", "128\n")
        put(self.root, ec + "/temp1_input", "38000\n")
        put(self.root, ec + "/temp6_input", "31000\n")
        put(self.root, ec + "/temp11_input", "2000\n")  # junk sensor
        cpu = "class/hwmon/hwmon1"
        put(self.root, cpu + "/name", "coretemp")
        put(self.root, cpu + "/temp1_input", "50000")
        put(self.root, cpu + "/temp1_label", "Package id 0")
        put(self.root, cpu + "/temp2_input", "48000")
        put(self.root, cpu + "/temp2_label", "Core 0")
        led = "class/leds/qnap8528::status"
        put(self.root, led + "/brightness", "0")
        put(self.root, led + "/trigger", "none")
        self.ec = ec
        self.led = led

    def tearDown(self):
        shutil.rmtree(self.root)


class TestHardware(FakeSysfs):
    def test_discovery_by_name(self):
        hw = qnapd.Hardware()
        self.assertTrue(hw.present())
        self.assertEqual(hw.fans(), [{"name": "fan1", "rpm": 1300}])
        self.assertEqual(hw.read_pwm(), 128)

    def test_implausible_ec_temps_dropped(self):
        temps = [t for _, _, t in qnapd.Hardware().system_temps()]
        self.assertEqual(temps, [38.0, 31.0])

    def test_ec_cpu_sensor_left_out_on_models_that_report_the_cpu(self):
        hw = qnapd.Hardware()
        hw._model = "TS-877"
        self.assertEqual([n for n, _, _ in hw.system_temps()], ["temp6"])
        hw._model = "TS-253D"
        self.assertEqual([n for n, _, _ in hw.system_temps()],
                         ["temp1", "temp6"])

    def test_placeholder_ec_sensors_dropped(self):
        # TS-877: unpopulated channels all read 17 C.
        for n in (8, 19, 20, 21, 22, 23):
            put(self.root, "class/hwmon/hwmon3/temp%d_input" % n, "17000\n")
        put(self.root, "class/hwmon/hwmon3/temp7_input", "31000\n")
        temps = [(n, t) for n, _, t in qnapd.Hardware().system_temps()]
        self.assertEqual(temps, [("temp1", 38.0), ("temp6", 31.0),
                                 ("temp7", 31.0)])

    def test_cpu_prefers_package(self):
        self.assertEqual(qnapd.Hardware().cpu_temps(),
                         [("cpu", "Package id 0", 50.0)])

    def test_read_strips_nul_padding(self):
        put(self.root, "vpd", "70-0Q05H0201" + "\0" * 21)
        self.assertEqual(qnapd.read(os.path.join(self.root, "vpd")),
                         "70-0Q05H0201")

    def test_junk_rpm(self):
        put(self.root, self.ec + "/fan1_input", "65535")
        self.assertEqual(qnapd.Hardware().fans()[0]["rpm"], None)

    def test_set_pwm_clamps(self):
        qnapd.Hardware().set_pwm(400)
        self.assertEqual(get(self.root, self.ec + "/pwm1"), "255")

    def test_pwm_enable_untouched(self):
        # qnap8528 1.28 adds pwmN_enable next to pwmN; writing a duty to it
        # (2 = EC automatic) would hand the fans back to the EC.
        put(self.root, self.ec + "/pwm1_enable", "1")
        hw = qnapd.Hardware()
        self.assertEqual(hw.pwm_paths(),
                         [os.path.join(self.root, self.ec, "pwm1")])
        hw.set_pwm(2)
        hw.set_pwm(255)
        self.assertEqual(get(self.root, self.ec + "/pwm1_enable"), "1")
        self.assertEqual(hw.read_pwm(), 255)


class TestCurve(unittest.TestCase):
    def curve(self, **raw):
        raw.setdefault("fanmode", "custom")
        raw.update({"usedisk": False, "usenvme": False})
        return qnapd.FanCurve(qnapd.Settings(raw))

    def test_linear_and_clamped(self):
        c = self.curve(cpulow=40, cpuhigh=80, syslow=30, syshigh=50,
                       minpwm=50, maxpwm=250)
        self.assertEqual(c.target({"cpu": [30], "system": [20]}), 50)
        self.assertEqual(c.target({"cpu": [60], "system": [20]}), 150)
        self.assertEqual(c.target({"cpu": [85], "system": [20]}), 250)

    def test_hottest_source_wins(self):
        c = self.curve(cpulow=40, cpuhigh=80, syslow=30, syshigh=50,
                       minpwm=0, maxpwm=200)
        # cpu at 25% demand, system at 75% demand.
        self.assertEqual(c.target({"cpu": [50], "system": [45]}), 150)

    def test_disabled_source_ignored(self):
        c = self.curve(usesystem=False, cpulow=40, cpuhigh=80,
                       minpwm=0, maxpwm=200)
        self.assertEqual(c.target({"cpu": [40], "system": [99]}), 0)

    def test_critical(self):
        c = self.curve()
        self.assertEqual(c.next_pwm(64, {"cpu": [95], "system": [30]}),
                         (255, "critical cpu temperature"))

    def test_ramp_down_hysteresis_and_rate_limit(self):
        c = self.curve(cpulow=40, cpuhigh=80, syslow=30, syshigh=50,
                       minpwm=0, maxpwm=200, hysteresis=4)
        r = {"cpu": [60], "system": [20]}
        self.assertEqual(c.next_pwm(None, r)[0], 100)
        # Small dip: hysteresis keeps the fan where it is.
        self.assertEqual(c.next_pwm(100, {"cpu": [58], "system": [20]})[0],
                         100)
        # Large drop: limited to PWM_MAX_STEP_DOWN per cycle.
        self.assertEqual(c.next_pwm(100, {"cpu": [40], "system": [20]})[0],
                         100 - qnapd.PWM_MAX_STEP_DOWN)

    def test_other_source_does_not_pin_fan_after_burst(self):
        c = self.curve(cpulow=40, cpuhigh=80, syslow=30, syshigh=40,
                       minpwm=0, maxpwm=200, hysteresis=3)
        # A CPU burst raises the fan; the system sensor sits just inside
        # its narrow range the whole time.
        self.assertEqual(c.next_pwm(None, {"cpu": [70], "system": [31]})[0],
                         150)
        # CPU back to idle: the fan steps down although system +3 C would
        # be 80 PWM.
        self.assertEqual(c.next_pwm(150, {"cpu": [40], "system": [31]})[0],
                         150 - qnapd.PWM_MAX_STEP_DOWN)

    def test_preset_overrides_custom_values(self):
        s = qnapd.Settings({"fanmode": "quiet", "cpulow": 1, "minpwm": 0})
        self.assertEqual(s.ranges["cpu"], qnapd.PRESETS["quiet"]["cpu"])
        self.assertEqual(s.pwm_range, qnapd.PRESETS["quiet"]["pwm"])


class TestDaemon(FakeSysfs):
    def daemon(self, **raw):
        raw.update({"usedisk": False, "usenvme": False})
        return qnapd.Daemon(qnapd.Settings(raw))

    def test_step_writes_pwm_status_and_led(self):
        d = self.daemon(fanmode="normal")
        status = d.step(now=0)
        self.assertEqual(int(get(self.root, self.ec + "/pwm1")), status["pwm"])
        self.assertEqual(get(self.root, self.led + "/brightness"), "1")
        with open(qnapd.STATUS_FILE) as f:
            self.assertEqual(json.load(f)["pwm"], status["pwm"])
        types = {r["type"] for r in status["rows"]}
        self.assertEqual(types, {"fan", "pwm", "temperature", "storage"})
        self.assertEqual(status["storage"], {"state": "ok", "reasons": []})

    def ts877(self):
        put(self.root, self.ec + "/pwm7", "128\n")
        put(self.root, self.ec + "/fan7_input", "600\n")
        put(self.root, "identity.json", json.dumps({"model": "TS-877"}))

    def test_fan_groups_follow_their_own_sources(self):
        self.ts877()
        d = self.daemon(fanmode="normal")
        cpu = "class/hwmon/hwmon1/temp1_input"
        for i in range(10):
            put(self.root, cpu, "75000")
            status = d.step(now=i * 10)
        # Sustained 75 C: the CPU fans (pwm7) go to 191 like the chassis
        # would; the system fans (pwm1) see only EC temp6 at 31 C (temp1
        # is the CPU on this model) and stay at the minimum.
        self.assertEqual(int(get(self.root, self.ec + "/pwm7")), 191)
        self.assertEqual(int(get(self.root, self.ec + "/pwm1")), 64)
        self.assertEqual(status["pwm"], 191)
        duty = {r["name"]: r["value"] for r in status["rows"]
                if r["type"] == "pwm"}
        self.assertEqual(duty, {"pwm": 75, "cpu_fans": 75,
                                "system_fans": 25})
        self.assertEqual(status["gauges"]["fanduty"], 75)

    def test_fan_groups_critical_drives_every_group(self):
        self.ts877()
        d = self.daemon(fanmode="normal")
        d.step(now=0)
        put(self.root, self.ec + "/temp6_input", "60000")  # system critical
        d.step(now=10)
        self.assertEqual(int(get(self.root, self.ec + "/pwm1")), 255)
        self.assertEqual(int(get(self.root, self.ec + "/pwm7")), 255)

    def test_fan_groups_system_range_offset(self):
        self.ts877()
        d = self.daemon(fanmode="normal")
        self.assertEqual(d.settings.ranges["system"], (35, 50))
        put(self.root, self.ec + "/temp6_input", "36000")
        d.step(now=0)
        # (36-35)/(50-35) of 64..255 -> 77; the TS-253D range gave 140.
        self.assertEqual(int(get(self.root, self.ec + "/pwm1")), 77)
        custom = self.daemon(fanmode="custom", syslow=30, syshigh=45)
        self.assertEqual(custom.settings.ranges["system"], (30, 45))

    def test_component_sensor_counts_cooler(self):
        self.ts877()
        put(self.root, self.ec + "/temp7_input", "45000")
        readings, rows = qnapd.collect(qnapd.Hardware(), qnapd.Settings({}))
        # temp7 counts as 35 C for the curve and the critical limit ...
        self.assertEqual(sorted(readings["system"]), [31.0, 35.0])
        # ... and shows its real value.
        self.assertIn(45.0, [r["value"] for r in rows
                             if r["name"] == "temp7"])
        # Its full-speed point, in real degrees, for the Overview bars.
        limits = {r["name"]: r["limit"] for r in rows
                  if r["source"] == "system"}
        self.assertEqual(limits["temp7"], 65)
        self.assertEqual(limits["temp6"], 55)
        put(self.root, "identity.json", json.dumps({"model": "TS-253D"}))
        readings, _ = qnapd.collect(qnapd.Hardware(), qnapd.Settings({}))
        self.assertIn(45.0, readings["system"])

    def test_lcd_only_on_models_that_have_one(self):
        self.ts877()
        self.assertEqual(self.daemon().lcd.port, "/dev/ttyS1")
        self.assertEqual(self.daemon(lcdtimeout=5).lcd.timeout, 10)
        self.assertIsNone(self.daemon(lcd=False).lcd)
        put(self.root, "identity.json", json.dumps({"model": "TS-253D"}))
        self.assertIsNone(self.daemon().lcd)

    def test_fan_group_of_each_fan(self):
        self.ts877()
        hw = qnapd.Hardware()
        self.assertEqual([hw.fan_group("fan%d" % n) for n in (1, 2, 7, 8)],
                         ["pwm1", "pwm1", "pwm7", "pwm7"])

    def test_manual_mode(self):
        d = self.daemon(fanmode="manual", manualpwm=90)
        self.assertEqual(d.step(now=0)["pwm"], 90)

    def test_cpu_burst_is_smoothed(self):
        d = self.daemon(fanmode="normal", usesystem=False)
        d.step(now=0)  # CPU 50
        put(self.root, "class/hwmon/hwmon1/temp1_input", "70000")
        # Average of 50 and 70 is 60: (60-55)/(85-55) of 64..255 -> 96,
        # where the raw 70 would give 160.
        self.assertEqual(d.step(now=10)["pwm"], 96)

    def test_cpu_spikes_ignored_sustained_load_not(self):
        d = self.daemon(fanmode="normal", usesystem=False)
        cpu = "class/hwmon/hwmon1/temp1_input"
        for i, t in enumerate((50, 50, 50, 75, 50)):
            put(self.root, cpu, t * 1000)
            status = d.step(now=i * 10)
        self.assertEqual(status["pwm"], 64)  # a single spike is ignored
        for i in range(5, 10):
            put(self.root, cpu, "75000")
            status = d.step(now=i * 10)
        # Sustained 75 C: (75-55)/(85-55) of 64..255 -> 191.
        self.assertEqual(status["pwm"], 191)

    def test_cpu_critical_uses_raw_reading(self):
        d = self.daemon(fanmode="normal", usesystem=False)
        d.step(now=0)
        put(self.root, "class/hwmon/hwmon1/temp1_input", "95000")
        status = d.step(now=10)
        self.assertEqual(status["pwm"], 255)
        self.assertEqual(status["reason"], "critical cpu temperature")

    def test_manual_pwm_never_below_floor(self):
        d = self.daemon(fanmode="manual", manualpwm=10)
        self.assertEqual(d.step(now=0)["pwm"], qnapd.MIN_PWM_CHASSIS)

    def test_no_sensors_failsafe(self):
        d = self.daemon(usecpu=False, usesystem=False)
        status = d.step(now=0)
        self.assertEqual(status["pwm"], 255)
        self.assertIn("no temperature sensors", status["faults"])

    def test_fan_failure_turns_led_red(self):
        put(self.root, self.ec + "/fan1_input", "0")
        d = self.daemon(fanmode="performance")
        for i in range(qnapd.FAN_FAULT_CYCLES):
            status = d.step(now=i)
        self.assertIn("fan1 not spinning", status["faults"])
        self.assertEqual(get(self.root, self.led + "/brightness"), "2")

    def test_led_without_timer_trigger_stays_solid(self):
        real_write = qnapd.write

        def write(path, value):
            if value == "timer":
                raise OSError(22, "Invalid argument")
            real_write(path, value)

        qnapd.write = write
        try:
            led = qnapd.StatusLed()
            led.set("warning")
        finally:
            qnapd.write = real_write
        self.assertEqual(get(self.root, self.led + "/brightness"), "2")
        self.assertEqual(led.state, "warning")

    def test_failsafe(self):
        qnapd.failsafe("exit-code")
        self.assertEqual(get(self.root, self.ec + "/pwm1"), "255")
        self.assertEqual(get(self.root, self.led + "/trigger"), "timer")

    def test_release_hands_fans_to_the_ec(self):
        put(self.root, self.ec + "/pwm1_enable", "1")
        qnapd.release(qm2=False)
        self.assertEqual(get(self.root, self.ec + "/pwm1_enable"), "2")

    def test_release_without_pwm_enable_leaves_full_speed(self):
        # qnap8528 before 1.28 has no way back to EC control.
        qnapd.release(qm2=False)
        self.assertEqual(get(self.root, self.ec + "/pwm1"), "255")
        self.assertFalse(os.path.exists(
            os.path.join(self.root, self.ec, "pwm1_enable")))

    def test_failsafe_with_a_broken_config_file(self):
        # A config that is valid JSON but not an object made Settings()
        # raise before the fans were set; now they go to full speed first.
        put(self.root, "qnapd.json", "[1, 2]")
        self.addCleanup(setattr, qnapd, "CONFIG_FILE", qnapd.CONFIG_FILE)
        qnapd.CONFIG_FILE = os.path.join(self.root, "qnapd.json")
        qnapd.failsafe("exit-code")
        self.assertEqual(get(self.root, self.ec + "/pwm1"), "255")

    def test_watchdog_ping(self):
        import socket as socketlib
        path = os.path.join(self.root, "notify")
        sock = socketlib.socket(socketlib.AF_UNIX, socketlib.SOCK_DGRAM)
        sock.bind(path)
        self.addCleanup(sock.close)
        with unittest.mock.patch.dict(os.environ, {"NOTIFY_SOCKET": path}):
            qnapd.sd_notify("WATCHDOG=1")
        self.assertEqual(sock.recv(64), b"WATCHDOG=1")
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            qnapd.sd_notify("WATCHDOG=1")  # no systemd: nothing happens

    def test_run_without_driver(self):
        os.remove(os.path.join(self.root, self.ec, "name"))
        self.assertEqual(self.daemon().run(), 1)


def link(root, rel, target):
    """Create root/rel as a symlink to root/target (a directory)."""
    os.makedirs(os.path.join(root, target), exist_ok=True)
    os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
    os.symlink(os.path.join(root, target), os.path.join(root, rel))


class FakeQm2(FakeSysfs):
    """TS-253D plus a QM2-2P10G1TB with one NVMe SSD; a second NVMe SSD
    sits elsewhere on the PCI bus."""

    SWITCH = "devices/pci0000:00/0000:00:13.0/0000:01:00.0"

    def setUp(self):
        super().setUp()
        card = "devices/platform/qm2.0"
        put(self.root, card + "/model", "QM2-2P10G1TB\n")
        put(self.root, card + "/pic_version", "0.10\n")
        self.qm2 = card + "/hwmon/hwmon5"
        put(self.root, self.qm2 + "/name", "qm2")
        put(self.root, self.qm2 + "/temp1_input", "45000")
        put(self.root, self.qm2 + "/temp2_input", "0")  # empty slot
        put(self.root, self.qm2 + "/fan1_input", "1800")
        put(self.root, self.qm2 + "/pwm1", "100")
        link(self.root, self.qm2 + "/device", card)
        link(self.root, "class/hwmon/hwmon5", self.qm2)
        for led in ("qm2-7:red:slot1", "qm2-7:green:slot1"):
            led_dir = card + "/leds/" + led
            put(self.root, led_dir + "/brightness", "0")
            link(self.root, led_dir + "/device", card)
            link(self.root, "class/leds/" + led, led_dir)
        link(self.root, "bus/i2c/devices/i2c-7", self.SWITCH + "/i2c-7")
        for n, parent, temp in (
                (6, self.SWITCH + "/0000:02:01.0/0000:03:00.0", 50000),
                (7, "devices/pci0000:00/0000:00:17.0", 70000)):
            hwmon = "%s/nvme/nvme%d/hwmon%d" % (parent, n - 6, n)
            put(self.root, hwmon + "/name", "nvme")
            put(self.root, hwmon + "/temp1_input", temp)
            link(self.root, "class/hwmon/hwmon%d" % n, hwmon)


class TestQm2(FakeQm2):
    def daemon(self, **raw):
        raw.setdefault("fanmode", "normal")
        raw["usedisk"] = False
        return qnapd.Daemon(qnapd.Settings(raw))

    def test_discovery(self):
        card, = qnapd.Hardware.qm2_cards()
        self.assertEqual(card.name, "qm2.0")
        self.assertEqual(card.label, "QM2")
        self.assertEqual(card.attr("model"), "QM2-2P10G1TB")
        self.assertEqual([t for _, _, t in card.temps()], [45.0])
        self.assertEqual(card.pci_path(),
                         os.path.realpath(os.path.join(self.root,
                                                       self.SWITCH)))

    def test_card_fan_follows_its_own_sensors(self):
        status = self.daemon().step(now=0)
        # Slot 45 / NVMe-on-card 50 on the normal NVMe curve (45-65,
        # 64-255); the off-card SSD at 70 must not count.
        self.assertEqual(get(self.root, self.qm2 + "/pwm1"), "112")
        self.assertEqual(status["qm2"], {"qm2.0": 112})
        labels = {r["label"] for r in status["rows"]}
        self.assertIn("QM2 fan", labels)
        self.assertIn("QM2 duty", labels)
        self.assertIn("QM2 slot 1", labels)
        # The chassis zone still sees every NVMe SSD (70 >= 65).
        self.assertEqual(status["pwm"], 255)

    def test_card_fan_never_below_its_floor(self):
        status = self.daemon(fanmode="manual", manualpwm=50).step(now=0)
        self.assertEqual(status["pwm"], 50)
        self.assertEqual(status["qm2"], {"qm2.0": qnapd.MIN_PWM_QM2})

    def test_ignored_write_is_rewritten(self):
        d = self.daemon()
        d.step(now=0)
        self.assertEqual(get(self.root, self.qm2 + "/pwm1"), "112")
        # The card silently kept its old (failsafe) speed.
        put(self.root, self.qm2 + "/pwm1", "255")
        d.step(now=10)
        self.assertEqual(get(self.root, self.qm2 + "/pwm1"), "112")

    def test_readback_rounding_tolerated(self):
        d = self.daemon()
        status = d.step(now=0)
        chassis = int(get(self.root, self.ec + "/pwm1"))
        put(self.root, self.ec + "/pwm1", str(chassis - 1))  # percent drift
        d.step(now=10)
        self.assertEqual(get(self.root, self.ec + "/pwm1"), str(chassis - 1))

    def test_card_left_alone_when_disabled(self):
        status = self.daemon(useqm2=False).step(now=0)
        self.assertEqual(get(self.root, self.qm2 + "/pwm1"), "100")
        self.assertEqual(status["qm2"], {"qm2.0": 100})

    def test_card_fan_failure(self):
        put(self.root, self.qm2 + "/fan1_input", "0")
        d = self.daemon()
        for i in range(qnapd.FAN_FAULT_CYCLES):
            status = d.step(now=i)
        self.assertIn("qm2.0-fan1 not spinning", status["faults"])

    def test_failsafe_includes_card(self):
        qnapd.failsafe("signal", qm2=True)
        self.assertEqual(get(self.root, self.qm2 + "/pwm1"), "255")

    def test_clean_stop_hands_card_back(self):
        qnapd.failsafe("success", qm2=True)
        self.assertEqual(get(self.root, self.qm2 + "/pwm1"), "100")
        self.assertEqual(get(self.root, "devices/platform/qm2.0/fan_default"),
                         "1")
        self.assertEqual(get(self.root, self.ec + "/pwm1"), "255")

    def test_release_hands_card_back(self):
        qnapd.release(qm2=True)
        self.assertEqual(get(self.root, "devices/platform/qm2.0/fan_default"),
                         "1")

    def test_disabled_hands_card_back_on_start(self):
        d = self.daemon(useqm2=False)
        d.stop.set()
        d.run()
        self.assertEqual(get(self.root, "devices/platform/qm2.0/fan_default"),
                         "1")

    def test_slot_leds_follow_switch_ports(self):
        ssd = self.SWITCH + "/0000:02:01.0/0000:03:00.0"
        put(self.root, ssd + "/class", "0x010802")
        put(self.root, ssd + "/nvme/nvme0/nvme0n1/stat",
            "10 0 0 0 5 0 0 0 0 0 0")
        link(self.root, "block/nvme0n1", ssd + "/nvme/nvme0/nvme0n1")
        os.makedirs(os.path.join(self.root, self.SWITCH, "0000:02:02.0"))
        card = "devices/platform/qm2.0/leds/"
        for led in ("qm2-7:red:slot2", "qm2-7:green:slot2"):
            put(self.root, card + led + "/brightness", "0")
            link(self.root, card + led + "/device", "devices/platform/qm2.0")
            link(self.root, "class/leds/" + led, card + led)
        for led in ("qm2-7:red:slot1", "qm2-7:green:slot1"):
            put(self.root, card + led + "/trigger", "none")
        leds = qnapd.DiskLeds()
        self.assertEqual([(dev, slot) for kind, _, dev, slot in leds.slots
                          if kind == "qm2"],
                         [("nvme0n1", "qm2.0-slot1"), (None, "qm2.0-slot2")])
        green = card + "qm2-7:green:slot1/"
        red = card + "qm2-7:red:slot1/"
        leds.poll(now=0)
        self.assertEqual((get(self.root, green + "brightness"),
                          get(self.root, red + "brightness"),
                          get(self.root, card + "qm2-7:green:slot2/brightness")),
                         ("1", "0", "0"))
        put(self.root, ssd + "/nvme/nvme0/nvme0n1/stat",
            "12 0 0 0 5 0 0 0 0 0 0")
        leds.poll(now=0.25)
        self.assertEqual(get(self.root, green + "trigger"), "timer")
        leds.update({"nvme0n1"})
        leds.poll(now=3)
        self.assertEqual((get(self.root, green + "brightness"),
                          get(self.root, red + "brightness")), ("0", "1"))
        # Locate: red 1 blinked by the timer (red 2, PIC blink, stays dark).
        put(self.root, "run/locate.json",
            json.dumps({"qm2.0-slot1": qnapd.time.time() + 600}))
        leds.poll(now=4)
        self.assertEqual((get(self.root, green + "brightness"),
                          get(self.root, red + "brightness"),
                          get(self.root, red + "trigger")), ("0", "1", "timer"))

    def test_swapped_generic_card(self):
        card, = qnapd.Hardware.qm2_cards()
        ssd = self.SWITCH + "/0000:02:01.0/0000:03:00.0"
        put(self.root, ssd + "/class", "0x010802")
        put(self.root, ssd + "/nvme/nvme0/nvme0n1/stat", "0")
        link(self.root, "block/nvme0n1", ssd + "/nvme/nvme0/nvme0n1")
        os.makedirs(os.path.join(self.root, self.SWITCH, "0000:02:02.0"))
        self.assertEqual(qnapd.qm2_slot_disks(card, swapped=True),
                         [None, "nvme0n1"])

    def test_failsafe_skips_card_when_disabled(self):
        qnapd.failsafe("signal", qm2=False)
        self.assertEqual(get(self.root, self.qm2 + "/pwm1"), "100")


def smbios(kind, data, strings):
    """One raw SMBIOS structure: header, formatted area, string set."""
    body = bytes([kind, 4 + len(data), 0, 0]) + bytes(data)
    return body + b"".join(s.encode() + b"\0" for s in strings) + b"\0"


def dimm(size_mb, speed, strings):
    data = bytearray(0x54 - 4)
    data[0x0C - 4:0x0E - 4] = size_mb.to_bytes(2, "little")
    data[0x10 - 4] = 1  # Locator
    data[0x12 - 4] = 0x1A  # DDR4
    data[0x15 - 4:0x17 - 4] = speed.to_bytes(2, "little")
    data[0x17 - 4] = 2 if size_mb else 0  # Manufacturer
    data[0x1A - 4] = 3 if size_mb else 0  # Part number
    data[0x20 - 4:0x22 - 4] = speed.to_bytes(2, "little")
    return smbios(17, data, strings)


class TestHardwareInfo(FakeQm2):
    def put_raw(self, rel, data):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def test_cpu(self):
        put(self.root, "cpuinfo", "".join(
            "processor\t: %d\\nmodel name\t: Intel(R) Celeron(R) J4125 CPU "
            "@ 2.00GHz\\nphysical id\t: 0\\ncore id\t\t: %d\\n\\n" % (n, n)
            for n in range(4)).replace("\\n", "\n"))
        freq = "devices/system/cpu/cpu0/cpufreq/"
        put(self.root, freq + "cpuinfo_min_freq", "800000\n")
        put(self.root, freq + "cpuinfo_max_freq", "2700000\n")
        self.assertEqual(qnapd.cpu_info(), {
            "model": "Intel Celeron J4125 CPU @ 2.00GHz", "cores": 4,
            "threads": 4, "min_mhz": 800, "max_mhz": 2700})

    def test_memory_slots(self):
        dmi = "firmware/dmi/entries/"
        # System memory array: 32 GB max (in KB), no ECC, 2 devices.
        array = bytearray(0x17 - 4)
        array[1] = 0x03
        array[2] = 0x03
        array[3:7] = (32 * 1024 * 1024).to_bytes(4, "little")
        array[9:11] = (2).to_bytes(2, "little")
        self.put_raw(dmi + "16-0/raw", smbios(16, array, []))
        self.put_raw(dmi + "17-0/raw", dimm(16384, 2400, [
            "A1_DIMM0", "Crucial", "CT16G4SFRA32A.C16F"]))
        self.put_raw(dmi + "17-1/raw", dimm(0, 0, ["A1_DIMM1"]))
        self.assertEqual(qnapd.memory_info(), {
            "max_mb": 32768, "slots": 2, "ecc": False, "modules": [
                {"slot": "A1_DIMM0", "size_mb": 16384, "type": "DDR4",
                 "speed": 2400, "configured_speed": 2400,
                 "manufacturer": "Crucial", "part": "CT16G4SFRA32A.C16F"},
                {"slot": "A1_DIMM1", "size_mb": 0, "type": None,
                 "speed": None, "configured_speed": None,
                 "manufacturer": None, "part": None}]})

    def test_no_dmi(self):
        self.assertEqual(qnapd.memory_info(), {
            "max_mb": None, "slots": None, "ecc": None, "modules": []})

    def pci(self, rel, pclass, speed=None, width=None, max_speed=None):
        put(self.root, rel + "/class", pclass)
        if speed:
            for which, value in (("current", speed),
                                 ("max", max_speed or speed)):
                put(self.root, rel + "/%s_link_speed" % which,
                    "%s GT/s PCIe" % value)
                put(self.root, rel + "/%s_link_width" % which, width)
        link(self.root, "bus/pci/devices/" + os.path.basename(rel), rel)

    def test_pci_devices(self):
        root = "devices/pci0000:00/"
        ssd = self.SWITCH + "/0000:02:01.0/0000:03:00.0"
        self.pci(root + "0000:00:12.0", "0x010601")  # SATA, chipset
        self.pci(root + "0000:00:13.0", "0x060400", "5.0", 4)  # Root port
        self.pci(self.SWITCH, "0x060400", "5.0", 4)
        self.pci(self.SWITCH + "/0000:02:01.0", "0x060400", "5.0", 4)
        self.pci(ssd, "0x010802", "5.0", 4, "8.0")
        put(self.root, ssd + "/nvme/nvme0/model", "Samsung SSD 970 EVO\n")
        link(self.root, "block/nvme0n1", ssd + "/nvme/nvme0/nvme0n1")
        nic = root + "0000:00:14.0/0000:05:00.0"
        self.pci(nic, "0x020000", "5.0", 1)
        os.makedirs(os.path.join(self.root, nic, "net", "enp5s0"))
        lspci = ('0000:05:00.0 "Ethernet controller" "Intel Corporation" '
                 '"Ethernet Controller I225-V" -r03 -p00 "Intel Corporation"'
                 ' "Device 0000"\n')
        with unittest.mock.patch.object(qnapd, "command_output",
                                        lambda cmd: lspci):
            devices = qnapd.pci_devices(qnapd.Hardware.qm2_cards())
        self.assertEqual([(d["address"], d["kind"], d["name"], d["card"],
                           d["slot"], d["interface"]) for d in devices], [
            ("0000:01:00.0", "qm2", "QM2-2P10G1TB", "QM2-2P10G1TB", None,
             None),
            ("0000:03:00.0", "nvme", "Samsung SSD 970 EVO", "QM2-2P10G1TB",
             1, None),
            ("0000:05:00.0", "network", "Intel Ethernet Controller I225-V",
             None, None, "enp5s0")])
        self.assertEqual(devices[1]["link"], {"gts": 5.0, "width": 4})
        self.assertEqual(devices[1]["max_link"], {"gts": 8.0, "width": 4})

    def test_usb_devices(self):
        usb = "bus/usb/devices/"
        put(self.root, usb + "1-1/bDeviceClass", "09")  # Hub: skipped
        put(self.root, usb + "2-2/bDeviceClass", "00")
        put(self.root, usb + "2-2/manufacturer", "Ugreen\n")
        put(self.root, usb + "2-2/product", "Ugreen Storage Device\n")
        put(self.root, usb + "2-2/speed", "5000\n")
        put(self.root, usb + "2-2/2-2:1.0/bInterfaceClass", "08\n")
        self.assertEqual(qnapd.usb_devices(), [
            {"name": "Ugreen Storage Device", "kind": "storage",
             "mbps": 5000}])


class TestCollectd(FakeQm2):
    def test_values_from_status(self):
        d = qnapd.Daemon(qnapd.Settings({"usedisk": False}))
        values = dict(qnapd.collectd_values(d.step(now=0)))
        self.assertEqual(values["temperature-cpu"], 50.0)
        self.assertEqual(values["temperature-system"], 38.0)
        self.assertEqual(values["temperature-nvme"], 70.0)
        self.assertEqual(values["temperature-qm2"], 45.0)
        self.assertEqual(values["fanspeed-fan1"], 1300)
        self.assertEqual(values["fanspeed-qm2_0_fan1"], 1800)
        self.assertIn("percent-pwm", values)
        self.assertIn("percent-qm2_0_pwm", values)

    def test_gauges_from_status(self):
        d = qnapd.Daemon(qnapd.Settings({"usedisk": False}))
        g = d.step(now=0)["gauges"]
        self.assertEqual((g["cpu"], g["system"], g["nvme"], g["qm2"]),
                         (50.0, 38.0, 70.0, 45.0))
        self.assertIsNone(g["disk"])  # usedisk off: no disk rows
        self.assertIsInstance(g["fanduty"], int)
        self.assertIsInstance(g["qm2duty"], int)

    def test_stale_status_ignored(self):
        qnapd.write_status({"timestamp": 0, "rows": []})
        self.assertIsNone(qnapd.read_status(60))


class TestDiskLeds(FakeSysfs):
    def setUp(self):
        super().setUp()
        for port, dev in ((1, "sda"), (2, "sdb")):
            disk = "devices/pci0000:00/0000:00:12.0/ata%d/host%d/target%d:0:0/" \
                "%d:0:0:0/block/%s" % (port, port - 1, port - 1, port - 1, dev)
            put(self.root, disk + "/stat", "10 0 0 0 5 0 0 0 0 0 0")
            link(self.root, "block/" + dev, disk)
        for n in (1, 2):
            led = "class/leds/qnap8528::hdd%d" % n
            put(self.root, led + "/brightness", "0")
            put(self.root, led + "/trigger", "none")
        # Bay 2 is empty after all: sdb is on port 3.
        os.remove(os.path.join(self.root, "block/sdb"))
        disk = "devices/pci0000:00/0000:00:12.0/ata3/host2/target2:0:0/" \
            "2:0:0:0/block/sdb"
        put(self.root, disk + "/stat", "1 0 0 0 1 0 0 0 0 0 0")
        link(self.root, "block/sdb", disk)

    def hdd(self, n, attr):
        return get(self.root, "class/leds/qnap8528::hdd%d/%s" % (n, attr))

    def test_bays_follow_sata_ports(self):
        leds = qnapd.DiskLeds()
        self.assertEqual([(dev, slot) for _, _, dev, slot in leds.slots],
                         [("sda", "bay1"), (None, "bay2")])

    def test_bay_map_by_controller_port(self):
        # TS-877: bays sit on several controllers, in reverse port order.
        def disk(dev, root, ata, port_no):
            path = "devices/pci0000:00/%s/0000:12:00.0/%s/host0/" \
                "target0:0:0/0:0:0:0/block/%s" % (root, ata, dev)
            put(self.root, path + "/stat", "1 0 0 0 1 0 0 0 0 0 0")
            link(self.root, "block/" + dev, path)
            put(self.root, "class/ata_port/%s/port_no" % ata, str(port_no))
        for f in ("sda", "sdb"):
            os.remove(os.path.join(self.root, "block", f))
        disk("sda", "0000:00:03.4", "ata33", 1)   # bay 2
        disk("sdb", "0000:00:03.4", "ata34", 2)   # bay 1
        disk("sdc", "0000:00:03.3", "ata22", 2)   # SSD bay 1
        for name in ("hdd3", "ssd1", "m2ssd1"):
            led = "class/leds/qnap8528::" + name
            put(self.root, led + "/brightness", "0")
            put(self.root, led + "/trigger", "none")
        leds = qnapd.DiskLeds(model="TS-877")
        self.assertEqual([(slot, dev) for _, _, dev, slot in leds.slots],
                         [("bay1", "sdb"), ("bay2", "sda"), ("bay3", None),
                          ("ssd1", "sdc"), ("m2ssd1", None)])
        self.assertEqual([s["label"] for s in leds.snapshot()],
                         ["Bay 1", "Bay 2", "Bay 3", "SSD bay 1",
                          "M.2 slot 1"])
        # Other models keep bay N = ataN.
        self.assertEqual(qnapd.DiskLeds().slots[0][2:], (None, "bay1"))

    def test_locate_blinks_red_then_expires(self):
        leds = qnapd.DiskLeds()
        put(self.root, "run/locate.json",
            json.dumps({"bay2": qnapd.time.time() + 600}))
        leds.poll(now=0)
        self.assertEqual((self.hdd(2, "brightness"), self.hdd(2, "trigger")),
                         ("2", "timer"))
        self.assertEqual([s["locate"] for s in leds.snapshot()], [False, True])
        # Expired requests are ignored: the empty bay goes dark again.
        put(self.root, "run/locate.json",
            json.dumps({"bay2": qnapd.time.time() - 1}))
        os.utime(qnapd.LOCATE_FILE, (1, 1))
        leds.poll(now=1)
        self.assertEqual((self.hdd(2, "brightness"), self.hdd(2, "trigger")),
                         ("0", "none"))

    def test_locate_file_garbage_ignored(self):
        put(self.root, "run/locate.json", "[1, 2")
        self.assertEqual(qnapd.DiskLeds().locating(), {})

    def test_present_activity_error(self):
        leds = qnapd.DiskLeds(bay_activity=True)
        leds.poll(now=0)
        self.assertEqual((self.hdd(1, "brightness"), self.hdd(2, "brightness")),
                         ("1", "0"))
        put(self.root, "devices/pci0000:00/0000:00:12.0/ata1/host0/"
            "target0:0:0/0:0:0:0/block/sda/stat", "11 0 0 0 5 0 0 0 0 0 0")
        leds.poll(now=0.25)
        self.assertEqual(self.hdd(1, "trigger"), "timer")
        leds.poll(now=2)  # Idle for longer than the hold time.
        self.assertEqual((self.hdd(1, "trigger"), self.hdd(1, "brightness")),
                         ("none", "1"))
        leds.update({"sda"})
        leds.poll(now=3)
        self.assertEqual(self.hdd(1, "brightness"), "2")

    def test_usb_disks_not_a_fan_source(self):
        disk = "devices/pci0000:00/0000:00:15.0/usb2/2-1/2-1:1.0/host3/" \
            "target3:0:0/3:0:0:0/block/sdc"
        put(self.root, disk + "/removable", "0")
        link(self.root, "block/sdc", disk)
        self.assertEqual(qnapd.DiskTemps.devices(), ["sda", "sdb"])

    def test_idle_disks_not_queried(self):
        """A S.M.A.R.T. read restarts a drive's standby timer, so awake disks
        without I/O keep their last reading until IDLE_REFRESH_SECONDS."""
        queried = []

        def smartctl(cmd, **kwargs):
            queried.append(os.path.basename(cmd[-1]))
            return unittest.mock.Mock(stdout=json.dumps(
                {"temperature": {"current": 40}, "smart_status": {"passed": True}}))

        disks = qnapd.DiskTemps(60)
        with unittest.mock.patch.object(qnapd.subprocess, "run", smartctl):
            self.assertEqual(disks.get(0), [("sda", "sda", 40.0), ("sdb", "sdb", 40.0)])
            put(self.root, "devices/pci0000:00/0000:00:12.0/ata1/host0/"
                "target0:0:0/0:0:0:0/block/sda/stat", "12 0 0 0 5 0 0 0 0 0 0")
            self.assertEqual(disks.get(60), [("sda", "sda", 40.0), ("sdb", "sdb", 40.0)])
            disks.get(120)  # No I/O since: nothing queried.
            disks.get(60 + qnapd.DiskTemps.IDLE_REFRESH_SECONDS)
        # sda again after its I/O, then both on the slow refresh.
        self.assertEqual(queried, ["sda", "sdb", "sda", "sda", "sdb"])

    def test_standby_disk_reading_dropped(self):
        disks = qnapd.DiskTemps(60)
        replies = iter([{"temperature": {"current": 40}}, {}])
        with unittest.mock.patch.object(
                qnapd.subprocess, "run", lambda cmd, **kw: unittest.mock.Mock(
                    stdout=json.dumps(next(replies) if cmd[-1].endswith("sda") else {}))):
            self.assertEqual(disks.get(0), [("sda", "sda", 40.0)])
            # Idle past the refresh time and now in standby: no stale reading.
            self.assertEqual(disks.get(qnapd.DiskTemps.IDLE_REFRESH_SECONDS), [])

    def test_disk_waking_without_io_read_again(self):
        """A disk asleep at its last query is asked again next poll even
        without I/O; it may have woken through ATA pass-through commands."""
        replies = iter([(2, {}), (0, {"temperature": {"current": 40}})])

        def smartctl(cmd, **kwargs):
            code, data = next(replies) if cmd[-1].endswith("sda") else (2, {})
            return unittest.mock.Mock(returncode=code, stdout=json.dumps(data))

        disks = qnapd.DiskTemps(60)
        with unittest.mock.patch.object(qnapd.subprocess, "run", smartctl):
            self.assertEqual(disks.get(0), [])
            self.assertEqual(disks.get(60), [("sda", "sda", 40.0)])

    def test_no_software_blink_on_unverified_models(self):
        """Bays without EC hardware blink would make the kernel blink them
        in software through the EC; stay solid green instead."""
        leds = qnapd.DiskLeds()  # bay_activity off by default.
        leds.poll(now=0)
        put(self.root, "devices/pci0000:00/0000:00:12.0/ata1/host0/"
            "target0:0:0/0:0:0:0/block/sda/stat", "11 0 0 0 5 0 0 0 0 0 0")
        leds.poll(now=0.25)
        self.assertEqual((self.hdd(1, "brightness"), self.hdd(1, "trigger")),
                         ("1", "none"))
        put(self.root, "run/locate.json",
            json.dumps({"bay1": qnapd.time.time() + 600}))
        leds.poll(now=0.5)  # Locate blinks in hardware on every model.
        self.assertEqual(self.hdd(1, "trigger"), "timer")

    def test_failsafe_stops_blinking(self):
        put(self.root, "class/leds/qnap8528::hdd1/trigger", "[timer]")
        qnapd.failsafe("signal", qm2=False)
        self.assertEqual(self.hdd(1, "trigger"), "none")


class TestDiskHealth(unittest.TestCase):
    ZPOOL = """  pool: backup-store
 state: DEGRADED
config:

\tNAME           STATE     READ WRITE CKSUM
\tbackup-store   DEGRADED     0     0     0
\t  mirror-0     DEGRADED     0     0     0
\t    /dev/sda1  FAULTED      3     0     0
\t    /dev/sdb1  ONLINE       0     0     2
\t    /dev/sdc1  ONLINE       0     0     0
\t    /dev/nvme0n1p1  UNAVAIL  0     0     0
"""

    def test_zfs_faulted(self):
        self.assertEqual(qnapd.zfs_faulted(self.ZPOOL),
                         {"sda", "sdb", "nvme0n1"})

    def test_md_faulty(self):
        self.assertEqual(qnapd.md_faulty(
            "md0 : active raid1 sdb1[1](F) sda1[0]\n"), {"sdb"})

    def test_parse_smart(self):
        self.assertEqual(qnapd.parse_smart(
            {"temperature": {"current": 33}, "smart_status": {"passed": True}}),
            (33.0, True))
        # Standby: smartctl returns no data, health unknown.
        self.assertEqual(qnapd.parse_smart({"power_mode": {}}), (None, None))


class TestStorageHealth(FakeSysfs):
    ZLIST = "app-store\tONLINE\t12%\nbackup-store\tDEGRADED\t40%\n"
    ZSTATUS = """  pool: app-store
 state: ONLINE
  scan: scrub in progress since Sun Oct 18 00:24:01 2026
  pool: backup-store
 state: DEGRADED
  scan: resilver in progress since Sun Oct 18 01:00:00 2026
"""

    def test_zfs_resilver_counts_scrub_does_not(self):
        self.assertEqual(qnapd.zfs_pools(self.ZLIST, self.ZSTATUS), {
            "app-store": ("ONLINE", 12, False),
            "backup-store": ("DEGRADED", 40, True)})

    def test_md_arrays(self):
        self.assertEqual(qnapd.md_arrays(
            "Personalities : [raid1]\n"
            "md0 : active raid1 sdb1[1] sda1[0]\n"
            "      976630464 blocks super 1.2 [2/1] [U_]\n"
            "md1 : active raid1 sdd1[1] sdc1[0]\n"
            "      976630464 blocks super 1.2 [2/1] [U_]\n"
            "      [==>..................]  recovery = 12.6% (123/976)\n"
            "md2 : active raid1 sdf1[1] sde1[0]\n"
            "      976630464 blocks super 1.2 [2/2] [UU]\n"
            "      [==>..................]  check = 12.6% (123/976)\n"),
            {"md0": (True, False), "md1": (True, True), "md2": (False, False)})

    def test_state_priority(self):
        ok = {"p": ("ONLINE", 10, False)}
        self.assertEqual(qnapd.storage_state(ok, {}, {}, 95), ("ok", []))
        self.assertEqual(qnapd.storage_state(
            {"p": ("DEGRADED", 10, True)}, {}, {}, 95),
            ("rebuilding", ["p resilvering"]))
        self.assertEqual(qnapd.storage_state(
            {"p": ("DEGRADED", 10, False)}, {"md0": (False, True)}, {}, 95),
            ("degraded", ["p DEGRADED", "md0 rebuilding"]))
        self.assertEqual(qnapd.storage_state(
            ok, {"md0": (True, False)}, {"/srv/data": 97}, 95),
            ("fault", ["/srv/data 97% full", "md0 degraded"]))
        self.assertEqual(qnapd.storage_state(
            {"p": ("FAULTED", 96, False)}, {}, {}, 95),
            ("fault", ["p FAULTED", "p 96% full"]))

    def test_volume_usage_local_block_filesystems_once(self):
        usage = qnapd.volume_usage(
            "/dev/sda1 / ext4 rw 0 0\n"
            "/dev/sda1 /export/x ext4 rw 0 0\n"
            "tmpfs /run tmpfs rw 0 0\n"
            "app-store /app-store zfs rw 0 0\n")
        self.assertEqual(list(usage), ["/"])
        self.assertTrue(0 <= usage["/"] <= 100)

    def test_led_state(self):
        self.assertEqual(qnapd.status_led_state(["fan1 stalled"], "ok"), "fault")
        self.assertEqual(qnapd.status_led_state([], "fault"), "fault")
        self.assertEqual(qnapd.status_led_state([], "degraded"), "warning")
        self.assertEqual(qnapd.status_led_state([], "rebuilding"),
                         "rebuilding")
        self.assertEqual(qnapd.status_led_state([], "ok"), "ok")

    def test_rebuilding_uses_bicolour_blink(self):
        led = qnapd.StatusLed()
        led.set("rebuilding")
        self.assertEqual(get(self.root, self.led + "/blink_bicolor"), "1")
        self.assertEqual(get(self.root, self.led + "/trigger"), "none")

    def test_rebuilding_falls_back_to_red_blink(self):
        os.makedirs(os.path.join(self.root, self.led, "blink_bicolor"))
        qnapd.StatusLed().set("rebuilding")
        self.assertEqual((get(self.root, self.led + "/brightness"),
                          get(self.root, self.led + "/trigger")), ("2", "timer"))

    def test_volumefull_setting(self):
        self.assertEqual(qnapd.Settings({}).volumefull, 95)
        self.assertEqual(qnapd.Settings({"volumefull": 20}).volumefull, 50)


class TestNightBrightness(FakeSysfs):
    def settings(self, **raw):
        raw.setdefault("lednight", True)
        return qnapd.Settings(dict(ledbrightness=80, lednightbrightness=5,
                                   **raw))

    def test_hhmm(self):
        self.assertEqual(qnapd.hhmm("22:30", "00:00"), 22 * 60 + 30)
        self.assertEqual(qnapd.hhmm("7:05", "00:00"), 7 * 60 + 5)
        self.assertEqual(qnapd.hhmm("25:00", "07:00"), 7 * 60)
        self.assertEqual(qnapd.hhmm(None, "07:00"), 7 * 60)

    def test_window_across_midnight(self):
        s = self.settings()  # 22:00-07:00 by default.
        at = lambda h, m=0: qnapd.panel_brightness(s, h * 60 + m)
        self.assertEqual([at(21, 59), at(22), at(3), at(6, 59), at(7), at(12)],
                         [80, 5, 5, 5, 80, 80])

    def test_window_within_a_day_and_off(self):
        s = self.settings(lednightstart="01:00", lednightend="05:00")
        self.assertEqual([qnapd.panel_brightness(s, m) for m in (0, 60, 299, 300)],
                         [80, 5, 5, 80])
        off = self.settings(lednight=False)
        self.assertEqual(qnapd.panel_brightness(off, 23 * 60), 80)
        same = self.settings(lednightstart="22:00", lednightend="22:00")
        self.assertEqual(qnapd.panel_brightness(same, 23 * 60), 80)

    def test_daemon_writes_brightness_on_change_only(self):
        led = "class/leds/qnap8528::panel_brightness"
        put(self.root, led + "/brightness", "100")
        d = qnapd.Daemon(qnapd.Settings({"enable": True, "ledbrightness": 60}))
        d.step(now=0)
        self.assertEqual(get(self.root, led + "/brightness"), "60")
        put(self.root, led + "/brightness", "33")  # Someone else wrote it.
        d.step(now=10)
        self.assertEqual(get(self.root, led + "/brightness"), "33")


class TestNotifications(FakeSysfs):
    def setUp(self):
        super().setUp()
        self.sent = []
        patcher = unittest.mock.patch.object(
            qnapd, "send_mail", lambda subject, body: self.sent.append(subject))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_hold_then_one_mail_then_cleared(self):
        n = qnapd.Notifier(True)
        n.update({"fan1 stalled"}, now=0)
        n.update({"fan1 stalled"}, now=30)
        self.assertEqual(self.sent, [])  # Not for a 30 s glitch.
        n.update({"fan1 stalled"}, now=60)
        n.update({"fan1 stalled"}, now=120)  # No repeat.
        n.update(set(), now=130)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("fan1 stalled", self.sent[0])
        self.assertIn("back to normal", self.sent[1])

    def test_glitch_that_clears_sends_nothing(self):
        n = qnapd.Notifier(True)
        n.update({"backup-store DEGRADED"}, now=0)
        n.update(set(), now=30)
        n.update(set(), now=200)
        self.assertEqual(self.sent, [])

    def test_disabled(self):
        n = qnapd.Notifier(False)
        self.assertEqual(n.update({"x"}, now=0), (set(), set()))
        self.assertEqual(n.update({"x"}, now=60), ({"x"}, set()))
        self.assertEqual(self.sent, [])

    def test_problems(self):
        self.assertEqual(qnapd.hardware_problems(
            ["fan1 stalled"], "critical cpu temperature", {"sdb"},
            ("degraded", ["backup-store DEGRADED"])),
            {"fan1 stalled", "critical cpu temperature", "disk sdb failed",
             "backup-store DEGRADED"})
        self.assertEqual(qnapd.hardware_problems([], "curve", set(),
                                                 ("ok", [])), set())

    def test_failsafe_mails_on_crash_only(self):
        self.addCleanup(setattr, qnapd, "CONFIG_FILE", qnapd.CONFIG_FILE)
        qnapd.CONFIG_FILE = os.path.join(self.root, "qnapd.json")
        put(self.root, "qnapd.json", json.dumps({"notify": True}))
        qnapd.failsafe("success", qm2=False)
        self.assertEqual(self.sent, [])
        qnapd.failsafe("signal", qm2=False)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("stopped unexpectedly", self.sent[0])


class FakeBeeper:
    def __init__(self):
        self.beeps = []

    def beep(self, event, wait=False):
        self.beeps.append(event)


TASK = "/var/lib/openmediavault/cron.d/" \
    "userdefined-32664b22-5a9d-11ec-8834-6f00f75b23ee"


class TestButtons(FakeSysfs):
    def setUp(self):
        super().setUp()
        self.ran = []
        self.result = True
        self.real_run_task = qnapd.run_task
        patcher = unittest.mock.patch.object(
            qnapd, "run_task",
            lambda task: self.ran.append(task["script"]) or self.result)
        patcher.start()
        self.addCleanup(patcher.stop)
        led = "class/leds/qnap8528::usb"
        put(self.root, led + "/brightness", "0")
        put(self.root, led + "/trigger", "none")
        self.usb = led
        self.beeper = FakeBeeper()

    def buttons(self, **raw):
        b = qnapd.Buttons(qnapd.Settings(raw), self.beeper)
        b.DONE_SECONDS = 0
        return b

    def press(self, b, code, held, start=100.0):
        b.handle(code, 1, start)
        action = b.handle(code, 0, start + held)
        for t in threading.enumerate():
            if t.name in ("usbcopy", "reset"):
                t.join(2)
        return action

    def test_usb_copy_runs_its_task(self):
        b = self.buttons(usbcopy={"script": TASK, "user": "root"})
        self.assertEqual(self.press(b, qnapd.BTN_USBCOPY, 0.2), "usbcopy")
        self.assertEqual(self.ran, [TASK])
        self.assertEqual(get(self.root, self.usb + "/brightness"), "0")
        self.assertEqual(self.beeper.beeps, [])

    def test_usb_copy_failure_beeps_three_short(self):
        self.result = False
        b = self.buttons(usbcopy={"script": TASK})
        self.press(b, qnapd.BTN_USBCOPY, 0.2)
        self.assertEqual(self.beeper.beeps, ["usbcopy-failed"])

    def test_no_task_does_nothing(self):
        b = self.buttons()
        self.assertIsNone(self.press(b, qnapd.BTN_USBCOPY, 0.2))
        self.assertIsNone(self.press(b, qnapd.BTN_RESET, 5))
        self.assertEqual(self.ran, [])

    def test_reset_needs_a_three_second_hold(self):
        b = self.buttons(reset={"script": TASK})
        self.assertIsNone(self.press(b, qnapd.BTN_RESET, 1))
        self.assertIsNone(self.press(b, qnapd.BTN_RESET, 12))  # reserved
        self.assertEqual(self.ran, [])
        self.assertEqual(self.press(b, qnapd.BTN_RESET, 4), "reset")
        self.assertEqual(self.ran, [TASK])
        self.assertEqual(self.beeper.beeps, ["reset"])

    def test_chassis_open_mails(self):
        sent = []
        with unittest.mock.patch.object(
                qnapd, "send_mail", lambda s, b: sent.append(s)):
            b = self.buttons(notify=True)
            self.assertEqual(b.handle(qnapd.BTN_CHASSIS, 1, 0), "chassis")
        self.assertIn("chassis opened", sent[0])

    def test_task_settings_validated(self):
        s = qnapd.Settings({"usbcopy": {"script": TASK, "user": "nas"},
                            "reset": "rm -rf /"})
        self.assertEqual(s.usbcopy, {"script": TASK, "user": "nas"})
        self.assertIsNone(s.reset)
        self.assertFalse(s.beep)

    def test_run_task_rejects_other_paths(self):
        self.assertFalse(self.real_run_task({"script": "/bin/true"}))
        self.assertFalse(self.real_run_task({"script": TASK + "/../x"}))


class TestBeeps(FakeSysfs):
    def test_beeper_writes_pattern_to_pcspkr(self):
        device = os.path.join(self.root, "input",
                              "platform-pcspkr-event-spkr")
        put(self.root, "input/platform-pcspkr-event-spkr", "")
        b = qnapd.Beeper(True)
        b.SHORT = b.LONG = b.GAP = 0
        b.beep("usbcopy-failed", wait=True)
        with open(device, "rb") as f:
            data = f.read()
        events = [qnapd.INPUT_EVENT.unpack_from(data, i)[2:]
                  for i in range(0, len(data), qnapd.INPUT_EVENT.size)]
        self.assertEqual(events, [(qnapd.EV_SND, qnapd.SND_TONE, 1000),
                                  (qnapd.EV_SND, qnapd.SND_TONE, 0)] * 3)

    def test_beeper_off_or_missing_is_silent(self):
        qnapd.Beeper(False).beep("startup", wait=True)
        qnapd.Beeper(True).beep("startup", wait=True)  # no pcspkr device

    def test_fan_alarm_repeats_every_five_minutes(self):
        d = qnapd.Daemon(qnapd.Settings({"beep": True}))
        d.beeper = FakeBeeper()
        for now in (0, 10, 290, 300, 310):
            d.alarms(["fan1 not spinning"], "ok", now)
        self.assertEqual(d.beeper.beeps, ["fan-failure"] * 2)
        d.alarms([], "ok", 320)
        d.alarms(["fan1 not spinning"], "ok", 330)
        self.assertEqual(len(d.beeper.beeps), 3)

    def test_storage_beeps_on_change_not_at_start(self):
        d = qnapd.Daemon(qnapd.Settings({"beep": True}))
        d.beeper = FakeBeeper()
        d.alarms([], "degraded", 0)  # already degraded when qnapd starts
        d.alarms([], "degraded", 10)
        self.assertEqual(d.beeper.beeps, [])
        d.alarms([], "rebuilding", 20)
        d.alarms([], "ok", 30)
        d.alarms([], "fault", 40)
        self.assertEqual(d.beeper.beeps, ["storage", "storage"])


class TestHeaders(unittest.TestCase):
    def test_proxmox_kernel(self):
        self.assertEqual(qnapd.header_packages("7.0.14-24-pve"),
                         ["proxmox-headers-7.0.14-24-pve",
                          "proxmox-headers-7.0", "gcc"])

    def test_debian_kernels(self):
        self.assertEqual(qnapd.header_packages("6.12.48+deb13-amd64"),
                         ["linux-headers-6.12.48+deb13-amd64",
                          "linux-headers-amd64"])
        self.assertEqual(qnapd.header_packages("6.1.0-18-cloud-amd64")[1],
                         "linux-headers-cloud-amd64")


class TestLcd(unittest.TestCase):
    """The front LCD over a pseudo-terminal standing in for /dev/ttyS1."""

    STATUS = {
        "faults": [], "storage": {"state": "ok", "reasons": []},
        "slots": [{"label": "Bay 1", "device": "sdb"},
                  {"label": "Bay 2", "device": "sda"},
                  {"label": "SSD bay 1", "device": "sdc"},
                  {"label": "M.2 slot 1", "device": ""}],
        "rows": [
            {"type": "fan", "source": "fan", "name": "fan1",
             "label": "fan1", "value": 1018},
            {"type": "pwm", "source": "fan", "name": "pwm",
             "label": "Fan duty", "value": 19},
            {"type": "pwm", "source": "fan", "name": "cpu_fans",
             "label": "CPU fans duty", "value": 19},
            {"type": "pwm", "source": "fan", "name": "system_fans",
             "label": "System fans duty", "value": 25},
            {"type": "temperature", "source": "cpu", "name": "cpu",
             "label": "Tctl", "value": 58.4},
            {"type": "temperature", "source": "system", "name": "temp6",
             "label": "EC temp6", "value": 36.0},
            {"type": "temperature", "source": "disk", "name": "sda",
             "label": "sda", "value": 33.0},
            {"type": "temperature", "source": "disk", "name": "sdb",
             "label": "sdb", "value": 38.0},
            {"type": "temperature", "source": "disk", "name": "sdc",
             "label": "sdc", "value": 30.0},
        ]}
    EXTRAS = {"pools": [("tank", "Online, 12% used")],
              "address": ("enp1s0", "192.0.2.10"), "uptime": 270000,
              "load": "0.52 0.61 0.70", "omv": "8.8.2", "plugin": "8.0.15",
              "cpu": 12.4, "memory": (9.6 * 2 ** 30, 62.8 * 2 ** 30),
              "gpus": [{"util": 34, "used": 1.2 * 2 ** 30,
                        "total": 8 * 2 ** 30, "temp": 52.0}]}

    def setUp(self):
        self.master, slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, slave)
        self.port = os.ttyname(slave)
        self.lcd = self.make()

    def make(self, **kw):
        lcd = qnapd.Lcd(self.port, kw.pop("timeout", 60), host="gears", **kw)
        lcd.ROW_GAP = 0
        lcd.open()
        self.addCleanup(lambda: lcd.fd is not None and os.close(lcd.fd))
        lcd.extras = (0, {"pools": self.EXTRAS["pools"],
                          "address": self.EXTRAS["address"]})
        lcd.EXTRAS_SECONDS = 1e9
        lcd.metrics = lambda: {}
        lcd.status = self.STATUS
        lcd.backlight(True)
        self.sent()
        return lcd

    def sent(self):
        data = b""
        while select.select([self.master], [], [], 0.05)[0]:
            data += os.read(self.master, 4096)
        return data

    def rows(self, data):
        """The text written to each row, in order."""
        return [data[i + 4:i + 20].decode().rstrip()
                for i in range(len(data))
                if data[i:i + 2] == b"\x4d\x0c"]

    def test_default_pages(self):
        self.assertEqual(
            qnapd.lcd_pages(self.STATUS, "gears", self.EXTRAS),
            [("status", ("gears", "All OK")),
             ("temps", ("CPU 58C Case 36C", "Disks 30-38C")),
             ("fans", ("CPU fans 19%", "System fans 25%")),
             ("cpu", ("CPU 12%", "RAM 9.6G/62.8G")),
             ("gpu", ("GPU 34% 52C", "VRAM 1.2G/8.0G")),
             ("pools", ("tank", "Online, 12% used")),
             ("network", ("enp1s0", "192.0.2.10"))])
        degraded = dict(self.STATUS, storage={
            "state": "degraded", "reasons": ["tank degraded"]})
        self.assertEqual(qnapd.lcd_pages(degraded, "gears")[0][1],
                         ("gears", "tank degraded"))
        self.assertEqual(qnapd.lcd_pages(None, "gears")[0][1],
                         ("gears", "Starting"))
        self.assertEqual(qnapd.lcd_text("caf\u00e9 " + "x" * 20),
                         "caf? xxxxxxxxxxx")

    def test_optional_pages(self):
        now = time.mktime((2026, 12, 3, 23, 55, 0, 0, 0, -1))
        pages = qnapd.lcd_pages(self.STATUS, "gears", self.EXTRAS,
                                ["disks", "clock", "uptime", "system"], now)
        # Bays in slot order, packed into 16-character lines.
        self.assertEqual(pages[1:], [
            ("disks", ("B1 38 B2 33", "S1 30")),
            ("clock", ("Thu 03 Dec 2026", "23:55")),
            ("uptime", ("Up 3d 3h", "Load 0.52 0.61 0.70")),
            ("system", ("OMV 8.8.2", "QNAP plugin 8.0.15"))])
        # No GPU, no CPU figures: those pages are left out.
        self.assertEqual(qnapd.lcd_pages(self.STATUS, "gears", {},
                                         ["cpu", "gpu"]),
                         [("status", ("gears", "All OK"))])
        self.assertEqual(qnapd.pack_lines(["B1 38", "B2 33", "B3 34",
                                           "B4 35"]),
                         ["B1 38 B2 33", "B3 34 B4 35"])

    def test_select_and_enter_page_through(self):
        self.lcd.tick(0)
        self.assertEqual(self.rows(self.sent()), ["gears", "All OK"])
        self.lcd.tick(1, b"\x53\x05\x00\x02\x53\x05\x00\x00")  # Select
        self.assertEqual(self.rows(self.sent()),
                         ["CPU 58C Case 36C", "Disks 30-38C"])
        # Enter, its bytes arriving one by one: back to the first page.
        for t, b in ((2, b"\x53"), (2.1, b"\x05"), (2.2, b"\x00"),
                     (2.3, b"\x01")):
            self.lcd.tick(t, b)
        self.assertEqual(self.rows(self.sent()), ["gears", "All OK"])
        self.lcd.tick(3, b"\x53\x05\x00\x01")   # Enter wraps to the last
        self.assertEqual(self.rows(self.sent()), ["enp1s0", "192.0.2.10"])

    def test_backlight_off_after_timeout_and_press_wakes_on_start_page(self):
        lcd = self.make(pages=["temps", "network"], start="network")
        lcd.tick(0)
        self.assertEqual(self.rows(self.sent()), ["enp1s0", "192.0.2.10"])
        lcd.tick(1, b"\x53\x05\x00\x02")       # to the status page
        self.sent()
        lcd.tick(60.5)      # 60 s count from the last press (t=1)
        self.assertEqual(self.sent(), b"")
        lcd.tick(61.5)
        self.assertEqual(self.sent(), b"\x4d\x5e\x00")
        self.assertFalse(lcd.lit)
        lcd.tick(70)
        self.assertEqual(self.sent(), b"")          # stays off and quiet
        lcd.tick(80, b"\x53\x05\x00\x02")   # wake: start page, no step
        data = self.sent()
        self.assertTrue(data.startswith(b"\x4d\x5e\x01"))
        self.assertEqual(self.rows(data), ["enp1s0", "192.0.2.10"])

    def test_never_off_except_outside_its_hours(self):
        night = [False]
        lcd = self.make(timeout=0, dark=lambda: night[0])
        lcd.tick(0)
        lcd.tick(10000)
        self.assertTrue(lcd.lit)
        night[0] = True
        lcd.tick(10001)
        self.assertFalse(lcd.lit)                    # night: off
        lcd.tick(10002, b"\x53\x05\x00\x01")       # a press wakes it
        self.assertTrue(lcd.lit)
        lcd.tick(10002 + 61)
        self.assertFalse(lcd.lit)                    # for a minute
        night[0] = False
        lcd.tick(20000)
        self.assertTrue(lcd.lit)                     # morning: on again

    def test_schedule(self):
        st = qnapd.Settings({"lcdschedule": True, "lcdon": "07:00",
                             "lcdoff": "23:00"})
        self.assertFalse(qnapd.lcd_dark(st, 7 * 60))
        self.assertFalse(qnapd.lcd_dark(st, 22 * 60 + 59))
        self.assertTrue(qnapd.lcd_dark(st, 23 * 60))
        self.assertTrue(qnapd.lcd_dark(st, 3 * 60))
        st = qnapd.Settings({"lcdschedule": True, "lcdon": "18:00",
                             "lcdoff": "02:00"})   # over midnight
        self.assertFalse(qnapd.lcd_dark(st, 60))
        self.assertTrue(qnapd.lcd_dark(st, 12 * 60))
        self.assertFalse(qnapd.lcd_dark(qnapd.Settings({}), 3 * 60))

    def test_dark_hours_shorten_a_long_timeout(self):
        dark = [True]
        lcd = self.make(timeout=600, dark=lambda: dark[0])
        lcd.tick(0, b"\x53\x05\x00\x01")
        lcd.tick(59)
        self.assertTrue(lcd.lit)
        lcd.tick(61)
        self.assertFalse(lcd.lit)

    def test_cycle(self):
        lcd = self.make(cycle=10, pages=["temps"])
        lcd.tick(0)
        self.sent()
        lcd.tick(9)
        self.assertEqual(self.rows(self.sent()), [])
        lcd.tick(10)
        self.assertEqual(self.rows(self.sent()),
                         ["CPU 58C Case 36C", "Disks 30-38C"])
        lcd.tick(20)
        self.assertEqual(self.rows(self.sent()), ["gears", "All OK"])

    def test_only_changed_rows_are_rewritten(self):
        self.lcd.tick(0)
        self.sent()
        self.lcd.tick(10)
        self.assertEqual(self.sent(), b"")
        self.lcd.status = dict(self.STATUS, faults=["fan7 not spinning"])
        self.lcd.tick(20)
        self.assertEqual(self.rows(self.sent()), ["fan7 not spinning"[:16]])

    def test_cpu_usage_between_refreshes(self):
        lcd = self.make(pages=["cpu"])
        del lcd.metrics
        samples = iter([(800, 1000), (850, 1100)])
        with unittest.mock.patch.object(qnapd, "cpu_times",
                                        lambda: next(samples)), \
                unittest.mock.patch.object(qnapd, "memory_usage",
                                           lambda: (2 ** 30, 4 * 2 ** 30)):
            self.assertNotIn("cpu", lcd.metrics())
            self.assertEqual(lcd.metrics(), {"cpu": 50.0,
                                             "memory": (2 ** 30, 4 * 2 ** 30)})

    def test_nvidia_smi_output(self):
        # nvidia-open 620 on the TS-877's RTX 2000 Ada.
        with unittest.mock.patch.object(qnapd.shutil, "which",
                                        lambda name: "/usr/bin/" + name), \
                unittest.mock.patch.object(
                    qnapd, "command_output",
                    lambda cmd: "0, 2, 16380, 43.85\n1, 5, 8192, [N/A]\n"), \
                unittest.mock.patch.object(qnapd, "SYSFS", "/nonexistent"):
            gpus = qnapd.gpu_usage()
        self.assertEqual([(g["util"], round(g["total"] / 2 ** 30, 1),
                           g["temp"]) for g in gpus],
                         [(0.0, 16.0, 43.85), (1.0, 8.0, None)])
        self.assertEqual(qnapd.lcd_pages(None, "gears", {"gpus": gpus[:1]},
                                         ["gpu"])[1],
                         ("gpu", ("GPU 0% 44C", "VRAM 0.0G/16.0G")))

    def test_settings(self):
        st = qnapd.Settings({"lcdtimeout": 0, "lcddisks": True,
                             "lcdfans": False, "lcdstart": "disks",
                             "lcdcycle": 1})
        self.assertEqual(st.lcdtimeout, 0)
        self.assertIn("disks", st.lcdpages)
        self.assertNotIn("fans", st.lcdpages)
        self.assertEqual((st.lcdstart, st.lcdcycle), ("disks", 3))
        st = qnapd.Settings({"lcdstart": "fans", "lcdfans": False})
        self.assertEqual(st.lcdstart, "status")   # its page is off

    def test_finish_says_so_and_turns_off(self):
        self.lcd.finish()
        data = self.sent()
        self.assertEqual(self.rows(data), ["gears", "Fan control off"])
        self.assertTrue(data.endswith(b"\x4d\x5e\x00"))


class TestPackaging(unittest.TestCase):
    """omv-confdbadm migrate parses versions with packaging.version."""

    def test_form_defaults_match_datamodel(self):
        omv = os.path.join(HERE, os.pardir, "usr", "share", "openmediavault")
        with open(os.path.join(omv, "datamodels",
                               "conf.service.qnap.json")) as f:
            defaults = {k: v["default"] for k, v in
                        json.load(f)["properties"].items()}
        checked = 0
        pattern = os.path.join(omv, "workbench", "component.d",
                               "omv-system-qnap-*-form-page.yaml")
        for page in glob.glob(pattern):
            name = None
            for line in open(page):
                line = line.strip()
                if line.startswith("- type:"):
                    name = None
                elif line.startswith("name:"):
                    name = line.split(":", 1)[1].strip()
                elif line.startswith("value:") and name in defaults:
                    value = line.split(":", 1)[1].strip().strip('"')
                    expected = defaults[name]
                    if isinstance(expected, bool):
                        expected = "true" if expected else "false"
                    self.assertEqual(value, str(expected),
                                     "%s in %s" % (name, page))
                    checked += 1
        self.assertGreater(checked, 20)

    def test_select_options_are_value_label_pairs(self):
        # In a YAML flow list a comma inside a label splits it into more
        # items: "Quiet (slower fans, runs ...)" showed as '_("Quiet
        # (slower fans' in the Fan mode list.
        try:
            import yaml
        except ImportError:
            self.skipTest("python3-yaml not installed")
        pattern = os.path.join(HERE, os.pardir, "usr", "share",
                               "openmediavault", "workbench", "**", "*.yaml")
        checked = 0

        def walk(node, page):
            nonlocal checked
            if isinstance(node, dict):
                data = (node.get("store") or {}).get("data") \
                    if isinstance(node.get("store"), dict) else None
                for option in data or []:
                    if isinstance(option, list):
                        self.assertEqual(len(option), 2,
                                         "%s: %r" % (page, option))
                        checked += 1
                for value in node.values():
                    walk(value, page)
            elif isinstance(node, list):
                for value in node:
                    walk(value, page)

        for page in glob.glob(pattern, recursive=True):
            with open(page) as f:
                walk(yaml.safe_load(f), page)
        self.assertGreater(checked, 4)

    PEP440ISH = re.compile(r"^\d+(\.\d+)*$")

    def test_changelog_version(self):
        with open(os.path.join(HERE, os.pardir, "debian", "changelog")) as f:
            version = re.match(r"\S+ \(([^)]+)\)", f.readline()).group(1)
        self.assertRegex(version, self.PEP440ISH)

    def test_migration_versions(self):
        d = os.path.join(HERE, os.pardir, "usr", "share", "openmediavault",
                         "confdb", "migrations.d")
        for name in os.listdir(d):
            version = name.rsplit("_", 1)[1][:-len(".sh")]
            self.assertRegex(version, self.PEP440ISH, name)


class TestInfo(FakeSysfs):
    def info(self, cmdline):
        import contextlib, io
        put(self.root, "proc/cmdline", cmdline)
        os.environ["QNAPD_CMDLINE"] = os.path.join(self.root, "proc/cmdline")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            qnapd.main(["info", "--json"])
        del os.environ["QNAPD_CMDLINE"]
        return json.loads(out.getvalue())

    def test_reboot_efi_detection(self):
        self.assertTrue(self.info("BOOT_IMAGE=/vmlinuz quiet reboot=efi")
                        ["reboot_efi"])
        self.assertFalse(self.info("BOOT_IMAGE=/vmlinuz quiet")["reboot_efi"])

    def test_leds_listed(self):
        self.assertEqual(self.info("")["leds"], ["status"])

    def test_bundled_driver_packages(self):
        self.addCleanup(setattr, qnapd, "DRIVERS_DIR", qnapd.DRIVERS_DIR)
        qnapd.DRIVERS_DIR = os.path.join(self.root, "drivers")
        put(self.root, "drivers/qnap8528-dkms_1.27-1_all.deb", "")
        installed = {"qnap8528-dkms": "ii 1.24-1"}
        with unittest.mock.patch.object(
                qnapd, "command_output",
                lambda cmd: installed.get(cmd[-1], "")):
            packages = self.info("")["driver_packages"]
        self.assertEqual([(p["package"], p["bundled"], p["installed"])
                          for p in packages],
                         [("qnap8528-dkms", "1.27-1", "1.24-1")])

    def test_headers_for_the_running_kernel(self):
        self.addCleanup(setattr, qnapd, "MODULES_DIR", qnapd.MODULES_DIR)
        qnapd.MODULES_DIR = os.path.join(self.root, "modules")
        self.assertFalse(self.info("")["headers"])
        os.makedirs(os.path.join(qnapd.MODULES_DIR, os.uname().release,
                                 "build"))
        info = self.info("")
        self.assertTrue(info["headers"])
        self.assertEqual(info["kernel"], os.uname().release)
        self.assertEqual(len(info["header_packages"]), 2)

    def test_proxmox_kernel_needs_a_compiler(self):
        self.addCleanup(setattr, qnapd, "MODULES_DIR", qnapd.MODULES_DIR)
        qnapd.MODULES_DIR = os.path.join(self.root, "modules")
        release = "6.17.13-21-pve"
        os.makedirs(os.path.join(qnapd.MODULES_DIR, release, "build"))
        with unittest.mock.patch.object(qnapd.shutil, "which",
                                        lambda name: None):
            self.assertFalse(qnapd.build_ready(release))
        with unittest.mock.patch.object(qnapd.shutil, "which",
                                        lambda name: "/usr/bin/" + name):
            self.assertTrue(qnapd.build_ready(release))
        self.assertFalse(qnapd.build_ready("6.17.13-22-pve"))

    def test_model_only_from_the_drivers_own_log_lines(self):
        # The kernel logs USB descriptor strings verbatim.
        put(self.root, "kmsg",
            "[ 7.6] qnap8528 @ qnap8528_find_config: Model BP code match "
            "found, device model is TS-877\n"
            "[ 90.1] usb 1-1: Product: qnap8528 @ x: device model is "
            "TS-253D\n")
        qnapd.KERNEL_LOG_COMMANDS = (["cat", os.path.join(self.root,
                                                          "kmsg")],)
        self.assertEqual(qnapd.detected_model(), "TS-877")
        put(self.root, "kmsg", "[ 90.1] usb 1-1: Product: qnap8528 @ x: "
            "device model is TS-253D\n")
        self.assertIsNone(qnapd.detected_model())

    def test_identity_cached_for_the_boot(self):
        vpd = "devices/platform/qnap8528/vpd/"
        put(self.root, vpd + "enclosure_serial", "Q000X000000")
        put(self.root, vpd + "mainboard_date", "2021-08-13 08:49:00")
        put(self.root, vpd + "mainboard_model", "70-0Q05H0201" + "\0" * 20)
        put(self.root, "class/dmi/id/bios_version", "Q04WAR09\n")
        put(self.root, "kmsg", "[ 7.6] qnap8528 @ qnap8528_find_config: "
            "Model BP code match found, device model is TS-253D\n")
        qnapd.IDENTITY_FILE = os.path.join(self.root, "identity.json")
        qnapd.KERNEL_LOG_COMMANDS = (["cat", os.path.join(self.root,
                                                          "kmsg")],)
        info = self.info("")
        self.assertEqual(info["model"], "TS-253D")
        self.assertEqual(info["serial"], "Q000X000000")
        self.assertEqual(info["manufactured"], "2021-08-13")
        self.assertEqual(info["mainboard_model"], "70-0Q05H0201")
        self.assertEqual(info["bios_version"], "Q04WAR09")
        # Second call comes from the cache, not the (slow) VPD.
        os.remove(os.path.join(self.root, vpd + "enclosure_serial"))
        self.assertEqual(self.info("")["serial"], "Q000X000000")


_loader = importlib.machinery.SourceFileLoader(
    "model_test", os.path.join(HERE, os.pardir, "tools", "model-test.py"))
_spec = importlib.util.spec_from_loader("model_test", _loader)
model_test = importlib.util.module_from_spec(_spec)
_loader.exec_module(model_test)


class TestModelReport(unittest.TestCase):
    """tools/model-test.py: what reaches a public issue."""

    def test_redact(self):
        text = model_test.redact(
            "host cogs, cogs-backup, serial=Q000X000000, Serial Number: ABC1\n"
            "mac 24:5e:be:00:11:22, ip 192.0.2.7, kernel 6.17.2-1-pve, "
            "board QY47A", {"cogs", "QY47-SECRET"})
        self.assertEqual(text,
            "host [redacted], cogs-backup, serial=[redacted], Serial Number: "
            "[redacted]\nmac [mac], ip [ip], kernel 6.17.2-1-pve, board QY47A")

    def test_placeholder_serials_not_secret(self):
        # Seen on a TS-253D: every DMI serial reads "Default string".
        self.assertEqual([v for v in ("Default string", "None", "0000-0000",
                                      "Q000X000000", "S4EUNX0N000000Z")
                          if model_test.is_secret(v)],
                         ["Q000X000000", "S4EUNX0N000000Z"])

    def test_drop_serials(self):
        self.assertEqual(model_test.drop_serials(
            {"model": "TS-253D", "serial": "Q0", "qm2": [{"serial": "x", "pci": "p"}]}),
            {"model": "TS-253D", "qm2": [{"pci": "p"}]})

    def test_disk_attachment(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        model_test.SYS = root
        for dev, path in (
                ("sda", "pci0000:00/0000:00:12.0/ata1/host0/target0:0:0/0:0:0:0"),
                ("sdc", "pci0000:00/0000:00:15.0/usb2/2-1/2-1:1.0/host3/"
                        "target3:0:0/3:0:0:0"),
                ("nvme0n1", "pci0000:00/0000:00:1c.0/0000:01:00.0/0000:02:01.0/"
                            "0000:03:00.0/nvme/nvme0")):
            disk = "devices/%s/block/%s" % (path, dev)
            put(root, disk + "/size", "1953525168")
            link(root, "block/" + dev, disk)
        rows = {d["device"]: d for d in model_test.disks()}
        self.assertEqual({k: v["attached"] for k, v in rows.items()},
                         {"sda": "sata port 1", "sdc": "usb", "nvme0n1": "nvme"})
        self.assertEqual(rows["nvme0n1"]["pci"],
                         "0000:00:1c.0 > 0000:01:00.0 > 0000:02:01.0 > 0000:03:00.0")
        self.assertEqual(rows["sda"]["size_gb"], 1000)


if __name__ == "__main__":
    unittest.main()
