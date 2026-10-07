"""
投稿管理批量操作与附件预览测试

测试 app.py 的管理功能：
- 批量拒绝 /api/posts/batch-reject
- 批量删除 /api/posts/batch-delete（含附件文件清理）
- 压缩包附件内容预览 /api/posts/attachment/archive-list
"""

import io
import os
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest


def _make_app(monkeypatch, temp_config, reset_config, reset_database):
    """构造测试应用：临时配置 + 临时数据库"""
    from src import config as config_module
    from src.config import Config
    monkeypatch.setattr(config_module, "config", Config())

    from src.database import init_db
    init_db()

    from src.app import create_app
    app = create_app()
    app.testing = True
    return app


@pytest.fixture
def client(monkeypatch, temp_config, reset_config, reset_database):
    app = _make_app(monkeypatch, temp_config, reset_config, reset_database)
    with app.test_client() as c:
        yield c


@pytest.fixture
def post_factory():
    """创建测试投稿的工厂 fixture"""
    from src.database import get_session
    from src.models import Post

    def _create(**kwargs):
        defaults = {
            "title": "测试投稿",
            "content": "内容",
            "status": "pending",
        }
        defaults.update(kwargs)
        post = Post(**defaults)
        session = get_session()
        session.add(post)
        session.commit()
        return post

    return _create


def _make_attachment_file(post_factory, content: str):
    """创建一条带本地附件文件的投稿（附件文件真实写入 save_dir）"""
    from src.config import Config
    from src.database import get_session
    from src.models import Post

    save_dir = Path(Config().attachment["save_dir"])
    save_dir.mkdir(parents=True, exist_ok=True)
    filename = f"att-{content}.txt"
    (save_dir / filename).write_text("data", encoding="utf-8")

    post = post_factory(attachments=[{"name": filename, "path": filename,
                                      "url": "https://example.com/f.txt", "size": 4}])
    return post, save_dir / filename


class TestBatchReject:
    """测试批量拒绝"""

    def test_batch_reject_success(self, client, post_factory):
        p1 = post_factory(status="pending")
        p2 = post_factory(status="synced")
        id1, id2 = p1.id, p2.id

        res = client.post("/api/posts/batch-reject", json={"post_ids": [id1, id2]})
        assert res.status_code == 200
        data = res.get_json()
        assert data["status"] == "success"
        assert data["rejected"] == sorted([id1, id2])
        assert data["missing"] == []

        from src.database import get_session
        from src.models import Post
        session = get_session()
        assert session.query(Post).filter(Post.id == id1).first().status == "rejected"
        assert session.query(Post).filter(Post.id == id2).first().status == "rejected"

    def test_batch_reject_reports_missing(self, client, post_factory):
        p1 = post_factory()
        pid = p1.id
        res = client.post("/api/posts/batch-reject", json={"post_ids": [pid, 99999]})
        data = res.get_json()
        assert data["rejected"] == [pid]
        assert data["missing"] == [99999]

    def test_batch_reject_empty_ids(self, client):
        res = client.post("/api/posts/batch-reject", json={"post_ids": []})
        assert res.status_code == 400
        res = client.post("/api/posts/batch-reject", json={})
        assert res.status_code == 400


class TestBatchDelete:
    """测试批量删除（含附件清理）"""

    def test_batch_delete_removes_posts_and_files(self, client, post_factory):
        p1, f1 = _make_attachment_file(post_factory, "a")
        p2, f2 = _make_attachment_file(post_factory, "b")
        assert f1.is_file() and f2.is_file()

        res = client.post("/api/posts/batch-delete", json={"post_ids": [p1.id, p2.id]})
        assert res.status_code == 200
        data = res.get_json()
        assert data["deleted"] == sorted([p1.id, p2.id])
        assert data["deleted_files"] == 2

        assert not f1.exists() and not f2.exists()

        from src.database import get_session
        from src.models import Post
        session = get_session()
        assert session.query(Post).filter(Post.id.in_([p1.id, p2.id])).first() is None

    def test_batch_delete_reports_missing(self, client, post_factory):
        p1 = post_factory()
        res = client.post("/api/posts/batch-delete", json={"post_ids": [p1.id, 99999]})
        data = res.get_json()
        assert data["deleted"] == [p1.id]
        assert data["missing"] == [99999]

    def test_batch_delete_empty_ids(self, client):
        res = client.post("/api/posts/batch-delete", json={"post_ids": []})
        assert res.status_code == 400


class TestSyncCategoryLettersFallback:
    """测试动态字段同步的栏目 ABCD 回退推断（表单接口无选项时）"""

    def test_sync_derives_letters_from_posts(
        self, monkeypatch, temp_config, reset_config, reset_database
    ):
        # 先 patch 配置单例并初始化临时数据库，再创建测试数据
        # （顺序不能颠倒，否则会读写真实项目的 config.json / 数据库）
        app = _make_app(monkeypatch, temp_config, reset_config, reset_database)

        from src.database import get_session
        from src.models import Post

        session = get_session()
        session.add(Post(title="t2", content="c", status="pending",
                         category="雅园·修业", submit_time="2026-03-02 10:00:00"))
        session.add(Post(title="t1", content="c", status="pending",
                         category="雅园·杂谈", submit_time="2026-03-01 10:00:00"))
        session.commit()

        # 栏目字段映射成功但无选项元数据（模拟 Tally /questions 的形态）
        fields = [
            {"value": "f1", "label": "班级", "type": "INPUT_TEXT"},
            {"value": "f2", "label": "姓名", "type": "INPUT_TEXT"},
            {"value": "f3", "label": "投稿内容", "type": "TEXTAREA"},
            {"value": "f4", "label": "投稿栏目", "type": "MULTIPLE_CHOICE"},
        ]
        with patch("src.services.tduck_client.TduckClient.get_form_fields",
                   return_value=fields):
            with app.test_client() as client:
                res = client.post("/api/config/fields/sync", json={"platform": "tduck"})

        assert res.status_code == 200
        data = res.get_json()
        assert data["status"] == "success"
        # 按提交时间先后：先 杂谈 后 修业
        assert data["categories"]["A"] == "雅园·杂谈"
        assert data["categories"]["B"] == "雅园·修业"
        assert data["mapping"]["after"]["category"] == "f4"

        # 写入 config.json 并热更新
        import json as _json
        cfg = _json.load(open(temp_config["config_path"], encoding="utf-8"))
        assert cfg["hyapress"]["categories"]["A"] == "雅园·杂谈"


class TestArchiveList:
    """测试压缩包附件内容预览"""

    def _save_archive(self, filename: str, data: bytes) -> str:
        from src.config import Config
        save_dir = Path(Config().attachment["save_dir"])
        save_dir.mkdir(parents=True, exist_ok=True)
        (save_dir / filename).write_bytes(data)
        return filename

    def test_zip_listing(self, client):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("photos/b.jpg", "bbb")
            zf.writestr("photos/a.jpg", "aaa")
            zf.writestr("dir/", "")  # 目录条目应被跳过
        name = self._save_archive("pack.zip", buf.getvalue())

        res = client.get(f"/api/posts/attachment/archive-list?path={name}")
        assert res.status_code == 200
        data = res.get_json()
        assert data["status"] == "success"
        assert data["total"] == 2
        assert [e["name"] for e in data["entries"]] == ["photos/a.jpg", "photos/b.jpg"]
        assert all("size" in e for e in data["entries"])

    def test_tar_gz_listing(self, client):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            content = b"hello"
            info = tarfile.TarInfo("docs/readme.txt")
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))
        name = self._save_archive("docs.tar.gz", buf.getvalue())

        res = client.get(f"/api/posts/attachment/archive-list?path={name}")
        assert res.status_code == 200
        data = res.get_json()
        assert data["entries"][0]["name"] == "docs/readme.txt"

    def test_rejects_path_traversal(self, client):
        res = client.get("/api/posts/attachment/archive-list?path=../config.json")
        assert res.status_code == 400

    def test_rejects_unsupported_type(self, client):
        name = self._save_archive("photo.rar", b"not-a-real-rar")
        res = client.get(f"/api/posts/attachment/archive-list?path={name}")
        assert res.status_code == 400

    def test_missing_file_404(self, client):
        res = client.get("/api/posts/attachment/archive-list?path=no-such.zip")
        assert res.status_code == 404
