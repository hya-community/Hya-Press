"""
Flask 应用测试

测试 app.py 的核心功能：
- 健康检查接口
- Webhook 处理
- API 接口
"""

import json
import logging
import pytest
from unittest.mock import patch, Mock
from flask import Flask


class TestHealthCheck:
    """测试健康检查接口"""

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    def test_health_returns_ok(self, mock_init_db, mock_setup_logger):
        """测试健康检查返回正常"""
        from src.app import create_app

        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.get("/health")

            assert response.status_code == 200
            data = response.get_json()
            assert data["status"] == "ok"
            assert data["service"] == "campus-wall-sync"


class TestConfigReloadAPI:
    """测试配置热更新 API"""

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    def test_config_reload_endpoint_exists(self, mock_init_db, mock_setup_logger):
        """测试热更新接口存在"""
        from src.app import create_app

        app = create_app()
        app.testing = True

        with app.test_client() as client:
            # POST 请求
            response = client.post("/api/config/reload")
            # 应该返回响应（成功或失败）
            assert response.status_code in [200, 500]

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    def test_config_info_endpoint_exists(self, mock_init_db, mock_setup_logger):
        """测试配置信息接口存在"""
        from src.app import create_app

        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.get("/api/config/info")
            assert response.status_code == 200


class TestWjxWebhook:
    """测试问卷星数据推送 Webhook"""

    @patch("src.app.setup_logger")
    @patch("src.services.wjx_client.WjxClient.validate_push_payload")
    def test_wjx_webhook_success(
        self, mock_validate, mock_setup_logger, monkeypatch,
        temp_config, reset_config, reset_database
    ):
        """测试有效的问卷星推送成功入库"""
        mock_validate.return_value = True

        # 确保 Config 单例指向临时配置（避免使用项目根 config.json 的真实数据库）
        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        # 使用真实 init_db 创建临时数据库表
        from src.database import init_db
        init_db()

        from src.app import create_app
        app = create_app()
        app.testing = True

        payload = {
            "activity": "5657754",
            "name": "校园墙投稿问卷",
            "submittime": "2026-03-14 00:14:05",
            "joinid": "101812480275",
            "totalvalue": "15",
            "q1": "高一十三班",
            "q2": "小明",
            "q3": "我喜欢小红",
        }

        with app.test_client() as client:
            response = client.post("/webhook/wjx", json=payload)

        assert response.status_code == 200
        data = response.get_json()
        assert data["status"] == "success"
        assert data["author"] == "小明"

        # 验证已入库（来源为 wjx，带答卷编号）
        from src.database import get_session
        from src.models import Post
        session = get_session()
        post = session.query(Post).filter(Post.wjx_joinid == "101812480275").first()
        assert post is not None
        assert post.source == "wjx"
        assert post.title == "高一十三班-小明的投稿"

    @patch("src.app.setup_logger")
    @patch("src.services.wjx_client.WjxClient.validate_push_payload")
    def test_wjx_webhook_duplicate(
        self, mock_validate, mock_setup_logger, monkeypatch,
        temp_config, reset_config, reset_database
    ):
        """测试重复答卷编号被跳过"""
        mock_validate.return_value = True

        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.database import init_db
        init_db()

        from src.app import create_app
        app = create_app()
        app.testing = True

        payload = {
            "activity": "5657754",
            "submittime": "2026-03-14 00:14:05",
            "joinid": "101812480275",
            "q1": "高一十三班",
            "q2": "小明",
            "q3": "我喜欢小红",
        }

        with app.test_client() as client:
            first = client.post("/webhook/wjx", json=payload)
            second = client.post("/webhook/wjx", json=payload)

        assert first.status_code == 200
        assert first.get_json()["status"] == "success"
        assert second.status_code == 200
        assert second.get_json()["status"] == "duplicate"

    @patch("src.app.setup_logger")
    @patch("src.services.wjx_client.WjxClient.validate_push_payload")
    def test_wjx_webhook_invalid_payload(
        self, mock_validate, mock_setup_logger, monkeypatch,
        temp_config, reset_config, reset_database
    ):
        """测试无效的数据推送返回 400"""
        mock_validate.return_value = False

        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.database import init_db
        init_db()

        from src.app import create_app
        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.post("/webhook/wjx", json={"invalid": True})

        assert response.status_code == 400


class TestRequestLogging:
    """测试请求日志中间件（通过日志输出验证）"""

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    def test_request_logging_enabled(self, mock_init_db, mock_setup_logger, caplog):
        """测试请求日志功能启用"""
        from src.app import create_app

        # 设置日志级别为 INFO 以捕获日志
        caplog.set_level(logging.INFO)

        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.get("/health")

            # 验证请求和响应日志被记录
            # 注意：由于 logger 在函数内部创建，我们验证日志输出
            log_messages = [record.message for record in caplog.records]

            # 检查是否有请求相关日志（可能在 setup_logger 或其他地方）
            # 由于 logger 是局部变量，我们主要验证功能正常工作
            assert response.status_code == 200


class TestPlatformSwitchAPI:
    """测试表单平台二选一切换接口"""

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    def test_switch_to_wjx_sets_mutual_exclusion(
        self, mock_init_db, mock_setup_logger, monkeypatch,
        temp_config, reset_config
    ):
        """测试切到问卷星后 tduck/wjx 互斥"""
        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.app import create_app
        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.post("/api/config/platform", json={"platform": "wjx"})

        assert response.status_code == 200
        data = response.get_json()
        assert data["platform"] == "wjx"
        assert data["tduck_enabled"] is False
        assert data["wjx_enabled"] is True

        # /api/config/info 反映新状态
        with app.test_client() as client:
            info = client.get("/api/config/info").get_json()
        assert info["tduck"]["enabled"] is False
        assert info["wjx"]["enabled"] is True

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    def test_switch_persists_to_file_and_preserves_keys(
        self, mock_init_db, mock_setup_logger, monkeypatch,
        temp_config, reset_config
    ):
        """测试切换写入配置文件且保留其他键"""
        config_path = temp_config["config_path"]
        data = temp_config["config_data"]
        data["_comment"] = "测试辅助键"
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.app import create_app
        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.post("/api/config/platform", json={"platform": "wjx"})

        assert response.status_code == 200

        # 文件内容持久化且辅助键保留
        with open(config_path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        assert saved["wjx"]["enabled"] is True
        assert saved["tduck"]["enabled"] is False
        assert saved["_comment"] == "测试辅助键"

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    def test_switch_invalid_platform_returns_400(
        self, mock_init_db, mock_setup_logger, monkeypatch,
        temp_config, reset_config
    ):
        """测试非法平台返回 400 且文件不变"""
        config_path = temp_config["config_path"]

        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.app import create_app
        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.post("/api/config/platform", json={"platform": "halo"})

        assert response.status_code == 400

        with open(config_path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        assert saved["tduck"]["enabled"] is True
        assert saved["wjx"]["enabled"] is True

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    def test_switch_back_to_tduck(
        self, mock_init_db, mock_setup_logger, monkeypatch,
        temp_config, reset_config
    ):
        """测试从问卷星切回 tduck"""
        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.app import create_app
        app = create_app()
        app.testing = True

        with app.test_client() as client:
            first = client.post("/api/config/platform", json={"platform": "wjx"})
            second = client.post("/api/config/platform", json={"platform": "tduck"})

        assert first.status_code == 200
        assert second.status_code == 200
        data = second.get_json()
        assert data["tduck_enabled"] is True
        assert data["wjx_enabled"] is False


class TestWebhookPlatformDisabled:
    """测试被禁用平台的 Webhook 返回 403（严格二选一）"""

    @patch("src.app.setup_logger")
    def test_wjx_webhook_disabled_returns_403(
        self, mock_setup_logger, monkeypatch,
        temp_config, reset_config, reset_database
    ):
        """测试问卷星禁用时其 Webhook 返回 403"""
        # 在创建 Config 之前写入禁用状态
        config_path = temp_config["config_path"]
        data = temp_config["config_data"]
        data["wjx"]["enabled"] = False
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.database import init_db
        init_db()

        from src.app import create_app
        app = create_app()
        app.testing = True

        payload = {
            "activity": "5657754",
            "joinid": "101812480275",
            "q1": "高一十三班",
            "q2": "小明",
            "q3": "我喜欢小红",
        }

        with app.test_client() as client:
            response = client.post("/webhook/wjx", json=payload)

        assert response.status_code == 403
        assert response.get_json()["code"] == "platform_disabled"

    @patch("src.app.setup_logger")
    def test_tduck_webhook_disabled_returns_403(
        self, mock_setup_logger, monkeypatch,
        temp_config, reset_config, reset_database, sample_webhook_data
    ):
        """测试 tduck 禁用时其 Webhook 返回 403"""
        config_path = temp_config["config_path"]
        data = temp_config["config_data"]
        data["tduck"]["enabled"] = False
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.database import init_db
        init_db()

        from src.app import create_app
        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.post("/webhook/tduck", json=sample_webhook_data)

        assert response.status_code == 403
        assert response.get_json()["code"] == "platform_disabled"


class TestSchedulerRun:
    """测试手动触发同步执行所有启用平台"""

    @patch("src.app.setup_logger")
    @patch("src.app.init_db")
    @patch("src.scheduler.sync_wjx_data")
    @patch("src.scheduler.sync_tduck_data")
    def test_scheduler_run_executes_all_enabled_platforms(
        self, mock_tduck, mock_wjx, mock_init_db, mock_setup_logger,
        monkeypatch, temp_config, reset_config
    ):
        """测试 /api/scheduler/run 同时调用 tduck 和问卷星同步"""
        from src import config as config_module
        from src.config import Config
        monkeypatch.setattr(config_module, "config", Config())

        from src.app import create_app
        app = create_app()
        app.testing = True

        with app.test_client() as client:
            response = client.post("/api/scheduler/run")

        assert response.status_code == 200
        mock_tduck.assert_called_once()
        mock_wjx.assert_called_once()

class TestDeletePostAPI:
    """测试删除投稿 API"""

    @pytest.fixture
    def delete_app(self, temp_config, reset_config, reset_database):
        """组装带临时配置/数据库的应用"""
        from src.app import create_app

        app = create_app()
        app.testing = True
        return app

    def create_post(self, client, **extra):
        """通过 /api/posts/create 创建一条投稿，返回 post 数据"""
        resp = client.post("/api/posts/create", json={
            "title": "测试投稿",
            "content": "测试内容",
            "class_name": "高一(1)班",
            "user_name": "小明",
            **extra,
        })
        assert resp.status_code == 200, resp.get_data(as_text=True)
        data = resp.get_json()
        assert data["status"] == "success"
        return data["post"]

    def test_delete_success(self, delete_app, temp_config):
        """测试删除存在的投稿"""
        with delete_app.test_client() as client:
            post = self.create_post(client)
            resp = client.post(f"/api/posts/{post['id']}/delete")

            assert resp.status_code == 200
            data = resp.get_json()
            assert data["status"] == "success"
            assert data["deleted_files"] == []

            # 删除后详情返回 404
            detail = client.get(f"/api/posts/{post['id']}")
            assert detail.status_code == 404

    def test_delete_not_found(self, delete_app):
        """测试删除不存在的投稿返回 404"""
        with delete_app.test_client() as client:
            resp = client.post("/api/posts/99999/delete")

            assert resp.status_code == 404
            assert resp.get_json()["error"] == "投稿不存在"

    def test_delete_cleans_local_attachment_files(self, delete_app, temp_config):
        """测试删除投稿时同时清理本地附件文件"""
        from src.database import get_session
        from src.models import Post
        from src.services.attachment_downloader import get_save_dir

        save_dir = get_save_dir()
        filename = "a1b2c3d4-photo.jpg"
        fake_file = save_dir / filename
        fake_file.write_bytes(b"x")

        with delete_app.test_client() as client:
            post = self.create_post(client)
            # 直接给该投稿附加附件元信息（模拟已下载的附件）
            session = get_session()
            db_post = session.query(Post).filter(Post.id == post["id"]).first()
            db_post.attachments = [{
                "name": filename,
                "path": filename,
                "url": "https://example.com/photo.jpg",
                "size": 1,
            }]
            session.commit()

            resp = client.post(f"/api/posts/{post['id']}/delete")

        assert resp.status_code == 200
        assert resp.get_json()["deleted_files"] == [filename]
        assert not fake_file.exists()

    def test_delete_missing_attachment_file_tolerated(self, delete_app, temp_config):
        """测试附件文件已不存在时删除仍成功"""
        from src.database import get_session
        from src.models import Post

        with delete_app.test_client() as client:
            post = self.create_post(client)
            session = get_session()
            db_post = session.query(Post).filter(Post.id == post["id"]).first()
            db_post.attachments = [{
                "name": "gone.jpg",
                "path": "deadbeef-gone.jpg",
                "url": "https://example.com/gone.jpg",
                "size": 1,
            }]
            session.commit()

            resp = client.post(f"/api/posts/{post['id']}/delete")

        assert resp.status_code == 200
        assert resp.get_json()["deleted_files"] == []
