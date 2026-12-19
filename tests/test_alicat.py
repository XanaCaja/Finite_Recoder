import math
import unittest
from unittest.mock import Mock

from alicat import AlicatConfig, AlicatWorker, parse_response


class TestAlicatProtocol(unittest.TestCase):
    def test_meter_fields_and_optional_controller_fields(self):
        meter = parse_response(b'A +13.542 +24.57 +16.667 +15.444 N2\r', 'A')
        controller = parse_response(b'A +014.70 +025.00 +02.004 -02.005 2.004 +0.063 C-25\r', 'A')
        self.assertEqual((meter.volume, meter.mass), (16.667, 15.444))
        self.assertEqual((controller.volume, controller.mass), (2.004, -2.005))

    def test_out_of_range_and_wrong_device(self):
        reading = parse_response(b'A +14.70 +25.00 +2.00 +2.01 Air MOV\r', 'A')
        self.assertEqual(reading.volume, 2.0)
        self.assertTrue(math.isnan(reading.mass))
        for invalid in (b'B 14.7 25 2 2 Air', b'A 14.7 25 NaN 2 Air', b'A 14.7 25 2 Air'):
            with self.assertRaises(ValueError):
                parse_response(invalid, 'A')

    def test_echo_is_skipped_and_unterminated_frame_is_rejected(self):
        worker = AlicatWorker(AlicatConfig(port='COM1', unit_id='C'))
        request = worker.config.request()
        self.assertEqual(request, b'C\r')
        connection = Mock()
        connection.read_until.side_effect = [b'C\r', b'\nC 14.7 25 2 3 Air\r']
        self.assertEqual(worker.read_response(connection, request).mass, 3.0)
        connection.read_until.side_effect = None
        connection.read_until.return_value = b'C 14.7 25 2 3 Air'
        with self.assertRaises(TimeoutError):
            worker.read_response(connection, request)


if __name__ == '__main__':
    unittest.main()
