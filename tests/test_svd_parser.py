"""Unit tests for CMSIS-SVD parser against real STM32CubeCLT SVD files."""

import unittest

from backend.svd_parser import SVDParser, discover_svd_files


class TestSVDParser(unittest.TestCase):
    def test_discover_and_parse_real_stm32_svd(self):
        files = discover_svd_files()
        self.assertGreater(len(files), 0, "Expected STM32CubeCLT SVD files to be discovered")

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


if __name__ == "__main__":
    unittest.main()
