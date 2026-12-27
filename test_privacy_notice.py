"""Run with python -m unittest test_privacy_notice on Windows."""

from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
import unittest
from unittest.mock import patch

from client import App
import dota
import privacy_notice


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(dota, "STATE", Path(folder.name)))
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)

    def test_local_policy_and_choice(self):
        self.assertIsNone(privacy_notice.load_choice())
        (dota.STATE / "privacy.json").write_text('{"automatic": "true"}')
        self.assertIsNone(privacy_notice.load_choice())

        def interact(action, enable=False):
            window, = self.root.winfo_children()
            try:
                widgets = window.winfo_children()
                buttons = [button for group in widgets for button in group.winfo_children()
                           if isinstance(button, tk.Button)]
                if enable:
                    next(control for control in widgets if isinstance(control, tk.Checkbutton)).invoke()
                next(button for button in buttons if button["text"] == action).invoke()
            finally:
                if window.winfo_exists():
                    window.destroy()

        self.root.after_idle(interact, "继续")
        self.assertIs(privacy_notice.choose(self.root), False)
        self.assertIs(privacy_notice.load_choice(), False)
        self.root.after_idle(interact, "安装", True)
        self.assertIs(privacy_notice.choose(self.root, install_dir="example"), True)
        self.assertIs(privacy_notice.choose(self.root), True)
        self.root.after_idle(interact, "取消", True)
        self.assertIsNone(privacy_notice.choose(self.root, settings=True))
        self.assertIs(privacy_notice.load_choice(), True)

    def test_offline_by_default_and_manual_queries(self):
        identity = dota.SteamIdentity("112", "76561197960265840", "测试")
        with (patch("client.relay.configured_endpoint", return_value="wss://example.com"),
              patch.object(dota, "steam_identity", return_value=identity),
              patch.object(dota, "load_settings", return_value={}),
              patch.object(App, "work"), patch.object(App, "check_map") as check_map,
              patch.object(App, "check_updates") as updates,
              patch.object(App, "request_history") as history,
              patch.object(App, "request_ladder") as ladder,
              patch("client.threading.Thread") as thread):
            app = App(self.root)
            app._initial_done(dota.STATE)
            app.poll_steam(10)
            app.poll_history(10)
            app.poll_room_list()
            for request in (updates, history, ladder, check_map, thread):
                request.assert_not_called()
            app.show_history()
            history.assert_called_once_with("112")
            ladder.assert_called_once()
            app.manage_map()
            check_map.assert_called_once()
            app.update_button.invoke()
            updates.assert_called_once_with(interactive=True)
            app.refresh_rooms.invoke()
            thread.return_value.start.assert_called_once()
            app.directory_results.put((True, ()))
            app.next_directory_poll = 0
            app.poll_room_list()
            thread.return_value.start.assert_called_once()
