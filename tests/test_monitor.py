import math
import unittest
from unittest.mock import Mock, call
from monitor import parse_monitor, Worker


class RecorderFake:
    def __init__(self):
        self.commands = []
        self.rate = '2000'
        self.tdiv = '0.1'

    def query(self, command):
        return {':ACQUIRE:SMODE?': 'SCOPE', ':TIMEBASE:SRATE?': self.rate, ':TIMEBASE:TDIV?': self.tdiv,
                ':ACQUIRE:RLENGTH?': '25000000'}[command]

    query_checked = query

    def require_idle(self):
        self.commands.append('idle')

    def write(self, command):
        self.commands.append(command)
        if command.startswith(':TIMEBASE:TDIV '):
            self.rate = '1000'
            self.tdiv = command.split()[-1]
        elif command.startswith(':TIMEBASE:SRATE '):
            self.rate = command.split()[-1]


class Tests(unittest.TestCase):
    def test_monitor_selection_keeps_column_mapping_and_skips_unchecked(self):
        recorder = Mock()
        recorder.query.side_effect = ['1.2', '6.5']
        worker = Worker('')
        worker.execute(recorder, 'monitor_channels', ('1,2', '4,1'))
        values = worker.read_monitor(recorder)
        self.assertEqual(len(values), 8)
        self.assertEqual((values[1], values[6]), (1.2, 6.5))
        self.assertTrue(all(math.isnan(values[i]) for i in (0, 2, 3, 4, 5, 7)))
        self.assertEqual(recorder.query.call_args_list, [call(':MONITOR:ASEND:CHANNEL1:SCHANNEL2?'),
                                                          call(':MONITOR:ASEND:CHANNEL4:SCHANNEL1?')])
        recorder.reset_mock()
        worker.execute(recorder, 'monitor_channels', ())
        self.assertTrue(all(math.isnan(value) for value in worker.read_monitor(recorder)))
        recorder.query.assert_not_called()

    def test_numeric_and_unavailable(self):
        self.assertEqual(parse_monitor('" +1.23E-3 "'), 0.00123)
        self.assertTrue(math.isnan(parse_monitor('OFF')))
        self.assertTrue(math.isnan(parse_monitor('9.9E37')))
        with self.assertRaises(ValueError):
            parse_monitor('CH1 123 V')

    def test_scope_does_not_send_recorder_commands(self):
        recorder = RecorderFake()
        Worker('').execute(recorder, 'acquire', ('SCOPE', 2000, 10, 0.1))
        self.assertEqual(recorder.commands, ['idle', ':TIMEBASE:TDIV 0.1', ':TIMEBASE:SRATE 2000'])

    def test_scope_hour_preset_uses_keyword_and_reports_record_length(self):
        recorder = RecorderFake()
        worker = Worker('')
        updates = []
        worker.sampling.connect(updates.append)
        worker.execute(recorder, 'acquire', ('SCOPE', 20, None, 12 * 3600))
        self.assertEqual(recorder.commands, ['idle', ':TIMEBASE:TDIV HOUR12', ':TIMEBASE:SRATE 20'])
        self.assertEqual(updates, [{'mode': 'SCOPE', 'rate': 20, 'tdiv': 43200, 'record_length': 25000000}])

    def test_scope_reports_the_settings_used_when_instrument_changes_the_combination(self):
        recorder = RecorderFake()
        recorder.query_checked = lambda command: '1000' if command == ':TIMEBASE:SRATE?' else recorder.query(command)
        worker = Worker('')
        updates = []
        worker.sampling.connect(updates.append)
        with self.assertRaisesRegex(ValueError, '仪器采用 1000 S/s'):
            worker.execute(recorder, 'acquire', ('SCOPE', 2000, None, 0.1))
        self.assertEqual(updates[0]['rate'], 1000)

    def test_mode_mismatch_does_not_write(self):
        recorder = RecorderFake()
        with self.assertRaises(ValueError):
            Worker('').execute(recorder, 'acquire', ('RECORDER', 2000, 10, 0.1))
        self.assertEqual(recorder.commands, [])


if __name__ == '__main__':
    unittest.main()
