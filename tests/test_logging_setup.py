"""Unit tests for unified standard-library logging initialization."""

from __future__ import annotations

import logging
import unittest
from unittest import mock

from studio import logging_setup


class LoggingSetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._root = logging.getLogger()
        self._orig_handlers = list(self._root.handlers)
        self._orig_level = self._root.level
        self._orig_configured = logging_setup._configured

    def tearDown(self) -> None:
        for handler in list(self._root.handlers):
            if handler not in self._orig_handlers:
                self._root.removeHandler(handler)
                handler.close()
        self._root.handlers[:] = self._orig_handlers
        self._root.setLevel(self._orig_level)
        logging_setup._configured = self._orig_configured

    def test_configure_logging_applies_dict_config_once_unless_forced(self) -> None:
        logging_setup._configured = False
        level = logging_setup.configure_logging(level="debug", force=True)
        self.assertEqual(level, "DEBUG")
        self.assertEqual(self._root.level, logging.DEBUG)
        self.assertTrue(self._root.handlers)

        # Without force=True, a second call is idempotent and does not reconfigure root level.
        second = logging_setup.configure_logging(level="ERROR", force=False)
        self.assertEqual(second, "ERROR")
        self.assertEqual(self._root.level, logging.DEBUG)

        # With force=True, root level updates.
        third = logging_setup.configure_logging(level="WARNING", force=True)
        self.assertEqual(third, "WARNING")
        self.assertEqual(self._root.level, logging.WARNING)

    def test_resolve_log_level_reads_env_and_rejects_invalid_values(self) -> None:
        with mock.patch.dict("os.environ", {logging_setup.LOG_LEVEL_ENV_VAR: "warning"}):
            self.assertEqual(logging_setup.resolve_log_level(), "WARNING")
        with self.assertRaises(ValueError):
            logging_setup.resolve_log_level("VERBOSE")

    def test_server_uses_standard_module_logger(self) -> None:
        from studio.server import LOGGER as logger

        self.assertEqual(logger.name, "studio.server")
        self.assertIs(logger, logging.getLogger("studio.server"))
        with self.assertLogs(logger, level="INFO") as captured:
            logger.info("logging configured")
        self.assertEqual(captured.output, ["INFO:studio.server:logging configured"])


if __name__ == "__main__":
    unittest.main()
