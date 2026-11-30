from importlib.util import find_spec
import unittest

if find_spec("PyQt6") is not None:
    from PyQt6.QtWidgets import QApplication
    from pymd_editor.app import MainWindow
else:
    QApplication = None
    MainWindow = None


@unittest.skipIf(MainWindow is None, "PyQt6 is not installed")
class DesktopWorkspaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["filespace-test"])

    def setUp(self):
        self.window = MainWindow()

    def tearDown(self):
        self.window._dirty = False
        self.window.close()

    def test_editing_and_language_switch_without_ai_controls(self):
        self.assertEqual(self.window.editor_layout.count(), 2)
        self.assertFalse(hasattr(self.window, "ai_assistant"))
        self.assertFalse(hasattr(self.window, "toggle_ai_action"))

        self.window.set_language("en")
        self.assertEqual(self.window.tab_widget.tabText(0), "Editor and Preview")
        self.window.editor.setPlainText("# Example")
        self.assertTrue(self.window._dirty)
        self.assertTrue(self.window.windowTitle().startswith("FileSpan"))

