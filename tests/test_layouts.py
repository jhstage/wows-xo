

def test_a_map_name_cannot_leave_the_layouts_folder(tmp_path):
    from wows_advisor.layouts import _path
    for name in ("../../evil", "spaces/..\\..\\evil", "..", "a/b"):
        path = _path(name, tmp_path)
        assert path.parent == tmp_path and ".." not in path.stem.split(".")
    assert _path("spaces/20_NE_two_brothers", tmp_path).name == "20_NE_two_brothers.yaml"
