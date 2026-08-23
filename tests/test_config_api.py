"""
通用配置 API 测试

测试配置页前端所依赖的接口：
- POST /api/config/update: 白名单校验、类型转换、敏感字段清除、写入并热更新
- GET /api/config/fields: 字段列表 + 当前映射 + 自动建议（字段同步）
- GET /api/config/info: 扩展后的配置信息（前端表单回填）
- 字段映射热更新后解析器立即生效（无需重启）
"""

import json

import pytest
from unittest.mock import patch

import src.config as config_module
from src.config import Config


@pytest.fixture
def config_app(monkeypatch, temp_config, reset_config, reset_database):
    """
    组装测试应用

    - 用 temp_config 的临时配置文件替换 config 单例
    - 把解析器模块级绑定的 config 指向同一实例，
      这样 /api/config/update 的 reload 才能端到端反映到解析器
    """
    monkeypatch.setattr(config_module, "config", Config())

    import src.hooks.questionnaire_parser as qp
    monkeypatch.setattr(qp, "config", config_module.config)

    from src.app import create_app
    app = create_app()
    app.testing = True
    return app


class TestUpdateConfig:
    """测试 POST /api/config/update"""

    def test_update_valid_key_writes_and_reloads(self, config_app, temp_config):
        """测试合法键写入配置文件并热更新生效"""
        with config_app.test_client() as client:
            resp = client.post("/api/config/update", json={"halo.site_name": "new-site"})
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["status"] == "success"
            assert data["updated"] == ["halo.site_name"]

            info = client.get("/api/config/info").get_json()
            assert info["halo"]["site_name"] == "new-site"

        with open(temp_config["config_path"], encoding="utf-8") as f:
            raw = json.load(f)
        assert raw["halo"]["site_name"] == "new-site"

    def test_update_rejects_illegal_key(self, config_app, temp_config):
        """测试白名单外的键返回 400 且不写入"""
        with config_app.test_client() as client:
            resp = client.post("/api/config/update", json={"database.path": "/tmp/evil.db"})
            assert resp.status_code == 400

        with open(temp_config["config_path"], encoding="utf-8") as f:
            raw = json.load(f)
        # 非法键未写入：database.path 仍是 fixture 的原值
        assert raw["database"]["path"] == temp_config["db_path"]

    def test_update_rejects_wrong_types(self, config_app):
        """测试类型校验：布尔拒绝字符串、整数拒绝负数/非数字"""
        with config_app.test_client() as client:
            r1 = client.post("/api/config/update", json={"tduck.sync.enabled": "true"})
            assert r1.status_code == 400

            r2 = client.post("/api/config/update", json={"tduck.sync.interval_minutes": -5})
            assert r2.status_code == 400

            r3 = client.post("/api/config/update", json={"tduck.sync.interval_minutes": "abc"})
            assert r3.status_code == 400

    def test_update_coerces_int_and_tags(self, config_app, temp_config):
        """测试 int 字符串转整数、tags 数组写入"""
        with config_app.test_client() as client:
            resp = client.post("/api/config/update", json={
                "tduck.sync.interval_minutes": "30",
                "halo.default_tags": ["投稿", "校园墙"],
            })
            assert resp.status_code == 200

        with open(temp_config["config_path"], encoding="utf-8") as f:
            raw = json.load(f)
        assert raw["tduck"]["sync"]["interval_minutes"] == 30
        assert raw["halo"]["default_tags"] == ["投稿", "校园墙"]

    def test_update_tags_accepts_comma_string(self, config_app, temp_config):
        """测试 tags 接受逗号分隔字符串"""
        with config_app.test_client() as client:
            resp = client.post("/api/config/update", json={"halo.default_tags": "投稿, 校园墙"})
            assert resp.status_code == 200

        with open(temp_config["config_path"], encoding="utf-8") as f:
            raw = json.load(f)
        assert raw["halo"]["default_tags"] == ["投稿", "校园墙"]

    def test_update_secret_empty_clears(self, config_app, temp_config):
        """测试敏感字段传空字符串会清除（has_* 回到未配置）"""
        with config_app.test_client() as client:
            resp = client.post("/api/config/update", json={"tduck.api_key": ""})
            assert resp.status_code == 200

            info = client.get("/api/config/info").get_json()
            assert info["tduck"]["has_api_key"] is False

        with open(temp_config["config_path"], encoding="utf-8") as f:
            raw = json.load(f)
        assert "api_key" not in raw["tduck"]

    def test_update_bool_value(self, config_app):
        """测试布尔键写入并反映到 info"""
        with config_app.test_client() as client:
            resp = client.post("/api/config/update", json={"content_filter.replace_mode": False})
            assert resp.status_code == 200

            info = client.get("/api/config/info").get_json()
            assert info["content_filter"]["replace_mode"] is False

    def test_field_ids_update_takes_effect_in_parser(self, config_app):
        """
        测试字段映射热更新后解析器立即生效（本次修复的核心）

        通过 /api/config/update 写入新的 tduck.field_ids.content，
        不重启直接调用 parse_questionnaire，应使用新映射成功解析。
        """
        with config_app.test_client() as client:
            resp = client.post(
                "/api/config/update",
                json={"tduck.field_ids.content": "new_content_field"},
            )
            assert resp.status_code == 200

        from src.hooks.questionnaire_parser import parse_questionnaire

        data = {
            "serialNumber": 42,
            "createTime": "2026-03-14 10:00:00",
            "new_content_field": "热更新后的内容",
            "wxUserInfo": {"nickname": ""},
        }
        result = parse_questionnaire(data)
        assert result["content"] == "热更新后的内容"

    def test_update_field_ids_reflects_in_info(self, config_app):
        """测试 field_ids 保存后可被 /api/config/info 读取"""
        with config_app.test_client() as client:
            resp = client.post("/api/config/update", json={
                "tduck.field_ids.class": "input_new_class",
                "tduck.field_ids.name": "input_new_name",
            })
            assert resp.status_code == 200

            info = client.get("/api/config/info").get_json()
            assert info["tduck"]["field_ids"]["class"] == "input_new_class"
            assert info["tduck"]["field_ids"]["name"] == "input_new_name"
            # 未修改的键保持原值
            assert info["tduck"]["field_ids"]["content"] == "textarea1773416364971"


class TestConfigFields:
    """测试 GET /api/config/fields（字段同步）"""

    @patch("src.app.TduckClient.get_form_fields")
    def test_fields_structure_and_suggested(self, mock_get_form_fields, config_app):
        """测试 tduck 字段列表 + 当前映射 + 自动建议"""
        mock_get_form_fields.return_value = [
            {"value": "input1", "label": "您的班级", "type": "INPUT"},
            {"value": "input2", "label": "微信昵称", "type": "INPUT"},
            {"value": "input3", "label": "姓名", "type": "INPUT"},
            {"value": "textarea1", "label": "投稿内容", "type": "TEXTAREA"},
        ]

        with config_app.test_client() as client:
            resp = client.get("/api/config/fields")
            assert resp.status_code == 200
            data = resp.get_json()

        assert data["status"] == "success"
        assert data["platform"] == "tduck"
        assert [f["value"] for f in data["fields"]] == ["input1", "input2", "input3", "textarea1"]
        # 当前映射来自 config.json 的 field_ids
        assert data["mapping"]["class"] == "input1773416359370"
        assert data["mapping"]["name"] == "input1773416363353"
        assert data["mapping"]["content"] == "textarea1773416364971"
        # 自动建议：姓名优先于微信昵称
        assert data["suggested"] == {"class": "input1", "name": "input3", "content": "textarea1",
                                     "category": None, "attachment": None}

    @patch("src.app.TduckClient.get_form_fields")
    def test_fields_failure_returns_error_status(self, mock_get_form_fields, config_app):
        """测试字段拉取失败时返回 200 + error 状态（不阻断前端）"""
        mock_get_form_fields.side_effect = Exception("连接失败")

        with config_app.test_client() as client:
            resp = client.get("/api/config/fields")
            assert resp.status_code == 200
            data = resp.get_json()

        assert data["status"] == "error"
        assert "连接失败" in data["message"]

    @patch("src.app.WjxClient.get_form_info")
    def test_fields_wjx_platform(self, mock_get_form_info, config_app):
        """测试 wjx 平台：题目信息转标准字段列表（跳过非答题题）"""
        mock_get_form_info.return_value = {"questions": [
            {"q_index": 1, "q_type": 2, "q_title": "问卷基础信息"},
            {"q_index": 2, "q_type": 3, "q_title": "您的班级"},
            {"q_index": 3, "q_type": 3, "q_title": "您的姓名"},
            {"q_index": 4, "q_type": 4, "q_title": "投稿内容"},
        ]}

        with config_app.test_client() as client:
            resp = client.get("/api/config/fields?platform=wjx")
            data = resp.get_json()

        assert data["platform"] == "wjx"
        assert data["fields"] == [
            {"value": "q1", "label": "您的班级", "type": "3"},
            {"value": "q2", "label": "您的姓名", "type": "3"},
            {"value": "q3", "label": "投稿内容", "type": "4"},
        ]
        assert data["suggested"] == {"class": "q1", "name": "q2", "content": "q3",
                                     "category": None, "attachment": None}

    def test_fields_invalid_platform(self, config_app):
        """测试非法平台返回 400"""
        with config_app.test_client() as client:
            resp = client.get("/api/config/fields?platform=evil")
            assert resp.status_code == 400


class TestConfigInfo:
    """测试扩展后的 GET /api/config/info（前端表单回填）"""

    def test_info_returns_frontend_fields(self, config_app, temp_config):
        """测试配置页所需的新字段齐全"""
        with config_app.test_client() as client:
            info = client.get("/api/config/info").get_json()

        assert info["status"] == "success"
        # tduck
        assert info["tduck"]["base_url"] == "https://x.tduckcloud.com"
        assert info["tduck"]["field_ids"]["class"] == "input1773416359370"
        assert info["tduck"]["has_api_key"] is True
        assert info["tduck"]["sync_enabled"] is True
        assert info["tduck"]["sync_interval"] == 5
        # wjx
        assert info["wjx"]["activity"] == "5657754"
        assert info["wjx"]["field_ids"]["content"] == "q3"
        # halo
        assert info["halo"]["site_name"] == "test-site"
        assert info["halo"]["timeout"] == 30
        assert info["halo"]["default_tags"] == []
        assert info["halo"]["has_api_token"] is True
        # review
        assert info["review"]["enable_ai_review"] is False
        assert info["review"]["ai_review_type"] == "openai"
        assert info["review"]["has_openai_api_key"] is True
        # content_filter
        assert info["content_filter"]["replace_mode"] is True

    def test_info_masks_secrets(self, config_app):
        """测试敏感键不回显（仅 has_* 布尔）"""
        with config_app.test_client() as client:
            info = client.get("/api/config/info").get_json()

        assert "api_key" not in info["tduck"]
        assert "api_key" not in info["wjx"]
        assert "api_token" not in info["halo"]
        assert "openai_api_key" not in info["review"]

    def test_info_tolerates_null_field_ids(self, config_app, temp_config):
        """测试 config 中 field_ids 值为 null 时接口不报错"""
        with open(temp_config["config_path"], "r+", encoding="utf-8") as f:
            raw = json.load(f)
            raw["tduck"]["field_ids"]["class"] = None
            f.seek(0)
            json.dump(raw, f, ensure_ascii=False)
            f.truncate()

        config_module.config.reload()

        with config_app.test_client() as client:
            resp = client.get("/api/config/info")
            assert resp.status_code == 200
            info = resp.get_json()
        assert info["tduck"]["field_ids"]["class"] is None
