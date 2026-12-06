import pytest


@pytest.fixture(autouse=True)
def _usage_to_tmp(tmp_path_factory, monkeypatch):
    """시험 중 이용 기록이 실제 data/ 폴더에 쌓이지 않게 따로 만든 임시 폴더로 돌린다"""
    from legaldoctor import usage

    monkeypatch.setattr(usage, "PATH", tmp_path_factory.mktemp("usage") / "usage.jsonl")
    monkeypatch.setattr(usage, "_salt", b"test-salt")
