import pytest

from agentic_tutor.ontology import SourceType
from agentic_tutor.tools import parsers
from agentic_tutor.tools.documents import MaterialError, load_course_materials


def test_directory_loads_supported_files(tmp_path):
    (tmp_path / "a.md").write_text("Residua — wykład", encoding="utf-8")
    (tmp_path / "b.txt").write_text("Szereg Laurenta", encoding="utf-8")
    (tmp_path / "ignored.png").write_bytes(b"\x89PNG")
    materials = load_course_materials([tmp_path])
    assert [m.source for m in materials] == ["a.md#1", "b.txt#1"]
    assert all(m.source_type is SourceType.COURSE for m in materials)


def test_broken_characters_of_a_pdf_are_replaced(tmp_path, monkeypatch):
    (tmp_path / "a.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(parsers, "pdf_to_text", lambda data: "Res \ud835 i \ud835\udc53")
    [material] = load_course_materials([tmp_path])
    assert material.content == "Res \ufffd i \U0001d453"  # half of a letter, and a whole one in two halves


@pytest.mark.parametrize("name", ["missing.md", "noext"])
def test_bad_paths_raise_material_error(tmp_path, name):
    if name == "noext":
        (tmp_path / name).write_text("x")
    with pytest.raises(MaterialError):
        load_course_materials([tmp_path / name])


def test_empty_directory_raises(tmp_path):
    with pytest.raises(MaterialError):
        load_course_materials([tmp_path])
