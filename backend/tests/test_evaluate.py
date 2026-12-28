"""The eval scoring math, without calling Claude."""

from app.evaluate import photo_key, report, score

CASE = {"id": "c", "zh": "問題", "routes": ["mixed"], "expected": ["a", "b"], "acceptable": ["ok"]}


def test_precision_and_recall_ignore_acceptable_photos():
    s = score(CASE, "zh", ["a", "ok", "x"], "mixed", 1.0)
    assert (s.precision, s.recall) == (0.5, 0.5)
    assert s.missed == ["b"] and s.wrong == ["x"] and s.route_ok


def test_nothing_found_scores_zero_and_wrong_route_is_flagged():
    s = score(CASE, "zh", [], "semantic", 1.0)
    assert (s.precision, s.recall, s.f1, s.route_ok) == (0.0, 0.0, 0.0, False)


def test_cleanup_demo_copies_are_ignored():
    assert photo_key("/x/photos/commons-samples/38_taiwan.jpg") == "38_taiwan"
    assert photo_key("/x/photos/cleanup-demo/shibuya_edited.jpg") is None
    s = score(CASE, "zh", ["a", "b", None], "mixed", 1.0)
    assert (s.precision, s.recall) == (1.0, 1.0)


def test_report_has_summary_and_rows():
    text = report([score(CASE, "zh", ["a"], "mixed", 2.0)])
    assert "| 中文 | 1.00 | 0.50 |" in text and "| c | zh | 問題 |" in text
