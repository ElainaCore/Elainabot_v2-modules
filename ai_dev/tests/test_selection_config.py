"""模型归属及旧配置兼容性回归。"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ai_dev.services import central, config


class SelectionTests(unittest.TestCase):
    def setUp(self):
        catalog = {
            "active_provider": "a",
            "providers": [
                {"id": "a", "enabled": True, "model": "a1", "models": ["a1", "b1"], "disabled_models": ["b1"]},
                {"id": "b", "enabled": True, "model": "b1", "model_priority": ["b1", "a1"], "priority": 80},
                {"id": "c", "enabled": True, "models": ["b1"], "priority": 15},
                {"id": "d", "enabled": False, "model": "d1", "models": ["b1"], "priority": 99},
            ],
        }
        self.enterContext(patch.object(central, "public_config", return_value=catalog))

    def test_auto_provider_resolves_enabled_owner(self):
        self.assertEqual(central.resolve_selection("", "b1"), ("b", "b1"))
        self.assertEqual(central.resolve_selection("", "a1"), ("", "a1"))
        self.assertEqual(central.resolve_selection("", "d1"), ("", ""))

    def test_explicit_provider_disallows_other_or_disabled_model(self):
        self.assertEqual(central.resolve_selection("a", "b1"), ("a", ""))
        self.assertEqual(central.resolve_selection("deleted", "a1"), ("", ""))
        self.assertEqual(central.resolve_selection("c", "b1"), ("c", "b1"))


class SettingsTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.file = Path(folder) / "runtime_config.json"
        self.legacy = {
            "provider_id": "legacy",
            "model_preference": "legacy-model",
            "system_prompt": "旧要求",
            "chat_system_prompt": "旧分析要求",
            "reasoning_effort": "high",
        }

        def get(section, key, default):
            self.assertEqual(section, "settings")
            return {**self.legacy, "temperature": 0.7}.get(key.removeprefix("ai_dev."), default)

        self.enterContext(patch.object(config, "_OVERRIDE_FILE", str(self.file)))
        self.enterContext(patch.object(config, "_override_cache", None))
        self.enterContext(patch.object(config, "cfg", SimpleNamespace(get=get)))

    def test_clear_and_reset_persist_across_reload(self):
        config.set_runtime({**dict.fromkeys(self.legacy, ""), "temperature": 0.35})
        config._override_cache = None
        for key in self.legacy:
            self.assertEqual(config._setting(key), "")
        self.assertEqual(config.temperature(), 0.35)
        self.assertNotIn("旧分析要求", config.analysis_system_prompt())
        config.set_runtime(dict.fromkeys(self.legacy, None))
        config._override_cache = None
        for key, value in self.legacy.items():
            self.assertEqual(config._setting(key), value)

    def test_empty_old_numeric_field_still_inherits(self):
        self.file.write_text('{"temperature": ""}', encoding="utf-8")
        self.assertEqual(config.temperature(), 0.7)

    def test_loading_legacy_numbers_does_not_break_panel_or_relax_new_writes(self):
        self.file.write_text(
            '{"tool_timeout":"75.0","repeat_failure_limit":"old","history_limit":"68.0"}',
            encoding="utf-8",
        )
        loaded = config.public_config()
        self.assertEqual(loaded["tool_timeout"], 75)
        self.assertEqual(loaded["repeat_failure_limit"], 3)
        self.assertEqual(loaded["history_limit"], 68)
        with self.assertRaises(ValueError):
            config.set_runtime({"repeat_failure_limit": "old"})
