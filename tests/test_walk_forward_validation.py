import unittest

from walk_forward_validation import evaluate_walk_forward


class WalkForwardTests(unittest.TestCase):
    def test_empty(self):
        report = evaluate_walk_forward([])
        self.assertEqual(report.status, "insufficient_data")
        self.assertEqual(report.testing_count, 0)

    def test_chronological_holdout_failure(self):
        outcomes = [2, -1] * 60 + [-1] * 40
        report = evaluate_walk_forward(outcomes, train_fraction=.75, min_train=100, min_test=30)
        self.assertEqual(report.training_count, 120)
        self.assertEqual(report.testing_count, 40)
        self.assertEqual(report.status, "screen_fail")
        self.assertLess(report.testing["expectancy_r"], 0)

    def test_small_sample(self):
        report = evaluate_walk_forward([2, -1, 2, -1], min_train=100, min_test=30)
        self.assertEqual(report.status, "insufficient_data")

    def test_invalid_data(self):
        with self.assertRaises(ValueError):
            evaluate_walk_forward([1, float("nan")])
        with self.assertRaises(ValueError):
            evaluate_walk_forward([1, 2], train_fraction=.2)

    def test_holdout_pass_is_not_execution_approval(self):
        outcomes = [2, -1] * 100
        report = evaluate_walk_forward(outcomes, min_train=100, min_test=30)
        self.assertEqual(report.status, "screen_pass")
        self.assertTrue(any("does not establish future" in x for x in report.reasons))


if __name__ == "__main__":
    unittest.main()
