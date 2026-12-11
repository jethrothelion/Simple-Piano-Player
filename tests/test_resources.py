"""Finding the files the app ships with, from source and when packaged."""

from pianoplayer import loader, resources


def test_from_source_the_assets_are_the_projects_own():
    assert not resources.is_packaged()
    assets = resources.assets_dir()
    assert assets.name == "Assets"
    assert (assets.parent / "pyproject.toml").is_file(), "the project root"
    assert resources.samples_dir() == assets / "Samples"


def test_the_icon_made_from_the_logo_is_there_and_square():
    from PySide6.QtGui import QImage

    icon = QImage(str(resources.icon_path()))
    assert not icon.isNull(), "run packaging/make_icons.py"
    assert icon.width() == icon.height()
    assert icon.hasAlphaChannel()


def test_packaged_the_assets_are_beside_the_compiled_package(monkeypatch, tmp_path):
    """Nuitka leaves `sys.frozen` unset: a build looked for Assets above itself."""
    monkeypatch.setattr(resources, "__compiled__", object(), raising=False)
    monkeypatch.setattr(
        resources, "__file__", str(tmp_path / "pianoplayer" / "resources.py")
    )
    assert resources.is_packaged()
    assert resources.assets_dir() == tmp_path / "Assets"
    assert resources.icon_path() == tmp_path / "Assets" / "Images" / "icon.png"


def test_the_loader_looks_for_instruments_where_resources_says():
    assert resources.samples_dir() == loader.ASSETS_DIR


def test_nothing_else_works_out_a_path_from_where_the_code_is():
    """`__file__` means nothing in a packaged app; only resources may use it."""
    package = resources.assets_dir().parent / "src" / "pianoplayer"
    offenders = [
        path.name
        for path in package.glob("*.py")
        if path.name != "resources.py" and "__file__" in path.read_text()
    ]
    assert offenders == []


def test_the_self_check_passes_where_there_is_no_midi_system(capsys, monkeypatch):
    """A build machine has no sequencer to open; the library is still there."""
    from pianoplayer import app, midi

    def refuse() -> str:
        raise SystemError("error creating ALSA sequencer client object")

    monkeypatch.setattr(midi, "backend_name", refuse)
    assert app._self_check() == 0
    assert "nothing to open" in capsys.readouterr().out


def test_the_self_check_passes_from_source(capsys):
    from pianoplayer import app

    assert app._self_check() == 0
    said = capsys.readouterr().out
    assert "everything is in place" in said
    assert "FAIL" not in said
