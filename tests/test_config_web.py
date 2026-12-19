from __future__ import annotations

import json
import threading

import httpx
import pytest

from qqbot.config import ConfigError, load_config
from qqbot.config_web import (
    ConfigHandler,
    ConfigHTTPServer,
    load_form,
    save_config,
    update_env_text,
)

from conftest import FRIEND, OWNER, SELF_QQ, write_config


def test_load_form_never_exposes_secret_values(tmp_path):
    secret = "sk-existing-secret-123456"
    target = write_config(
        tmp_path, secret_values={"DEEPSEEK_API_KEY": secret, "ONEBOT_ACCESS_TOKEN": "token-abcdef"}
    )
    data = load_form(target)
    assert data["ok"] is True
    assert data["target_exists"] is True
    assert data["values"]["bot"]["qq"] == SELF_QQ
    assert data["values"]["token_quota"]["default_session_daily_limit"] == 500000
    assert data["secrets"]["status"]["DEEPSEEK_API_KEY"] is True
    assert data["secrets"]["status"]["QWEN_API_KEY"] is False
    assert {field["key"] for field in data["secrets"]["fields"]} == {
        "DEEPSEEK_API_KEY",
        "QWEN_API_KEY",
        "ONEBOT_ACCESS_TOKEN",
        "WEB_SEARCH_API_KEY",
    }
    serialized = json.dumps(data, ensure_ascii=False)
    assert secret not in serialized
    assert "token-abcdef" not in serialized
    # 页面需要的字段结构齐全
    paths = {
        field.get("path")
        for section in data["schema"]
        for field in section["fields"]
    }
    assert "onebot.ws_url" in paths
    assert "token_quota.global_daily_limit" in paths
    assert "model.qwen.vision_model" in paths
    assert "web.enabled" in paths
    assert "stickers.online_search_enabled" not in paths


def test_save_config_merges_partial_updates_and_keeps_secrets(tmp_path):
    old_secret = "sk-existing-secret-123456"
    new_secret = "qwen-new-key-987654"
    target = write_config(tmp_path, secret_values={"DEEPSEEK_API_KEY": old_secret})
    result = save_config(
        target,
        {
            "config": {
                "bot": {"owner_qqs": [OWNER, FRIEND]},
                "access": {"wake_words": ["小助手", "机器人"]},
                "token_quota": {"global_daily_limit": 123456},
                "onebot": {"ws_url": "ws://127.0.0.1:3002"},
            },
            "secrets": {
                "QWEN_API_KEY": {"value": new_secret, "clear": False},
                "DEEPSEEK_API_KEY": {"value": "", "clear": False},
            },
        },
    )
    assert result["ok"] is True
    saved = load_config(target)
    assert saved.bot.owner_qqs == {OWNER, FRIEND}
    assert saved.access.wake_words == ["小助手", "机器人"]
    assert saved.quota.global_daily_limit == 123456
    assert saved.onebot.ws_url == "ws://127.0.0.1:3002"
    # 未提交的字段按原值保留
    assert saved.bot.qq == SELF_QQ
    assert saved.quota.default_session_daily_limit == 500000
    env_text = (tmp_path / "secrets.local.env").read_text(encoding="utf-8")
    assert f"DEEPSEEK_API_KEY={old_secret}" in env_text
    assert f"QWEN_API_KEY={new_secret}" in env_text
    assert result["secret_status"]["DEEPSEEK_API_KEY"] is True
    assert result["secret_status"]["QWEN_API_KEY"] is True
    # 保存后重新读取仍不回显密钥
    form = load_form(target)
    serialized = json.dumps(form, ensure_ascii=False)
    assert old_secret not in serialized and new_secret not in serialized


def test_save_config_clear_secret_and_reject_invalid_without_overwrite(tmp_path):
    secret = "sk-existing-secret-123456"
    target = write_config(tmp_path, secret_values={"DEEPSEEK_API_KEY": secret})
    result = save_config(
        target,
        {"config": {}, "secrets": {"DEEPSEEK_API_KEY": {"clear": True}}},
    )
    assert result["secret_status"]["DEEPSEEK_API_KEY"] is False
    env_text = (tmp_path / "secrets.local.env").read_text(encoding="utf-8")
    assert secret not in env_text
    assert "DEEPSEEK_API_KEY=\n" in env_text + "\n"

    before_config = target.read_text(encoding="utf-8")
    before_env = (tmp_path / "secrets.local.env").read_text(encoding="utf-8")
    bad_payloads = [
        {"config": {"onebot": {"ws_url": "http://bad"}}, "secrets": {}},
        {"config": {"token_quota": {"global_daily_limit": -5}}, "secrets": {}},
        {"config": {"bot": {"qq": "not-an-int"}}, "secrets": {}},
        {"config": {"bot": {"owner_qqs": ["abc"]}}, "secrets": {}},
        {"config": {"host_tools": {"workspace_root": str(tmp_path / "missing-dir")}}, "secrets": {}},
        {"config": {}, "secrets": {"UNKNOWN_KEY": {"value": "x"}}},
        {"config": {}, "secrets": {"DEEPSEEK_API_KEY": {"value": "line1\nline2"}}},
    ]
    for payload in bad_payloads:
        with pytest.raises(ConfigError):
            save_config(target, payload)
        assert target.read_text(encoding="utf-8") == before_config
        assert (tmp_path / "secrets.local.env").read_text(encoding="utf-8") == before_env
    assert not list(tmp_path.glob("*.tmp"))


def test_update_env_text_preserves_comments_and_other_keys():
    text = "# 注释\nDEEPSEEK_API_KEY=old\nOTHER_KEY=1\n"
    updated = update_env_text(
        text,
        {"DEEPSEEK_API_KEY": "new", "QWEN_API_KEY": "qwen"},
    )
    assert "# 注释" in updated
    assert "DEEPSEEK_API_KEY=new" in updated
    assert "OTHER_KEY=1" in updated
    assert "QWEN_API_KEY=qwen" in updated
    assert "DEEPSEEK_API_KEY=old" not in updated


def test_bot_qq_field_is_text_input_and_saves_as_integer(tmp_path):
    target = write_config(tmp_path)
    data = load_form(target)
    qq_field = next(
        field
        for section in data["schema"]
        for field in section["fields"]
        if field.get("path") == "bot.qq"
    )
    assert qq_field["type"] == "int_text"
    result = save_config(
        target, {"config": {"bot": {"qq": "123456789"}}, "secrets": {}}
    )
    assert result["ok"] is True
    assert load_config(target).bot.qq == 123456789
    # 留空等价于未配置 0
    save_config(target, {"config": {"bot": {"qq": ""}}, "secrets": {}})
    assert load_config(target).bot.qq == 0


def test_save_config_web_settings(tmp_path):
    target = write_config(tmp_path)
    result = save_config(
        target,
        {"config": {"web": {"enabled": True, "timeout_seconds": 7}}, "secrets": {}},
    )
    assert result["ok"] is True
    saved = load_config(target)
    assert saved.web.enabled is True
    assert saved.web.timeout_seconds == 7.0
    text = target.read_text(encoding="utf-8")
    assert "[web]" in text and "enabled = true" in text


def test_http_server_requires_token_and_serves_form(tmp_path):
    secret = "sk-http-secret-987654"
    target = write_config(tmp_path, secret_values={"DEEPSEEK_API_KEY": secret})
    token = "test-config-token"
    server = ConfigHTTPServer(("127.0.0.1", 0), ConfigHandler, target, token)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with httpx.Client(trust_env=False, timeout=10) as client:
            response = client.get(base + "/")
            assert response.status_code == 200
            assert token in response.text
            assert "快速配置" in response.text

            assert client.get(base + "/api/config").status_code == 403

            response = client.get(
                base + "/api/config", headers={"X-Config-Token": token}
            )
            assert response.status_code == 200
            assert secret not in response.text
            assert response.json()["ok"] is True

            response = client.post(
                base + "/api/config",
                headers={"X-Config-Token": "wrong"},
                json={"config": {"token_quota": {"global_daily_limit": 1}}},
            )
            assert response.status_code == 403

            response = client.post(
                base + "/api/test-onebot",
                headers={"X-Config-Token": token},
                json={"ws_url": "http://not-a-ws-url"},
            )
            assert response.status_code == 200
            payload = response.json()
            assert payload["ok"] is True
            assert payload["connected"] is False

            response = client.post(
                base + "/api/config",
                headers={"X-Config-Token": token},
                json={
                    "config": {"token_quota": {"global_daily_limit": 654321}},
                    "secrets": {"QWEN_API_KEY": {"value": "qwen-http-key-12345"}},
                },
            )
            assert response.status_code == 200
            body = response.json()
            assert body["ok"] is True
            assert "qwen-http-key-12345" not in response.text
            assert load_config(target).quota.global_daily_limit == 654321
            assert "qwen-http-key-12345" in (
                tmp_path / "secrets.local.env"
            ).read_text(encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
