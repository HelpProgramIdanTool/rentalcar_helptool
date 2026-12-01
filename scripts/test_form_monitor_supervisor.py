from unittest.mock import Mock, patch
from django.test import SimpleTestCase
from scripts.run_render import main


class FormMonitorSupervisorTests(SimpleTestCase):
    def test_monitor_failure_restarts_only_monitor_and_leaves_web_running(self):
        web, failed, restarted = Mock(), Mock(), Mock()
        web.poll.return_value = None
        failed.poll.return_value = 1
        restarted.poll.return_value = None
        def sleep(seconds):
            if seconds == 1:
                # End the test after one successful supervisor cycle.
                raise KeyboardInterrupt
        with patch.dict('os.environ', {'BACKUP_ENABLED':'0'}), patch('scripts.run_render.signal.signal'), \
             patch('scripts.run_render.subprocess.Popen', side_effect=[web, failed, restarted]) as start, \
             patch('scripts.run_render.time.sleep', side_effect=sleep), patch('builtins.print'):
            with self.assertRaises(KeyboardInterrupt):
                main()
        self.assertEqual(start.call_count, 3)
        self.assertIn('gunicorn', start.call_args_list[0].args[0])
        self.assertEqual(start.call_args_list[1].args[0], start.call_args_list[2].args[0])
        self.assertEqual(web.terminate.call_count, 1)  # Graceful final cleanup, not monitor failure.
