import io
import os
import sys
import contextlib
import struct
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import k585 as K  # noqa: E402
from k585_mock import MockKeyboard  # noqa: E402


def run_cli(dev, *argv):
    """Run a CLI command against a given (persistent) mock device."""
    args = K.build_parser().parse_args(list(argv))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = K.COMMANDS[args.command](args, dev)
    return rc, out.getvalue()


class PacketTests(unittest.TestCase):
    def test_packet_layout_matches_windows_app(self):
        # From the disassembly: begin = report 4, checksum of bytes 3..63, cmd 1.
        self.assertEqual(K.build_packet(K.CMD_BEGIN)[:8], bytes([4, 1, 0, 1, 0, 0, 0, 0]))
        # Read info: cmd 3, len 0x2c -> dword 0x2c03 at byte 3, checksum 0x2f.
        self.assertEqual(K.build_packet(K.CMD_READ_INFO, 0x2C, 0)[:8], bytes([4, 0x2F, 0, 3, 0x2C, 0, 0, 0]))
        p = K.build_packet(K.CMD_WRITE_CONFIG, 3, 0x2A * 2 + 5, b"\xff\x80\x00")
        self.assertEqual(p[3:11], bytes([6, 3, 0x59, 0, 0, 0xFF, 0x80, 0]))
        self.assertEqual(p[1] | p[2] << 8, sum(p[3:]))
        self.assertEqual(len(p), 64)

    def test_checksum_16bit(self):
        p = K.build_packet(K.CMD_WRITE_MACROS, 56, 0x300, bytes([0xFF]) * 56)
        self.assertEqual(p[1] | p[2] << 8, (0x0A + 56 + 0x03 + 0xFF * 56) & 0xFFFF)


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockKeyboard()
        self.dev = K.K585(self.mock)

    def test_info(self):
        self.assertEqual(self.dev.active_profile(), 0)
        self.assertEqual(self.dev.macro_capacity(), 1024)
        self.assertIn(20, self.dev.supported_modes())

    def test_profile_switch_writes_info_byte_10(self):
        self.dev.set_active_profile(2)
        self.assertEqual(self.mock.info[10], 2)
        self.assertEqual(self.dev.active_profile(), 2)
        self.assertEqual(self.mock.log[-2][3], K.CMD_WRITE_INFO)

    def test_lighting_offsets(self):
        self.dev.set_lighting(1, mode=6, brightness=2, speed=3, direction=True,
                              color=(1, 2, 3), random=False, report_rate=500)
        base = K.PROFILE_STRIDE
        cfg = self.mock.config[base:base + K.PROFILE_STRIDE]
        self.assertEqual(cfg[0], 6)
        self.assertEqual(cfg[1], 2)
        self.assertEqual(cfg[2], 3)
        self.assertEqual(cfg[3], 0xFF)
        self.assertEqual(cfg[4], 0)
        self.assertEqual(bytes(cfg[5:8]), b"\x01\x02\x03")
        self.assertEqual(cfg[0x0F], 2)
        # profile 0 untouched
        self.assertEqual(self.mock.config[0], 5)
        self.assertEqual(self.mock.log[0][3], K.CMD_BEGIN)
        self.assertEqual(self.mock.log[-1][3], K.CMD_END)
        self.assertEqual(self.dev.read_config(1), cfg)

    def test_lighting_validation(self):
        with self.assertRaises(ValueError):
            self.dev.set_lighting(0, brightness=5)
        with self.assertRaises(ValueError):
            self.dev.set_lighting(0, speed=4)
        with self.assertRaises(ValueError):
            self.dev.set_lighting(0, report_rate=300)
        with self.assertRaises(ValueError):
            self.dev.set_lighting(4, mode=1)

    def test_colors_chunking_and_offset(self):
        cols = bytearray(K.COLOR_SLOTS * 3)
        cols[K.K585_LEDS["w"] * 3:K.K585_LEDS["w"] * 3 + 3] = b"\xff\x00\x00"
        self.dev.write_colors(3, bytes(cols))
        writes = [p for p in self.mock.log if p[3] == K.CMD_WRITE_COLORS]
        self.assertEqual(len(writes), 8)                    # 144 slots / 18 per packet
        self.assertTrue(all(p[4] == 54 for p in writes))    # 0x36 bytes each, like the app
        offs = [p[5] | p[6] << 8 for p in writes]
        self.assertEqual(offs, [3 * 0x200 + i * 54 for i in range(8)])
        w = 3 * 0x200 + K.K585_LEDS["w"] * 3
        self.assertEqual(bytes(self.mock.colors[w:w + 3]), b"\xff\x00\x00")
        self.assertEqual(self.dev.read_colors(3), cols)

    def test_keymap_roundtrip_both_models(self):
        for size, stride in ((0x17A, 0x17A), (0x180, 0x200)):
            mock = MockKeyboard(size, stride)
            vidpid = (0x0C45, 0x5004) if size == 0x17A else (0x320F, 0x5000)
            dev = K.K585(mock, *vidpid)
            km = dev.read_keymap(2)
            self.assertEqual(len(km), size)
            km[0:3] = b"\x02\x02\x05"
            dev.write_keymap(2, bytes(km))
            self.assertEqual(bytes(mock.keymaps[2 * stride:2 * stride + 3]), b"\x02\x02\x05")
            writes = [p for p in mock.log if p[3] == K.CMD_WRITE_KEYMAP]
            self.assertEqual(sum(p[4] for p in writes), size)
            self.assertEqual(writes[0][5] | writes[0][6] << 8, 2 * stride)

    def test_never_sends_dangerous_commands(self):
        run_cli(self.dev, "dump")
        self.assertFalse({p[3] for p in self.mock.log} & {0x0B, 0x0C, 0x0D, 0x0E, 0xEE})


class EncodingTests(unittest.TestCase):
    def test_targets(self):
        self.assertEqual(K.encode_target("b"), b"\x02\x02\x05")
        self.assertEqual(K.encode_target("LCtrl"), b"\x02\x01\x01")
        self.assertEqual(K.encode_target("lctrl+lshift"), b"\x02\x01\x03")
        self.assertEqual(K.encode_target("mouse:right"), b"\x01\x01\x02")
        self.assertEqual(K.encode_target("wheel:down"), b"\x01\x05\xff")
        self.assertEqual(K.encode_target("media:playpause"), b"\x03\xcd\x00")
        self.assertEqual(K.encode_target("media:mediaplayer"), b"\x03\x83\x01")
        self.assertEqual(K.encode_target("macro:2"), b"\x05\x01\x02")
        self.assertEqual(K.encode_target("disable"), b"\x00\x00\x00")
        for t in ("b", "lctrl", "mouse:right", "wheel:down", "media:playpause", "macro:2", "disabled"):
            self.assertEqual(K.describe_entry(K.encode_target(t)), t)
        with self.assertRaises(ValueError):
            K.encode_target("nosuchkey")

    def test_colors_and_modes(self):
        self.assertEqual(K.parse_color("#FF8000"), (255, 128, 0))
        self.assertEqual(K.parse_color("1,2,3"), (1, 2, 3))
        self.assertEqual(K.parse_color("red"), (255, 0, 0))
        self.assertEqual(K.parse_mode("static"), 6)
        self.assertEqual(K.parse_mode("coastal"), 20)
        self.assertEqual(K.parse_mode("17"), 17)

    def test_led_map(self):
        self.assertEqual(len(K.K585_LEDS), 42)                 # K585 has 42 keys
        self.assertEqual(len(set(K.K585_LEDS.values())), 42)   # no duplicate LEDs
        self.assertEqual(set(K.K585_LEDS), set(K.K585_GEOMETRY))
        self.assertTrue(all(v < K.COLOR_SLOTS for v in K.K585_LEDS.values()))

    def test_macro_roundtrip(self):
        acts = K.parse_macro_script("down:lctrl tap:c/30 up:lctrl text:hi tap:mouse:left tap:wheel:up delay:200 tap:media:volup")
        m = [K.Macro("copy", 3, acts), K.Macro("x", 1, K.parse_macro_script("tap:x"))]
        data = K.encode_macros(m)
        self.assertEqual(struct.unpack_from("<HHHH", data), (0x55AA, len(data), 2, 1))
        self.assertEqual(struct.unpack_from("<H", data, 16)[0], 20)  # first macro after header+offsets
        back = K.decode_macros(data + bytes(100))
        self.assertEqual([x.name for x in back], ["copy", "x"])
        self.assertEqual(back[0].cycles, 3)
        self.assertEqual([a.describe() for a in back[0].actions],
                         [a.describe() for a in acts])
        first = struct.unpack_from("<H", data, 20 + 4)[0]
        self.assertEqual(first, 0x8000 | 0x2000 | 1)     # press flag, keyboard, 10 ms
        release = struct.unpack_from("<H", data, 20 + 4 + 4 * 2)[0]   # "up:c" step
        self.assertEqual(release & 0x8000, 0)
        self.assertEqual(data[20 + 6:20 + 8], b"\x01\x01")  # modifier lctrl
        self.assertEqual(back[0].actions[-2].delay_ms, 200)   # pause before media press
        self.assertEqual(back[0].actions[-1].delay_ms, 10)
        with self.assertRaises(ValueError):
            K.parse_macro_script("tap:a delay:100")
        nameless = K.encode_macros(m, with_names=False)
        self.assertLess(len(nameless), len(data))
        self.assertEqual(K.decode_macros(nameless)[0].name, "")


class CliTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockKeyboard()
        self.dev = K.K585(self.mock)

    def test_light_and_info(self):
        run_cli(self.dev, "light", "-p", "2", "-m", "static", "-c", "00ff00", "-b", "1")
        rc, out = run_cli(self.dev, "info")
        self.assertEqual(rc, 0)
        self.assertIn("Profile 2:\n  mode=static brightness=1", out)
        self.assertIn("colour=#00ff00", out)

    def test_light_rejects_unsupported_mode(self):
        with self.assertRaises(K.K585Error):
            run_cli(self.dev, "light", "-m", "21")
        run_cli(self.dev, "light", "-m", "21", "--force")
        self.assertEqual(self.mock.config[0], 21)

    def test_rate_profile(self):
        run_cli(self.dev, "rate", "250")
        self.assertEqual(self.mock.config[0x0F], 1)
        run_cli(self.dev, "profile", "4")
        self.assertEqual(self.mock.info[10], 3)
        run_cli(self.dev, "rate", "125")                 # now goes to active profile 4
        self.assertEqual(self.mock.config[3 * 0x2A + 0x0F], 0)

    def test_remap_and_reset(self):
        run_cli(self.dev, "remap", "capslock", "lctrl")
        slot = K.K585_LEDS["capslock"]  # in the mock, slot == LED index
        self.assertEqual(bytes(self.mock.keymaps[slot * 3:slot * 3 + 3]), b"\x02\x01\x01")
        run_cli(self.dev, "remap", "g1", "media:volup", "-p", "2")
        g1 = 0x17A + K.K585_LEDS["g1"] * 3
        self.assertEqual(bytes(self.mock.keymaps[g1:g1 + 3]), b"\x03\xe9\x00")
        rc, out = run_cli(self.dev, "keys")
        self.assertIn("capslock         -> lctrl   *remapped*", out)
        run_cli(self.dev, "remap", "capslock", "default")
        self.assertEqual(bytes(self.mock.keymaps[slot * 3:slot * 3 + 3]), b"\x02\x02\x39")
        run_cli(self.dev, "reset-keys", "-p", "2")
        self.assertEqual(bytes(self.mock.keymaps[g1:g1 + 3]), b"\x06\xa2\x01")

    def test_perkey(self):
        run_cli(self.dev, "perkey", "--all", "010101", "--set", "w,a,s,d=ff0000", "--activate")
        for k in "wasd":
            i = K.K585_LEDS[k] * 3
            self.assertEqual(bytes(self.mock.colors[i:i + 3]), b"\xff\x00\x00")
        i = K.K585_LEDS["esc"] * 3
        self.assertEqual(bytes(self.mock.colors[i:i + 3]), b"\x01\x01\x01")
        self.assertEqual(self.mock.config[0], 20)
        rc, out = run_cli(self.dev, "perkey", "--show")
        self.assertIn("w         #18  ff0000", out)

    def test_macros(self):
        run_cli(self.dev, "macro", "add", "copy", "down:lctrl tap:c up:lctrl")
        run_cli(self.dev, "macro", "add", "hello", "text:hello", "--cycles", "2")
        rc, out = run_cli(self.dev, "macro", "list")
        self.assertIn("macro:0  copy  cycles=1", out)
        self.assertIn("macro:1  hello  cycles=2", out)
        run_cli(self.dev, "remap", "g2", "macro:1")
        run_cli(self.dev, "macro", "delete", "0")
        rc, out = run_cli(self.dev, "macro", "list")
        self.assertIn("macro:0  hello", out)
        with self.assertRaises(K.K585Error):  # too big for 1 KiB
            run_cli(self.dev, "macro", "add", "big", "text:" + "a" * 400)


class DiscoveryTests(unittest.TestCase):
    def test_find_devices_with_fake_sysfs(self):
        import tempfile
        root = tempfile.mkdtemp()
        # vendor interface: Usage Page 0xFF1C, Usage 0x92 (long form 06 1c ff, 09 92)
        vendor_desc = bytes.fromhex("06 1c ff 09 92 a1 01 85 04 15 00 26 ff 00 75 08 95 3f 09 00 b1 02 c0")
        kbd_desc = bytes.fromhex("05 01 09 06 a1 01 05 07 19 e0 29 e7 c0")
        for name, hid, desc in (("hidraw0", "0003:00000C45:00005004", kbd_desc),
                                ("hidraw1", "0003:00000C45:00005004", vendor_desc),
                                ("hidraw2", "0003:0000046D:0000C077", vendor_desc)):
            d = os.path.join(root, name, "device")
            os.makedirs(d)
            with open(os.path.join(d, "uevent"), "w") as f:
                f.write(f"DRIVER=hid-generic\nHID_ID={hid}\nHID_NAME=SONiX USB DEVICE\n")
            with open(os.path.join(d, "report_descriptor"), "wb") as f:
                f.write(desc)
        found = K.find_devices(root)
        self.assertEqual([d.path for d in found], ["/dev/hidraw1"])
        self.assertEqual((found[0].vid, found[0].pid), (0x0C45, 0x5004))

    def test_descriptor_parser(self):
        self.assertTrue(K._descriptor_has_vendor_page(bytes.fromhex("06 1c ff 09 92")))
        self.assertFalse(K._descriptor_has_vendor_page(bytes.fromhex("06 00 ff 09 01 05 01")))
        # 0x1c 0xff appearing as data of another item must not match
        self.assertFalse(K._descriptor_has_vendor_page(bytes.fromhex("26 1c ff 05 01")))


if __name__ == "__main__":
    unittest.main()
