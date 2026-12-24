import pytest

import data_lake


def test_collect_isolates_failures(tmp_path):
    def fetch(url):
        if "DGS10" in url:
            return b"observation_date,DGS10\n2024-01-02,4.0\n"
        raise TimeoutError("x")

    out = data_lake.collect(["fred.DGS10", "fred.DGS2"], fetch=fetch, root=tmp_path)
    assert out["fred.DGS10"] == "" and out["fred.DGS2"].startswith("TimeoutError")
    assert list(data_lake.manifest(tmp_path)) == ["fred.DGS10"]


def test_collect_group_prefix_and_unknown(tmp_path):
    def fetch(url):
        raise OSError("off")

    assert len(data_lake.collect(["cot"], fetch=fetch, root=tmp_path)) == len(data_lake.COT_MARKETS)
    with pytest.raises(ValueError):
        data_lake.collect(["cot", "typo"], fetch=fetch, root=tmp_path)
