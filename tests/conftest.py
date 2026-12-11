"""Qt for the tests that touch widgets.

A widget cannot be built without a QApplication, and there is no display to
build one against here, so the tests run Qt's offscreen platform and share a
single application for the session.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session", autouse=True)
def qt_app(tmp_path_factory):
    """Make sure the one QApplication the widget tests need exists.

    Knobs persist through QSettings as they are turned, so the tests point
    QSettings at a scratch directory rather than the user's real config.
    """
    from PySide6.QtCore import QCoreApplication, QSettings
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    QCoreApplication.setOrganizationName("PianoPlayerTests")
    QCoreApplication.setApplicationName("PianoPlayerTests")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        str(tmp_path_factory.mktemp("settings")),
    )
    return app
