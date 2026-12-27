"""Unit tests for CMSIS-SVD parser against real STM32CubeCLT SVD files."""

import unittest

from backend.svd_parser import SVDParser, discover_svd_files


class TestSVDParser(unittest.TestCase):
    def test_discover_and_parse_real_stm32_svd(self):
        files = discover_svd_files()
        if not files:
            self.skipTest("No local STM32CubeCLT SVD files installed in this environment")

        target = next((f for f in files if "STM32F407" in f["name"]), files[0])
        parsed = SVDParser(target["path"]).parse()
        self.assertTrue(parsed["device"])
        self.assertGreater(len(parsed["peripherals"]), 10)

        names = {p["name"] for p in parsed["peripherals"]}
        self.assertTrue("GPIOA" in names or "TIM1" in names)

        # Ensure derivedFrom peripherals inherited registers cleanly
        gpio = next((p for p in parsed["peripherals"] if p["name"] == "GPIOB"), None)
        if gpio is not None:
            self.assertGreater(len(gpio["registers"]), 0)
            self.assertTrue(gpio["registers"][0]["name"].startswith("GPIOB->"))

        # Check bitfield parsing
        with_fields = [
            r for p in parsed["peripherals"] for r in p["registers"] if r["fields"]
        ]
        self.assertGreater(len(with_fields), 0)
        f0 = with_fields[0]["fields"][0]
        self.assertIn("bitOffset", f0)
        self.assertIn("bitWidth", f0)

        import json
        g4 = next((f for f in files if "STM32G431" in f["name"].upper()), None)
        if g4 is not None:
            g4_data = SVDParser(g4["path"]).parse()
            raw = json.dumps({"type": "svd_peripherals", **g4_data})
            self.assertLess(len(raw), 1_400_000)

    def test_forward_derived_from_and_cluster_and_read_action(self):
        import tempfile, os
        xml = """<device><name>TESTMCU</name><peripherals>
          <peripheral derivedFrom="TIM_BASE"><name>TIM2</name><baseAddress>0x40000000</baseAddress></peripheral>
          <peripheral><name>TIM_BASE</name><baseAddress>0x40010000</baseAddress>
            <registers>
              <register><name>DR</name><addressOffset>0x0</addressOffset><readAction>clear</readAction></register>
              <cluster><name>CH%s</name><dim>2</dim><dimIncrement>4</dimIncrement><dimIndex>0,1</dimIndex><addressOffset>0x10</addressOffset>
                <register><name>CCR</name><addressOffset>0x0</addressOffset></register>
              </cluster>
            </registers>
          </peripheral>
        </peripherals></device>"""
        with tempfile.NamedTemporaryFile("w", suffix=".svd", delete=False, encoding="utf-8") as tf:
            tf.write(xml)
            path = tf.name
        try:
            parsed = SVDParser(path).parse()
            tim2 = next(p for p in parsed["peripherals"] if p["name"] == "TIM2")
            rnames = [r["shortName"] for r in tim2["registers"]]
            self.assertEqual(rnames, ["DR", "CH0_CCR", "CH1_CCR"])
            self.assertEqual(tim2["registers"][0].get("readAction"), "clear")
            self.assertEqual(tim2["registers"][2]["address"], "0x40000014")
        finally:
            os.unlink(path)

    def test_discover_svd_via_env_dir(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            svd_path = Path(tmpdir) / "MY_TEST_MCU.svd"
            svd_path.write_text("<device><name>MY_TEST_MCU</name><peripherals/></device>", encoding="utf-8")
            with patch.dict(os.environ, {"CORTEXSCOPE_SVD_DIR": tmpdir}):
                files = discover_svd_files()
            self.assertTrue(any(f["name"] == "MY_TEST_MCU" and f["path"] == str(svd_path) for f in files))

    def test_register_derived_from_inherits_safety(self):
        import os
        import tempfile

        svd_xml = """<device>
          <name>DERIVED_REG_MCU</name>
          <peripherals>
            <peripheral>
              <name>UART1</name>
              <baseAddress>0x40013800</baseAddress>
              <registers>
                <register>
                  <name>SR</name>
                  <addressOffset>0x00</addressOffset>
                  <size>8</size>
                  <access>read-only</access>
                  <readAction>clear</readAction>
                  <fields>
                    <field><name>RXNE</name><bitOffset>5</bitOffset><bitWidth>1</bitWidth></field>
                  </fields>
                </register>
                <register derivedFrom="SR">
                  <name>SR_COPY</name>
                  <addressOffset>0x04</addressOffset>
                </register>
              </registers>
            </peripheral>
          </peripherals>
        </device>"""
        with tempfile.NamedTemporaryFile("w", suffix=".svd", delete=False, encoding="utf-8") as fh:
            fh.write(svd_xml)
            path = fh.name
        try:
            parsed = SVDParser(path).parse()
            uart1 = next(p for p in parsed["peripherals"] if p["name"] == "UART1")
            sr_copy = next(r for r in uart1["registers"] if r["shortName"] == "SR_COPY")
            self.assertEqual(sr_copy["size"], 1)
            self.assertEqual(sr_copy["type"], "uint8")
            self.assertEqual(sr_copy["access"], "read-only")
            self.assertEqual(sr_copy.get("readAction"), "clear")
            self.assertEqual(len(sr_copy["fields"]), 1)
            self.assertEqual(sr_copy["fields"][0]["name"], "RXNE")
        finally:
            os.unlink(path)

    def test_discover_svd_keil_pack_layout(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            if os.name == "nt":
                svd_file = Path(tmpdir) / "Arm" / "Packs" / "GigaDevice" / "GD32F4xx_DFP" / "3.0.0" / "SVD" / "GD32F4xx.svd"
                svd_file.parent.mkdir(parents=True)
                svd_file.write_text("<device><name>GD32F4xx</name><peripherals/></device>", encoding="utf-8")
                with patch.dict(os.environ, {"LOCALAPPDATA": tmpdir}):
                    files = discover_svd_files()
            else:
                svd_file = Path(tmpdir) / ".cache" / "arm" / "packs" / "GigaDevice" / "GD32F4xx_DFP" / "3.0.0" / "SVD" / "GD32F4xx.svd"
                svd_file.parent.mkdir(parents=True)
                svd_file.write_text("<device><name>GD32F4xx</name><peripherals/></device>", encoding="utf-8")
                with patch.object(Path, "home", return_value=Path(tmpdir)):
                    files = discover_svd_files()
            self.assertTrue(any(f["name"] == "GD32F4xx" and f["path"] == str(svd_file) for f in files))


if __name__ == "__main__":
    unittest.main()
