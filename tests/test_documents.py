import pytest

from agentic_tutor.ontology import SourceType
from agentic_tutor.tools import documents
from agentic_tutor.tools.documents import MaterialError, load_course_materials


def test_directory_loads_supported_files(tmp_path):
    (tmp_path / "a.md").write_text("Residua — wykład", encoding="utf-8")
    (tmp_path / "b.txt").write_text("Szereg Laurenta", encoding="utf-8")
    (tmp_path / "ignored.png").write_bytes(b"\x89PNG")
    materials = load_course_materials([tmp_path])
    assert [m.source for m in materials] == ["a.md#1", "b.txt#1"]
    assert all(m.source_type is SourceType.COURSE for m in materials)


def test_broken_characters_of_a_pdf_do_not_lose_the_document(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(documents, "parse_document", lambda *args, **kwargs: "Residuum \ud835")
    assert len(load_course_materials([tmp_path])) == 1


@pytest.mark.parametrize("name", ["missing.md", "noext"])
def test_bad_paths_raise_material_error(tmp_path, name):
    if name == "noext":
        (tmp_path / name).write_text("x")
    with pytest.raises(MaterialError):
        load_course_materials([tmp_path / name])


def test_empty_directory_raises(tmp_path):
    with pytest.raises(MaterialError):
        load_course_materials([tmp_path])
