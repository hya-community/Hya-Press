"""
HyaPress 目录服务测试

测试 HyaPress 功能：
- 目录结构与周文件夹命名
- 栏目字母（A/B/C/D）映射
- 投稿导出 .md 格式
- 附件归档（班级+姓名+栏目+投稿时间 重命名）
- 字段选项提取与栏目 ABCD 对应生成
"""

import os
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def post_factory(reset_database):
    """创建测试投稿的工厂 fixture"""
    from src.database import get_session, init_db
    from src.models import Post

    init_db()

    def _create(**kwargs):
        defaults = {
            "title": "高一十三班-小明的投稿",
            "content": "我喜欢小红\n第二行内容",
            "class_name": "高一十三班",
            "user_name": "小明",
            "category": "表白墙",
            "submit_time": "2026-03-14 00:14:05",
            "status": "pending",
        }
        defaults.update(kwargs)
        post = Post(**defaults)
        session = get_session()
        session.add(post)
        session.commit()
        return post

    return _create


class TestWeekFolder:
    """测试周文件夹命名"""

    def test_iso_week_format(self):
        from src.services.hyapress import week_folder_name

        # 2026-03-14 属于 2026 年第 11 周
        assert week_folder_name(datetime(2026, 3, 14, 0, 14, 5)) == "2026-W11"

    def test_week_prefix_zero_padded(self):
        from src.services.hyapress import week_folder_name

        assert week_folder_name(datetime(2026, 1, 1)).startswith("2026-W0")


class TestBaseDir:
    """测试 HyaPress 目录结构"""

    def test_base_dir_from_config(self, temp_config, reset_config):
        """base_dir 取自配置并自动创建"""
        from src.services.hyapress import get_base_dir

        base = get_base_dir()
        assert base.name == "HyaPress"
        assert base.is_dir()
        assert str(base) == os.path.join(temp_config["tmpdir"], "HyaPress")

    def test_base_dir_falls_back_to_documents(self, temp_config, reset_config):
        """base_dir 未配置时回退到文档目录的 HyaPress 文件夹"""
        from src.config import Config
        from src.services import hyapress

        cfg = Config()
        original = cfg._config_data.get("hyapress")
        cfg._config_data["hyapress"] = {"enabled": True}
        try:
            base = hyapress.get_base_dir()
            assert base == Path.home() / "Documents" / "HyaPress"
        finally:
            if original is not None:
                cfg._config_data["hyapress"] = original
            else:
                cfg._config_data.pop("hyapress", None)

    def test_output_and_saved_dirs_created(self, temp_config, reset_config):
        """OutPut / Saved 子目录按周自动创建"""
        from src.services.hyapress import get_output_dir, get_saved_dir

        out = get_output_dir("2026-W11")
        saved = get_saved_dir("2026-W11")
        assert out == Path(temp_config["tmpdir"]) / "HyaPress" / "OutPut" / "2026-W11"
        assert saved == Path(temp_config["tmpdir"]) / "HyaPress" / "Saved" / "2026-W11"
        assert out.is_dir() and saved.is_dir()


class TestCategoryLetter:
    """测试栏目字母（A/B/C/D）映射"""

    def test_letter_passthrough(self, temp_config, reset_config):
        """栏目值本身是 A-D 字母时直接使用"""
        from src.services.hyapress import get_category_letter

        assert get_category_letter("A") == "A"
        assert get_category_letter("d") == "D"

    def test_name_reverse_lookup(self, temp_config, reset_config):
        """栏目名按配置映射为字母"""
        from src.services.hyapress import get_category_letter

        assert get_category_letter("表白墙") == "A"
        assert get_category_letter("失物招领") == "B"
        assert get_category_letter("社团活动") == "C"
        assert get_category_letter("其他") == "D"

    def test_unknown_category_keeps_raw(self, temp_config, reset_config):
        """未映射的栏目保留原值"""
        from src.services.hyapress import get_category_letter

        assert get_category_letter("树洞") == "树洞"

    def test_empty_category(self, temp_config, reset_config):
        from src.services.hyapress import get_category_letter

        assert get_category_letter(None) == "?"
        assert get_category_letter("") == "?"


class TestExportPosts:
    """测试投稿导出 .md"""

    def test_block_format(self, temp_config, reset_config, post_factory):
        """导出格式：***班级*** *姓名* **栏目字母** / 正文 / ---"""
        from src.services.hyapress import build_post_block

        post = post_factory()
        block = build_post_block(post)

        lines = block.splitlines()
        assert lines[0] == "***高一十三班*** *小明* **A**"
        assert lines[1] == " 我喜欢小红"
        assert lines[2] == " 第二行内容"
        assert lines[-1] == "---"

    def test_export_writes_week_file(self, temp_config, reset_config, post_factory):
        """导出到 OutPut/<周>/，投稿按周分组"""
        from src.services.hyapress import export_posts

        post = post_factory(submit_time="2026-03-14 00:14:05")   # 2026-W11
        post2 = post_factory(submit_time="2026-03-18 10:00:00")  # 2026-W12

        result = export_posts([post, post2], run_time=datetime(2026, 3, 18, 12, 0, 0))

        assert result["total"] == 2
        assert len(result["files"]) == 2

        base = Path(temp_config["tmpdir"]) / "HyaPress" / "OutPut"
        weeks = {f["week"] for f in result["files"]}
        assert weeks == {"2026-W11", "2026-W12"}

        for f in result["files"]:
            path = Path(f["path"])
            assert path.is_file()
            assert path.parent == base / f["week"]
            assert path.read_text(encoding="utf-8").strip().endswith("---")

    def test_export_block_separated(self, temp_config, reset_config, post_factory):
        """多条投稿以分隔符与换行区分"""
        from src.services.hyapress import export_posts

        p1 = post_factory(user_name="小明")
        p2 = post_factory(user_name="小红")
        result = export_posts([p1, p2], run_time=datetime(2026, 3, 18, 12, 0, 0))

        content = Path(result["files"][0]["path"]).read_text(encoding="utf-8")
        # 每条投稿一个区块，区块之间以 --- 分隔且有空行
        assert content.count("\n---\n") + content.count("\n---") >= 1
        assert "*小明*" in content and "*小红*" in content
        assert "\n\n***" in content  # 区块之间有空行

    def test_export_respects_disabled(self, temp_config, reset_config, post_factory):
        """hyapress.enabled=false 时导出接口跳过（服务层不做拦截，接口层判断）"""
        from src.config import Config
        from src.services.hyapress import is_enabled

        cfg = Config()
        cfg._config_data["hyapress"]["enabled"] = False
        try:
            assert is_enabled() is False
        finally:
            cfg._config_data["hyapress"]["enabled"] = True
        assert is_enabled() is True


class TestArchiveAttachments:
    """测试附件归档（班级+姓名+栏目+投稿时间 重命名）"""

    def _make_source(self, temp_config, name="abcd1234-photo.jpg"):
        from src.services.attachment_downloader import get_save_dir

        source = get_save_dir() / name
        source.write_bytes(b"fake-image-data")
        return source

    def test_archive_renames_and_copies(self, temp_config, reset_config):
        """附件按 班级+姓名+栏目+投稿时间 重命名到 Saved/<周>/"""
        from src.services.hyapress import archive_attachments
        from src.services.attachment_downloader import get_save_dir

        self._make_source(temp_config)
        atts = [{"name": "abcd1234-photo.jpg", "path": "abcd1234-photo.jpg",
                 "url": "https://example.com/photo.jpg", "size": 15}]

        results = archive_attachments(
            atts,
            class_name="高一十三班",
            user_name="小明",
            category="表白墙",
            belong_time=datetime(2026, 3, 14, 0, 14, 5),
        )

        assert len(results) == 1
        saved = Path(results[0]["saved_path"])
        assert saved.name == "高一十三班小明A20260314_001405.jpg"
        assert saved.parent.name == "2026-W11"
        assert saved.parent.parent.name == "Saved"
        assert saved.read_bytes() == b"fake-image-data"
        # 元信息写回附件 dict
        assert atts[0]["saved_name"] == saved.name

    def test_archive_collision_appends_index(self, temp_config, reset_config):
        """同名文件追加序号，避免覆盖"""
        from src.services.hyapress import archive_attachments
        from src.services.attachment_downloader import get_save_dir

        self._make_source(temp_config, "1-a.jpg")
        atts = [{"path": "1-a.jpg"}]

        t = datetime(2026, 3, 14, 0, 14, 5)
        r1 = archive_attachments(atts, "一班", "小明", "A", belong_time=t)
        r2 = archive_attachments(
            [{"path": "1-a.jpg"}], "一班", "小明", "A", belong_time=t
        )
        r3 = archive_attachments(
            [{"path": "1-a.jpg"}], "一班", "小明", "A", belong_time=t
        )

        assert r1[0]["saved_name"] == "一班小明A20260314_001405.jpg"
        assert r2[0]["saved_name"] == "一班小明A20260314_001405_1.jpg"
        assert r3[0]["saved_name"] == "一班小明A20260314_001405_2.jpg"

    def test_archive_skips_when_disabled(self, temp_config, reset_config):
        """hyapress.enabled=false 时不归档"""
        from src.config import Config
        from src.services.hyapress import archive_attachments

        self._make_source(temp_config)
        cfg = Config()
        cfg._config_data["hyapress"]["enabled"] = False
        try:
            results = archive_attachments(
                [{"path": "abcd1234-photo.jpg"}],
                class_name="一班", user_name="小明",
                category="A", belong_time=datetime(2026, 3, 14),
            )
        finally:
            cfg._config_data["hyapress"]["enabled"] = True

        assert results == []

    def test_archive_missing_source_skipped(self, temp_config, reset_config):
        """本地文件不存在时跳过（失败不阻断）"""
        from src.services.hyapress import archive_attachments

        results = archive_attachments(
            [{"path": "not-exists.jpg"}],
            class_name="一班", user_name="小明",
            category="A", belong_time=datetime(2026, 3, 14),
        )
        assert results == []


class TestPreparePostIntegration:
    """测试 prepare_post 统一入库入口触发 HyaPress 归档"""

    def test_prepare_post_archives_downloaded_attachments(
        self, temp_config, reset_config
    ):
        """附件下载成功后自动归档到 Saved/（attachment.enabled=true）"""
        from src.config import Config
        from src.services.attachment_downloader import get_save_dir, prepare_post

        cfg = Config()
        cfg._config_data["attachment"]["enabled"] = True

        try:
            # 预置一个"已下载"的附件文件
            source = get_save_dir() / "u8-photo.png"
            source.write_bytes(b"png-data")

            parsed = {
                "title": "高一十三班-小明的投稿",
                "content": "内容",
                "class_name": "高一十三班",
                "user_name": "小明",
                "category": "表白墙",
                "submit_time": "2026-03-14 00:14:05",
                "attachments": ["https://example.com/photo.png"],
            }

            with patch(
                "src.services.attachment_downloader.process_attachments",
                return_value=[{"name": "u8-photo.png", "path": "u8-photo.png",
                               "url": "https://example.com/photo.png", "size": 8}],
            ):
                post = prepare_post(parsed)

            assert post.attachments[0].get("saved_name") == "高一十三班小明A20260314_001405.png"
            archived = Path(post.attachments[0]["saved_path"])
            assert archived.is_file()
            assert archived.parent.parent.name == "Saved"
        finally:
            cfg._config_data["attachment"]["enabled"] = False


class TestFieldOptions:
    """测试字段选项提取与栏目 ABCD 对应生成"""

    def test_extract_options_from_string_list(self):
        from src.services.field_sync import extract_field_options

        field = {"value": "q4", "label": "投稿栏目", "type": "3",
                 "options": ["表白墙", "失物招领", "社团活动", "其他"]}
        assert extract_field_options(field) == ["表白墙", "失物招领", "社团活动", "其他"]

    def test_extract_options_from_dict_list(self):
        from src.services.field_sync import extract_field_options

        field = {"value": "f1", "options": [{"label": " A 栏目"}, {"label": "B 栏目"}]}
        assert extract_field_options(field) == ["A 栏目", "B 栏目"]

    def test_extract_options_missing(self):
        from src.services.field_sync import extract_field_options

        assert extract_field_options({"value": "q1", "label": "班级"}) == []

    def test_build_category_letters_abcd(self):
        """按选项顺序生成 A/B/C/D 对应"""
        from src.services.field_sync import build_category_letters

        fields = [
            {"value": "q1", "label": "班级"},
            {"value": "q4", "label": "投稿栏目", "type": "3",
             "options": ["表白墙", "失物招领", "社团活动", "其他"]},
        ]
        letters = build_category_letters(fields, "q4")
        assert letters == {"A": "表白墙", "B": "失物招领", "C": "社团活动", "D": "其他"}

    def test_build_category_letters_no_field(self):
        from src.services.field_sync import build_category_letters

        assert build_category_letters([{"value": "q1", "label": "班级"}], "q9") == {}
        assert build_category_letters([{"value": "q1", "label": "班级"}], None) == {}

    def test_build_category_letters_from_values(self):
        """按栏目值首次出现顺序推断字母（表单接口无选项时的回退）"""
        from src.services.field_sync import build_category_letters_from_values

        letters = build_category_letters_from_values(
            ["雅园·杂谈", "雅园·修业", "雅园·杂谈", "雅文·拾光", "雅文·致知"]
        )
        assert letters == {
            "A": "雅园·杂谈", "B": "雅园·修业", "C": "雅文·拾光", "D": "雅文·致知"
        }

    def test_build_category_letters_from_values_empty(self):
        from src.services.field_sync import build_category_letters_from_values

        assert build_category_letters_from_values([]) == {}
        assert build_category_letters_from_values([None, "", "  "]) == {}
