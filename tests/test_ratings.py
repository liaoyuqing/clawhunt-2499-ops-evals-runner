"""评分 CSV 合并单测：均分、分差阈值、否决、版本过滤与非法输入。"""

import pytest

from ops.evals.errors import DatasetError
from ops.evals.ratings import DISAGREEMENT_THRESHOLD, load_rating_csv, merge_ratings

HEADER = "sample_id,template_version,dimension,score,veto,comment"


def write_csv(path, rows):
    lines = [HEADER] + [",".join(str(cell) for cell in row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_mean_of_two_raters_is_used(tmp_path):
    a = write_csv(tmp_path / "a.csv", [("ep-001", "v2", "relevance", 3.5, 0, "ok")])
    b = write_csv(tmp_path / "b.csv", [("ep-001", "v2", "relevance", 4.5, 0, "ok")])
    merged, disagreements = merge_ratings([
        load_rating_csv(a, "rater_a"), load_rating_csv(b, "rater_b")], "v2")
    assert merged[("ep-001", "relevance")].score == 4.0
    assert merged[("ep-001", "relevance")].rater_count == 2
    assert disagreements == []


def test_delta_at_threshold_is_not_disagreement(tmp_path):
    a = write_csv(tmp_path / "a.csv", [("ep-001", "v2", "relevance", 3.0, 0, "")])
    b = write_csv(tmp_path / "b.csv", [("ep-001", "v2", "relevance", 4.0, 0, "")])
    merged, disagreements = merge_ratings([
        load_rating_csv(a, "rater_a"), load_rating_csv(b, "rater_b")], "v2")
    assert merged[("ep-001", "relevance")].disagreement is False
    assert disagreements == []
    assert DISAGREEMENT_THRESHOLD == 1.0


def test_delta_above_threshold_is_disagreement(tmp_path):
    a = write_csv(tmp_path / "a.csv", [("ep-001", "v2", "relevance", 3.0, 0, "")])
    b = write_csv(tmp_path / "b.csv", [("ep-001", "v2", "relevance", 4.5, 0, "")])
    merged, disagreements = merge_ratings([
        load_rating_csv(a, "rater_a"), load_rating_csv(b, "rater_b")], "v2")
    assert merged[("ep-001", "relevance")].disagreement is True
    assert disagreements[0]["delta"] == 1.5
    assert disagreements[0]["raters"] == ["rater_a", "rater_b"]


def test_any_single_veto_wins(tmp_path):
    a = write_csv(tmp_path / "a.csv", [("ep-001", "v2", "relevance", 4.0, 0, "")])
    b = write_csv(tmp_path / "b.csv", [("ep-001", "v2", "relevance", 4.0, 1, "事实错误")])
    merged, _ = merge_ratings([load_rating_csv(a, "rater_a"), load_rating_csv(b, "rater_b")], "v2")
    assert merged[("ep-001", "relevance")].veto is True


def test_version_scoped_rows_are_filtered(tmp_path):
    path = write_csv(tmp_path / "a.csv", [
        ("ep-001", "v1", "relevance", 3.0, 0, ""),
        ("ep-001", "v2", "relevance", 4.0, 0, ""),
    ])
    merged_v1, _ = merge_ratings([load_rating_csv(path)], "v1")
    merged_v2, _ = merge_ratings([load_rating_csv(path)], "v2")
    assert merged_v1[("ep-001", "relevance")].score == 3.0
    assert merged_v2[("ep-001", "relevance")].score == 4.0


def test_empty_version_applies_to_every_version(tmp_path):
    path = write_csv(tmp_path / "a.csv", [("ep-001", "", "relevance", 4.0, 0, "")])
    for version in ("v1", "v2"):
        merged, _ = merge_ratings([load_rating_csv(path)], version)
        assert merged[("ep-001", "relevance")].score == 4.0


def test_duplicate_row_in_one_file_is_rejected(tmp_path):
    path = write_csv(tmp_path / "a.csv", [
        ("ep-001", "v2", "relevance", 3.0, 0, ""),
        ("ep-001", "v2", "relevance", 4.0, 0, ""),
    ])
    with pytest.raises(DatasetError):
        load_rating_csv(path)


def test_same_rater_with_conflicting_scores_is_rejected(tmp_path):
    first = write_csv(tmp_path / "a1.csv", [("ep-001", "v2", "relevance", 3.0, 0, "")])
    second = write_csv(tmp_path / "a2.csv", [("ep-001", "v2", "relevance", 4.0, 0, "")])
    with pytest.raises(DatasetError):
        merge_ratings([load_rating_csv(first, "rater_a"), load_rating_csv(second, "rater_a")], "v2")


def test_score_out_of_range_is_rejected(tmp_path):
    path = write_csv(tmp_path / "a.csv", [("ep-001", "v2", "relevance", 6, 0, "")])
    with pytest.raises(DatasetError):
        load_rating_csv(path)


def test_missing_required_column_is_rejected(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("sample_id,dimension\nep-001,relevance\n", encoding="utf-8")
    with pytest.raises(DatasetError):
        load_rating_csv(path)


def test_missing_file_is_rejected(tmp_path):
    with pytest.raises(DatasetError):
        load_rating_csv(tmp_path / "nope.csv")


def test_unrated_sample_reports_none(tmp_path):
    path = write_csv(tmp_path / "a.csv", [("ep-001", "v2", "relevance", 4.0, 0, "")])
    merged, _ = merge_ratings([load_rating_csv(path)], "v2")
    assert ("ep-002", "relevance") not in merged
