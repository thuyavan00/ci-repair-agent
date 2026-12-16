from appcfg import load_defaults, load_settings


def test_loads_from_any_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_defaults()["production"]["workers"] == 16
    assert load_settings("development").log_level == "DEBUG"


def test_loads_from_package_directory(monkeypatch):
    import appcfg, os
    monkeypatch.chdir(os.path.dirname(appcfg.__file__))
    assert load_settings("default").workers == 4
