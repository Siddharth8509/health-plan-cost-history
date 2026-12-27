"""Files with numbers for a calculation: when one changes, what was made with it has to be made again."""

from __future__ import annotations

from src.utils import settings_file


def test_a_file_has_changed_until_somebody_has_calculated_with_it(tmp_path, monkeypatch):
    kept: dict[str, str] = {}
    monkeypatch.setattr(settings_file, "get_state", kept.get)
    monkeypatch.setattr(settings_file, "set_state", kept.__setitem__)
    file = tmp_path / "score.csv"
    file.write_text("weight,deductible,4")
    assert settings_file.has_changed("score", file), "nobody knows what the table was made with"

    settings_file.remember("score", file)
    assert not settings_file.has_changed("score", file)

    file.write_text("weight,deductible,5")
    assert settings_file.has_changed("score", file)
