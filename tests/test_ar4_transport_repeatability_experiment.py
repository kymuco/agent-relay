"""Isolated diagnostic experiment; do not merge into the release suite.

Run six additional independent fixtures per existing Linux CI job.
All original assertions and runtime code remain unchanged.
"""
import unittest
import test_ar4_transport_fault_acceptance as original


class TransportRepeatabilityExperiment(unittest.TestCase):
    def test_six_independent_transport_traces(self):
        for iteration in range(1, 7):
            with self.subTest(iteration=iteration):
                case = original.TransportFaultAcceptanceTests(
                    "test_live_loop_short_outage_long_outage_and_explicit_recovery")
                result = unittest.TestResult()
                case.run(result)
                self.assertEqual(result.testsRun, 1)
                self.assertFalse(result.skipped, "Trial must not be skipped")
                self.assertTrue(result.wasSuccessful(),
                    "\n".join(trace for _, trace in result.failures + result.errors))
