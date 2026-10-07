"""
Flask 主入口

校园墙同步服务的HTTP入口，处理 tduck / 问卷星 / Tally Webhook 并存入数据库。

工作流程：
1. 表单平台收到投稿 -> 触发 Webhook -> 本服务接收
2. 调用 hooks/*_parser 解析表单数据
3. 调用 hooks/content_filter 进行敏感词过滤
4. 调用 hooks/ai_review 进行AI审核（可选）
5. 审核通过 -> 存入数据库（状态为 pending）
6. 后续可通过 API 将数据库中的投稿同步到 Halo 博客
"""

import json
import logging
import os
from datetime import datetime
from typing import Any
from flask import Flask, request, jsonify, send_from_directory
from src.config import config
from src.services.tduck_client import TduckClient
from src.services.wjx_client import WjxClient
from src.services.tally_client import TallyClient
from src.services.halo_client import HaloClient
from src.utils.logger import setup_logger
from src.database import init_db, get_session, close_db
from src.models import Post


# ========== 配置更新白名单（前端可配置项） ==========
# 全部为 config.py 文档声明的可热更新项，保存后原子写入 config.json 并热更新。
# 键为点号嵌套路径，值为类型标记（str/int/bool/tags/secret）。
CONFIG_UPDATE_WHITELIST = {
    "tduck.api_key": "secret",
    "tduck.base_url": "str",
    "tduck.enabled": "bool",
    "tduck.field_ids.class": "str",
    "tduck.field_ids.name": "str",
    "tduck.field_ids.content": "str",
    "tduck.field_ids.category": "str",
    "tduck.field_ids.attachment": "str",
    "tduck.sync.enabled": "bool",
    "tduck.sync.interval_minutes": "int",
    "wjx.api_key": "secret",
    "wjx.activity": "str",
    "wjx.field_ids.class": "str",
    "wjx.field_ids.name": "str",
    "wjx.field_ids.content": "str",
    "wjx.field_ids.category": "str",
    "wjx.field_ids.attachment": "str",
    "wjx.sync.enabled": "bool",
    "wjx.sync.interval_minutes": "int",
    "tally.api_key": "secret",
    "tally.form_id": "str",
    "tally.field_ids.class": "str",
    "tally.field_ids.name": "str",
    "tally.field_ids.content": "str",
    "tally.field_ids.category": "str",
    "tally.field_ids.attachment": "str",
    "tally.sync.enabled": "bool",
    "tally.sync.interval_minutes": "int",
    "halo.enabled": "bool",
    "halo.api_url": "str",
    "halo.api_token": "secret",
    "halo.site_name": "str",
    "halo.timeout": "int",
    "halo.default_category": "str",
    "halo.default_tags": "tags",
    "review.enable_ai_review": "bool",
    "review.ai_review_type": "str",
    "review.openai_api_key": "secret",
    "content_filter.replace_mode": "bool",
    "attachment.enabled": "bool",
    "attachment.save_dir": "str",
    "attachment.max_size_mb": "int",
    "attachment.timeout": "int",
    "hyapress.enabled": "bool",
    "hyapress.base_dir": "str",
}

# 空字符串表示清除（has_* 状态回到未配置）的敏感键
SECRET_KEYS = {"tduck.api_key", "wjx.api_key", "tally.api_key", "halo.api_token", "review.openai_api_key"}


def _coerce_config_value(key: str, value: Any) -> Any:
    """
    按白名单类型校验并转换配置值

    Args:
        key: 配置键（必须是白名单内）
        value: 请求中的原始值

    Returns:
        转换后的配置值

    Raises:
        ValueError: 类型不合法
    """
    kind = CONFIG_UPDATE_WHITELIST[key]

    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{key} 需要布尔值 (true/false)")
        return value

    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError(f"{key} 需要整数")
        try:
            result = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 需要整数")
        if result < 0:
            raise ValueError(f"{key} 不能为负数")
        return result

    if kind == "tags":
        if isinstance(value, str):
            items = [s.strip() for s in value.split(",") if s.strip()]
        elif isinstance(value, list) and all(isinstance(s, str) for s in value):
            items = [s.strip() for s in value if s.strip()]
        else:
            raise ValueError(f"{key} 需要字符串数组")
        return items

    # str / secret
    if not isinstance(value, str):
        raise ValueError(f"{key} 需要字符串")
    return value.strip()


def get_current_platform_name(cfg) -> str:
    """
    获取当前启用的表单平台

    与前端 getCurrentPlatform() 逻辑一致：
    - 恰好一个平台启用时返回该平台（tduck / wjx / tally 三选一）
    - 多启用或全禁用时默认 tduck（向后兼容）
    """
    enabled = []
    if cfg.get("tduck", {}).get("enabled", True):
        enabled.append("tduck")
    if cfg.get("wjx", {}).get("enabled", False):
        enabled.append("wjx")
    if cfg.get("tally", {}).get("enabled", False):
        enabled.append("tally")
    if len(enabled) == 1:
        return enabled[0]
    return "tduck"


def create_app() -> Flask:
    """
    Flask应用工厂函数

    创建并配置Flask应用，注册路由和钩子。
    这里只做基础设施配置，业务逻辑都在 hooks/ 目录下。
    """
    app = Flask(__name__)

    app_config = config.app
    app.config["DEBUG"] = app_config.get("debug", False)
    app.config["HOST"] = app_config.get("host", "0.0.0.0")
    app.config["PORT"] = app_config.get("port", 5000)

    app.url_map.strict_slashes = False

    setup_logger(app_config.get("log_level", "INFO"))
    logger = logging.getLogger(__name__)

    init_db()

    # ========== 请求日志中间件 ==========
    @app.before_request
    def log_request():
        """记录每个请求"""
        logger.info(
            f"请求: {request.method} {request.path} "
            f"来自: {request.remote_addr}"
        )

    @app.after_request
    def log_response(response):
        """记录响应状态"""
        logger.info(
            f"响应: {request.method} {request.path} "
            f"状态: {response.status_code}"
        )
        return response

    # ========== 客户端初始化 ==========
    tduck_client = TduckClient()
    wjx_client = WjxClient()
    tally_client = TallyClient()

    halo_enabled = config.halo.get("enabled", False)
    halo_client = HaloClient() if halo_enabled else None
    if not halo_enabled:
        logger.info("Halo 同步已禁用（config.json 中 halo.enabled = false）")

    # 管理后台静态文件托管
    admin_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "admin")

    @app.route("/admin/")
    def admin_index():
        """管理后台首页"""
        return send_from_directory(admin_dir, "index.html")

    @app.route("/admin/<path:filename>")
    def admin_static(filename):
        """管理后台静态文件"""
        return send_from_directory(admin_dir, filename)

    @app.route("/uploads/<path:filename>")
    def uploads_files(filename):
        """
        附件静态路由（管理后台预览附件）

        每次请求动态读取 attachment.save_dir（支持热更新），
        路径穿越由 send_from_directory 防护。
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.services.attachment_downloader import get_save_dir
        return send_from_directory(get_save_dir(), filename)

    @app.route("/health", methods=["GET"])
    def health_check():
        """健康检查接口，供运维监控系统调用"""
        from src import __version__
        return jsonify({
            "status": "ok",
            "service": "campus-wall-sync",
            "version": __version__,
        })

    @app.route("/webhook/tduck", methods=["POST"])
    def handle_tduck_webhook():
        """
        tduck Webhook 处理接口

        接收 tduck 的投稿数据，依次经过：
        1. 验证 Webhook 数据格式
        2. 解析表单数据（hooks/questionnaire_parser.py）
        3. 敏感词过滤（hooks/content_filter.py）
        4. AI审核（hooks/ai_review.py，可选）
        5. 存入数据库（状态为 pending）

        tduck Webhook 配置：
        - URL: http://your-server:5000/webhook/tduck
        - Method: POST
        - Content-Type: application/json
        """
        # 严格二选一：tduck 被禁用时拒绝接收（函数内局部导入，避免模块级 config 绑定失效）
        from src.config import config as current_config
        if not current_config.tduck.get("enabled", True):
            logger.warning("tduck 平台已禁用，拒绝 Webhook")
            return jsonify({"error": "tduck 平台已禁用", "code": "platform_disabled"}), 403

        logger.info("收到 tduck Webhook 请求")

        try:
            data = request.get_json()
            if not data:
                logger.warning("Webhook 请求体为空")
                return jsonify({"error": "请求体为空"}), 400

            if not tduck_client.validate_webhook_payload(data):
                logger.warning("Webhook 数据格式验证失败")
                return jsonify({"error": "数据格式无效"}), 400

            logger.info(f"接收到 tduck 投稿，ID: {data.get('id')}, 序号: {data.get('serialNumber')}")

            from src.hooks.questionnaire_parser import parse_questionnaire

            parsed_data = parse_questionnaire(data)
            logger.info(f"解析后的数据 - 标题: {parsed_data['title']}, 作者姓名: {parsed_data['user_name']}")

            from src.hooks.content_filter import filter_content

            filtered_result = filter_content(parsed_data)
            if not filtered_result["passed"]:
                logger.warning(f"内容未通过敏感词过滤: {filtered_result['reason']}")
                return jsonify({
                    "status": "filtered",
                    "reason": filtered_result["reason"]
                }), 200

            filtered_data = filtered_result["data"]

            review_config = config.review
            if review_config.get("enable_ai_review", False):
                from src.hooks.ai_review import review_content

                review_result = review_content(filtered_data)
                if not review_result["approved"]:
                    logger.warning(f"内容未通过AI审核: {review_result['reason']}")
                    return jsonify({
                        "status": "pending_review",
                        "reason": review_result["reason"]
                    }), 200

            session = get_session()
            from src.services.attachment_downloader import prepare_post
            post = prepare_post(filtered_data)
            session.add(post)
            session.commit()

            logger.info(f"投稿已存入数据库，ID: {post.id}, 作者: {post.user_name}")
            return jsonify({
                "status": "success",
                "message": "投稿已存入数据库",
                "post_id": post.id,
                "title": filtered_data["title"],
                "author": post.author
            }), 200

        except ValueError as e:
            logger.warning(f"数据验证失败: {str(e)}")
            return jsonify({"error": str(e)}), 400

        except Exception as e:
            logger.error(f"处理 Webhook 时发生错误: {str(e)}", exc_info=True)
            return jsonify({"error": f"服务器内部错误: {str(e)}"}), 500

    @app.route("/webhook/wjx", methods=["POST"])
    def handle_wjx_webhook():
        """
        问卷星数据推送 Webhook 处理接口

        接收问卷星的数据推送（在问卷设置中配置推送地址为 http://your-server:5000/webhook/wjx），
        流程与 tduck Webhook 一致：
        1. 验证数据推送格式
        2. 解析表单数据（hooks/wjx_parser.py）
        3. 敏感词过滤（hooks/content_filter.py）
        4. AI审核（hooks/ai_review.py，可选）
        5. 存入数据库（状态为 pending）

        问卷星数据推送配置：
        - URL: http://your-server:5000/webhook/wjx
        - Method: POST
        - Content-Type: application/json
        """
        # 严格二选一：问卷星被禁用时拒绝接收（函数内局部导入，避免模块级 config 绑定失效）
        from src.config import config as current_config
        if not current_config.wjx.get("enabled", False):
            logger.warning("问卷星平台已禁用，拒绝数据推送")
            return jsonify({"error": "问卷星平台已禁用", "code": "platform_disabled"}), 403

        logger.info("收到问卷星数据推送请求")

        try:
            data = request.get_json()
            if not data:
                logger.warning("数据推送请求体为空")
                return jsonify({"error": "请求体为空"}), 400

            if not wjx_client.validate_push_payload(data):
                logger.warning("数据推送格式验证失败")
                return jsonify({"error": "数据格式无效"}), 400

            logger.info(
                f"接收到问卷星答卷，问卷ID: {data.get('activity')}, "
                f"答卷编号: {data.get('joinid')}"
            )

            from src.hooks.wjx_parser import parse_wjx_push

            parsed_data = parse_wjx_push(data)
            logger.info(f"解析后的数据 - 标题: {parsed_data['title']}, 作者姓名: {parsed_data['user_name']}")

            # 按答卷编号去重（数据推送失败时有重试机制，避免重复入库）
            joinid = parsed_data.get("wjx_joinid")
            if joinid:
                session = get_session()
                existing = session.query(Post).filter(Post.wjx_joinid == joinid).first()
                if existing:
                    logger.info(f"答卷 {joinid} 已存在（ID: {existing.id}），跳过")
                    return jsonify({
                        "status": "duplicate",
                        "message": "答卷已存在，跳过",
                        "post_id": existing.id
                    }), 200

            from src.hooks.content_filter import filter_content

            filtered_result = filter_content(parsed_data)
            if not filtered_result["passed"]:
                logger.warning(f"内容未通过敏感词过滤: {filtered_result['reason']}")
                return jsonify({
                    "status": "filtered",
                    "reason": filtered_result["reason"]
                }), 200

            filtered_data = filtered_result["data"]

            review_config = config.review
            if review_config.get("enable_ai_review", False):
                from src.hooks.ai_review import review_content

                review_result = review_content(filtered_data)
                if not review_result["approved"]:
                    logger.warning(f"内容未通过AI审核: {review_result['reason']}")
                    return jsonify({
                        "status": "pending_review",
                        "reason": review_result["reason"]
                    }), 200

            session = get_session()
            from src.services.attachment_downloader import prepare_post
            post = prepare_post(filtered_data)
            session.add(post)
            session.commit()

            logger.info(f"投稿已存入数据库，ID: {post.id}, 作者: {post.author}")
            return jsonify({
                "status": "success",
                "message": "投稿已存入数据库",
                "post_id": post.id,
                "title": filtered_data["title"],
                "author": post.author
            }), 200

        except ValueError as e:
            logger.warning(f"数据验证失败: {str(e)}")
            return jsonify({"error": str(e)}), 400

        except Exception as e:
            logger.error(f"处理数据推送时发生错误: {str(e)}", exc_info=True)
            return jsonify({"error": f"服务器内部错误: {str(e)}"}), 500

    @app.route("/webhook/tally", methods=["POST"])
    def handle_tally_webhook():
        """
        Tally Webhook 处理接口

        接收 Tally 表单的 Webhook 推送（在 Tally 表单 → Settings → Integrations
        → Webhooks 中配置推送地址为 http://your-server:5000/webhook/tally），
        流程与 tduck/问卷星 Webhook 一致：
        1. 验证 Webhook 数据格式
        2. 解析表单数据（hooks/tally_parser.py）
        3. 敏感词过滤（hooks/content_filter.py）
        4. AI审核（hooks/ai_review.py，可选）
        5. 存入数据库（状态为 pending）

        Tally Webhook 配置：
        - URL: http://your-server:5000/webhook/tally
        - Method: POST
        - Content-Type: application/json
        """
        # 严格二选一：Tally 被禁用时拒绝接收（函数内局部导入，避免模块级 config 绑定失效）
        from src.config import config as current_config
        if not current_config.tally.get("enabled", False):
            logger.warning("Tally 平台已禁用，拒绝 Webhook")
            return jsonify({"error": "Tally 平台已禁用", "code": "platform_disabled"}), 403

        logger.info("收到 Tally Webhook 请求")

        try:
            data = request.get_json()
            if not data:
                logger.warning("Webhook 请求体为空")
                return jsonify({"error": "请求体为空"}), 400

            if not tally_client.validate_webhook_payload(data):
                logger.warning("Webhook 数据格式验证失败")
                return jsonify({"error": "数据格式无效"}), 400

            response_id = (data.get("data") or {}).get("responseId")
            logger.info(f"接收到 Tally 答卷，答卷编号: {response_id}")

            from src.hooks.tally_parser import parse_tally_push

            parsed_data = parse_tally_push(data)
            logger.info(f"解析后的数据 - 标题: {parsed_data['title']}, 作者姓名: {parsed_data['user_name']}")

            # 按答卷编号去重（Webhook 重试时避免重复入库）
            tally_response_id = parsed_data.get("tally_response_id")
            if tally_response_id:
                session = get_session()
                existing = session.query(Post).filter(
                    Post.tally_response_id == tally_response_id
                ).first()
                if existing:
                    logger.info(f"答卷 {tally_response_id} 已存在（ID: {existing.id}），跳过")
                    return jsonify({
                        "status": "duplicate",
                        "message": "答卷已存在，跳过",
                        "post_id": existing.id
                    }), 200

            from src.hooks.content_filter import filter_content

            filtered_result = filter_content(parsed_data)
            if not filtered_result["passed"]:
                logger.warning(f"内容未通过敏感词过滤: {filtered_result['reason']}")
                return jsonify({
                    "status": "filtered",
                    "reason": filtered_result["reason"]
                }), 200

            filtered_data = filtered_result["data"]

            review_config = config.review
            if review_config.get("enable_ai_review", False):
                from src.hooks.ai_review import review_content

                review_result = review_content(filtered_data)
                if not review_result["approved"]:
                    logger.warning(f"内容未通过AI审核: {review_result['reason']}")
                    return jsonify({
                        "status": "pending_review",
                        "reason": review_result["reason"]
                    }), 200

            session = get_session()
            from src.services.attachment_downloader import prepare_post
            post = prepare_post(filtered_data)
            session.add(post)
            session.commit()

            logger.info(f"投稿已存入数据库，ID: {post.id}, 作者: {post.author}")
            return jsonify({
                "status": "success",
                "message": "投稿已存入数据库",
                "post_id": post.id,
                "title": filtered_data["title"],
                "author": post.author
            }), 200

        except ValueError as e:
            logger.warning(f"数据验证失败: {str(e)}")
            return jsonify({"error": str(e)}), 400

        except Exception as e:
            logger.error(f"处理 Webhook 时发生错误: {str(e)}", exc_info=True)
            return jsonify({"error": f"服务器内部错误: {str(e)}"}), 500

    @app.route("/api/posts", methods=["GET"])
    def list_posts():
        """
        获取投稿列表

        Query Parameters:
        - status: 按状态筛选 (pending/synced/rejected)
        - page: 页码，默认 1
        - size: 每页数量，默认 20
        """
        try:
            status = request.args.get("status")
            page = int(request.args.get("page", 1))
            size = int(request.args.get("size", 20))

            session = get_session()
            query = session.query(Post)

            if status:
                query = query.filter(Post.status == status)

            total = query.count()
            posts = query.order_by(Post.created_at.desc()).offset((page - 1) * size).limit(size).all()

            return jsonify({
                "status": "success",
                "total": total,
                "page": page,
                "size": size,
                "posts": [p.to_dict() for p in posts]
            }), 200

        except Exception as e:
            logger.error(f"获取投稿列表失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/posts/<int:post_id>", methods=["GET"])
    def get_post(post_id: int):
        """获取单条投稿详情"""
        try:
            session = get_session()
            post = session.query(Post).filter(Post.id == post_id).first()

            if not post:
                return jsonify({"error": "投稿不存在"}), 404

            return jsonify({
                "status": "success",
                "post": post.to_dict()
            }), 200

        except Exception as e:
            logger.error(f"获取投稿详情失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/posts/<int:post_id>/reject", methods=["POST"])
    def reject_post(post_id: int):
        """拒绝投稿（标记为 rejected）"""
        try:
            session = get_session()
            post = session.query(Post).filter(Post.id == post_id).first()

            if not post:
                return jsonify({"error": "投稿不存在"}), 404

            post.status = "rejected"
            session.commit()

            logger.info(f"投稿 {post_id} 已标记为拒绝")
            return jsonify({
                "status": "success",
                "message": "投稿已拒绝",
                "post": post.to_dict()
            }), 200

        except Exception as e:
            logger.error(f"拒绝投稿失败: {str(e)}")
            return jsonify({"error": str(e)}), 500

    def _cleanup_post_attachment_files(post) -> List[str]:
        """
        清理投稿下载到本地的附件文件

        供单条删除与批量删除复用，失败不阻断删除流程。

        Returns:
            成功清理的文件名列表
        """
        deleted_files = []
        if not post.attachments:
            return deleted_files
        from src.services.attachment_downloader import get_save_dir
        save_dir = get_save_dir()
        for att in post.attachments or []:
            path = att.get("path") if isinstance(att, dict) else None
            if not path:
                continue
            try:
                target = save_dir / path
                if target.is_file():
                    target.unlink()
                    deleted_files.append(path)
            except Exception as e:
                logger.warning(f"删除附件文件失败: {path}: {e}")
        return deleted_files

    @app.route("/api/posts/<int:post_id>/delete", methods=["POST"])
    def delete_post(post_id: int):
        """删除投稿（数据库记录 + 本地附件文件）"""
        try:
            session = get_session()
            post = session.query(Post).filter(Post.id == post_id).first()

            if not post:
                return jsonify({"error": "投稿不存在"}), 404

            # 清理该投稿下载到本地的附件文件（失败不阻断删除）
            deleted_files = _cleanup_post_attachment_files(post)

            session.delete(post)
            session.commit()

            logger.info(f"投稿 {post_id} 已删除（清理附件文件 {deleted_files} 个）")
            return jsonify({
                "status": "success",
                "message": "投稿已删除",
                "deleted_files": deleted_files
            }), 200

        except Exception as e:
            logger.error(f"删除投稿失败: {str(e)}")
            return jsonify({"error": str(e)}), 500

    @app.route("/api/posts/batch-reject", methods=["POST"])
    def batch_reject_posts():
        """
        批量拒绝投稿（标记为 rejected）

        Request Body:
        {
            "post_ids": [1, 2, 3]   // 必填，要拒绝的投稿 ID 列表
        }
        """
        try:
            body = request.get_json(silent=True) or {}
            post_ids = body.get("post_ids")
            if not isinstance(post_ids, list) or not post_ids:
                return jsonify({"error": "post_ids 不能为空，需传入投稿 ID 数组"}), 400

            session = get_session()
            posts = session.query(Post).filter(Post.id.in_(post_ids)).all()
            found_ids = {p.id for p in posts}

            for post in posts:
                if post.status != "rejected":
                    post.status = "rejected"
            session.commit()

            logger.info(f"批量拒绝完成: {len(found_ids)}/{len(post_ids)} 条")
            return jsonify({
                "status": "success",
                "message": f"已拒绝 {len(found_ids)} 条投稿",
                "rejected": sorted(found_ids),
                "missing": sorted(set(post_ids) - found_ids),
            }), 200

        except Exception as e:
            logger.error(f"批量拒绝投稿失败: {str(e)}")
            return jsonify({"error": str(e)}), 500

    @app.route("/api/posts/batch-delete", methods=["POST"])
    def batch_delete_posts():
        """
        批量删除投稿（数据库记录 + 本地附件文件）

        Request Body:
        {
            "post_ids": [1, 2, 3]   // 必填，要删除的投稿 ID 列表
        }
        """
        try:
            body = request.get_json(silent=True) or {}
            post_ids = body.get("post_ids")
            if not isinstance(post_ids, list) or not post_ids:
                return jsonify({"error": "post_ids 不能为空，需传入投稿 ID 数组"}), 400

            session = get_session()
            posts = session.query(Post).filter(Post.id.in_(post_ids)).all()
            found_ids = {p.id for p in posts}

            deleted_files = 0
            for post in posts:
                # 清理该投稿下载到本地的附件文件（失败不阻断删除）
                deleted_files += len(_cleanup_post_attachment_files(post))
                session.delete(post)
            session.commit()

            logger.info(f"批量删除完成: {len(found_ids)}/{len(post_ids)} 条，清理附件 {deleted_files} 个")
            return jsonify({
                "status": "success",
                "message": f"已删除 {len(found_ids)} 条投稿（清理附件 {deleted_files} 个）",
                "deleted": sorted(found_ids),
                "deleted_files": deleted_files,
                "missing": sorted(set(post_ids) - found_ids),
            }), 200

        except Exception as e:
            logger.error(f"批量删除投稿失败: {str(e)}")
            return jsonify({"error": str(e)}), 500

    @app.route("/api/posts/attachment/archive-list", methods=["GET"])
    def list_archive_contents():
        """
        压缩包附件内容预览

        Query Parameters:
        - path: 附件本地文件名（attachment 元信息中的 path 字段）

        仅支持 zip（zipfile）与 tar/tar.gz/tgz/bz2（tarfile），
        其他类型返回 400。最多返回前 200 个条目。

        Returns:
        {
            "status": "success",
            "name": "xxx.zip",
            "total": 12,           // 条目总数
            "truncated": false,    // 是否被截断
            "entries": [{"name": "img/a.jpg", "size": 1024}, ...]  // 仅文件条目
        }
        """
        from src.services.attachment_downloader import get_save_dir

        try:
            name = (request.args.get("path") or "").strip()
            if not name or "/" in name or "\\" in name or ".." in name:
                return jsonify({"error": "无效的附件路径"}), 400

            save_dir = get_save_dir().resolve()
            target = (save_dir / name).resolve()
            if target != save_dir and save_dir not in target.parents:
                return jsonify({"error": "无效的附件路径"}), 400
            if not target.is_file():
                return jsonify({"error": "附件文件不存在"}), 404

            max_entries = 200
            entries = []

            lower = name.lower()
            if lower.endswith(".zip"):
                import zipfile
                with zipfile.ZipFile(target) as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        entries.append({"name": info.filename, "size": info.file_size})
            elif lower.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
                import tarfile
                with tarfile.open(target, "r:*") as tf:
                    for member in tf.getmembers():
                        if not member.isfile():
                            continue
                        entries.append({"name": member.name, "size": member.size})
            else:
                return jsonify({"error": "仅支持 zip / tar 压缩包的内容预览"}), 400

            total = len(entries)
            entries = sorted(entries, key=lambda e: e["name"])[:max_entries]
            return jsonify({
                "status": "success",
                "name": name,
                "total": total,
                "truncated": total > max_entries,
                "entries": entries,
            }), 200

        except Exception as e:
            logger.warning(f"压缩包预览失败: {str(e)}")
            return jsonify({"error": f"压缩包读取失败: {str(e)}"}), 400

    @app.route("/api/posts/sync-to-halo", methods=["POST"])
    def sync_to_halo():
        """
        将待同步的投稿同步到 Halo 博客

        Request Body (可选):
        {
            "post_ids": [1, 2, 3],  // 指定投稿ID，不传则同步所有 pending 状态
            "mode": "append"        // append: 追加到已有文章, new: 创建新文章
        }

        追加模式：将多条投稿合并到一篇 Halo 文章中
        """
        try:
            halo_enabled = config.halo.get("enabled", False)
            if not halo_enabled:
                return jsonify({
                    "status": "skipped",
                    "message": "Halo 同步已禁用（config.json 中 halo.enabled = false）",
                    "hint": "如需启用，请将 config.json 中的 halo.enabled 设为 true"
                }), 200

            body = request.get_json(silent=True) or {}
            post_ids = body.get("post_ids")
            mode = body.get("mode", "new")

            session = get_session()
            query = session.query(Post).filter(Post.status == "pending")

            if post_ids:
                query = query.filter(Post.id.in_(post_ids))

            posts = query.order_by(Post.created_at.asc()).all()

            if not posts:
                return jsonify({
                    "status": "success",
                    "message": "没有待同步的投稿",
                    "synced_count": 0
                }), 200

            if mode == "append":
                result = _sync_posts_append_mode(posts, halo_client, session, logger)
            else:
                result = _sync_posts_new_mode(posts, halo_client, session, logger)

            return jsonify(result), 200

        except Exception as e:
            logger.error(f"同步到 Halo 失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    def _sync_posts_new_mode(posts, halo_client, session, logger):
        """每条投稿创建一篇新文章"""
        success_count = 0
        error_count = 0

        for post in posts:
            try:
                halo_result = halo_client.create_post(
                    title=post.title,
                    content=post.to_markdown(),
                    tags=post.tags
                )

                halo_post_name = halo_result.get("metadata", {}).get("name", "")
                post.status = "synced"
                post.halo_post_id = halo_post_name
                post.synced_at = datetime.now()
                session.commit()

                success_count += 1
                logger.info(f"投稿 {post.id} 已同步到 Halo，文章 name: {halo_post_name}")

            except Exception as e:
                error_count += 1
                logger.error(f"同步投稿 {post.id} 失败: {str(e)}", exc_info=True)

        return {
            "status": "completed",
            "mode": "new",
            "total": len(posts),
            "synced_count": success_count,
            "error_count": error_count
        }

    def _sync_posts_append_mode(posts, halo_client, session, logger):
        """将多条投稿追加到一篇已有文章"""
        if not posts:
            return {
                "status": "completed",
                "mode": "append",
                "total": 0,
                "synced_count": 0
            }

        combined_content = "# 校园墙投稿合集\n\n"
        combined_content += f"共 {len(posts)} 条投稿\n\n---\n\n"

        for i, post in enumerate(posts, 1):
            combined_content += f"## 投稿 {i}: {post.title}\n\n"
            combined_content += post.to_markdown()
            combined_content += "\n\n---\n\n"

        title = f"校园墙投稿合集 ({datetime.now().strftime('%Y-%m-%d')})"

        try:
            halo_result = halo_client.create_post(
                title=title,
                content=combined_content,
                tags=["校园墙投稿"]
            )

            halo_post_name = halo_result.get("metadata", {}).get("name", "")

            for post in posts:
                post.status = "synced"
                post.halo_post_id = halo_post_name
                post.synced_at = datetime.now()

            session.commit()

            logger.info(f"{len(posts)} 条投稿已合并同步到 Halo，文章 name: {halo_post_name}")

            return {
                "status": "completed",
                "mode": "append",
                "total": len(posts),
                "synced_count": len(posts),
                "halo_post_id": halo_post_name
            }

        except Exception as e:
            logger.error(f"合并同步失败: {str(e)}", exc_info=True)
            raise

    @app.route("/api/tduck/sync", methods=["POST"])
    def sync_tduck_data():
        """
        手动触发 tduck 数据同步

        从 tduck API 获取所有表单数据并存入数据库。
        用于首次迁移或补同步历史数据。

        Request Body (可选):
        {
            "start_time": "2026-03-01 00:00:00",
            "end_time": "2026-03-14 23:59:59"
        }
        """
        logger.info("收到手动同步请求")

        try:
            body = request.get_json(silent=True) or {}
            start_time = body.get("start_time")
            end_time = body.get("end_time")

            if start_time or end_time:
                data = tduck_client.get_form_data(
                    page=1,
                    size=1000,
                    start_time=start_time,
                    end_time=end_time
                )
                records = data.get("records", [])
            else:
                records = tduck_client.get_all_form_data()

            logger.info(f"获取到 {len(records)} 条记录，开始同步...")

            from src.hooks.questionnaire_parser import parse_questionnaire
            from src.hooks.content_filter import filter_content

            session = get_session()
            success_count = 0
            skip_count = 0
            error_count = 0

            for record in records:
                try:
                    parsed_data = parse_questionnaire(record)

                    filtered_result = filter_content(parsed_data)
                    if not filtered_result["passed"]:
                        logger.warning(f"跳过记录 {record.get('id')}: 未通过敏感词过滤")
                        skip_count += 1
                        continue

                    filtered_data = filtered_result["data"]

                    existing = session.query(Post).filter(
                        Post.tduck_id == filtered_data.get("tduck_id")
                    ).first()

                    if existing:
                        logger.debug(f"记录 {filtered_data.get('tduck_id')} 已存在，跳过")
                        skip_count += 1
                        continue

                    from src.services.attachment_downloader import prepare_post
                    post = prepare_post(filtered_data)
                    session.add(post)
                    session.commit()

                    success_count += 1
                    logger.info(f"成功同步记录 {filtered_data.get('tduck_id')}: {filtered_data['title']}")

                except ValueError as e:
                    logger.warning(f"跳过无效记录 {record.get('id')}: {e}")
                    skip_count += 1

                except Exception as e:
                    logger.error(f"同步记录 {record.get('id')} 失败: {e}")
                    error_count += 1

            return jsonify({
                "status": "completed",
                "total": len(records),
                "success": success_count,
                "skipped": skip_count,
                "error": error_count
            }), 200

        except Exception as e:
            logger.error(f"同步数据时发生错误: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/wjx/sync", methods=["POST"])
    def sync_wjx_data():
        """
        手动触发问卷星数据同步

        从问卷星开放平台 API 获取答卷数据并存入数据库。
        用于首次迁移或补同步历史答卷。

        需要 config.json 中配置:
        - wjx.api_key（开放平台 ApiKey）
        - wjx.activity（问卷 ID）

        去重规则：按答卷编号（wjx_joinid）去重；
        答卷编号缺失时按（问卷ID + 提交时间 + 内容）组合去重。
        """
        logger.info("收到问卷星手动同步请求")

        try:
            records = wjx_client.get_responses()
            logger.info(f"获取到 {len(records)} 条答卷，开始同步...")

            from src.hooks.wjx_parser import parse_wjx_push
            from src.hooks.content_filter import filter_content

            session = get_session()
            success_count = 0
            skip_count = 0
            error_count = 0

            for record in records:
                try:
                    parsed_data = parse_wjx_push(record)

                    # 去重：答卷编号优先，缺失时用（问卷ID+提交时间+内容）组合
                    joinid = parsed_data.get("wjx_joinid")
                    existing = None
                    if joinid:
                        existing = session.query(Post).filter(
                            Post.wjx_joinid == joinid
                        ).first()
                    else:
                        existing = session.query(Post).filter(
                            Post.wjx_activity == parsed_data.get("wjx_activity"),
                            Post.submit_time == parsed_data.get("submit_time"),
                            Post.content == parsed_data.get("content"),
                        ).first()

                    if existing:
                        logger.debug(f"答卷 {joinid or '（无编号）'} 已存在，跳过")
                        skip_count += 1
                        continue

                    filtered_result = filter_content(parsed_data)
                    if not filtered_result["passed"]:
                        logger.warning(f"跳过答卷 {joinid or record.get('joinid')}: 未通过敏感词过滤")
                        skip_count += 1
                        continue

                    filtered_data = filtered_result["data"]

                    from src.services.attachment_downloader import prepare_post
                    post = prepare_post(filtered_data)
                    session.add(post)
                    session.commit()

                    success_count += 1
                    logger.info(f"成功同步答卷 {joinid or '（无编号）'}: {filtered_data['title']}")

                except ValueError as e:
                    logger.warning(f"跳过无效答卷 {record.get('joinid')}: {e}")
                    skip_count += 1

                except Exception as e:
                    logger.error(f"同步答卷 {record.get('joinid')} 失败: {e}")
                    error_count += 1

            return jsonify({
                "status": "completed",
                "total": len(records),
                "success": success_count,
                "skipped": skip_count,
                "error": error_count
            }), 200

        except Exception as e:
            logger.error(f"同步问卷星数据时发生错误: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/tally/sync", methods=["POST"])
    def sync_tally_data():
        """
        手动触发 Tally 数据同步

        从 Tally API 获取答卷数据并存入数据库。
        用于首次迁移或补同步历史答卷。

        需要 config.json 中配置:
        - tally.api_key（Tally API Key）
        - tally.form_id（表单 ID）

        去重规则：按答卷编号（tally_response_id）去重。
        """
        logger.info("收到 Tally 手动同步请求")

        try:
            records = tally_client.get_responses()
            logger.info(f"获取到 {len(records)} 条答卷，开始同步...")

            from src.hooks.tally_parser import parse_tally_push
            from src.hooks.content_filter import filter_content

            session = get_session()
            success_count = 0
            skip_count = 0
            error_count = 0

            for record in records:
                try:
                    parsed_data = parse_tally_push(record)

                    # 去重：按答卷编号（responseId）
                    response_id = parsed_data.get("tally_response_id")
                    existing = None
                    if response_id:
                        existing = session.query(Post).filter(
                            Post.tally_response_id == response_id
                        ).first()

                    if existing:
                        logger.debug(f"答卷 {response_id or '（无编号）'} 已存在，跳过")
                        skip_count += 1
                        continue

                    filtered_result = filter_content(parsed_data)
                    if not filtered_result["passed"]:
                        logger.warning(f"跳过答卷 {response_id or record.get('responseId')}: 未通过敏感词过滤")
                        skip_count += 1
                        continue

                    filtered_data = filtered_result["data"]

                    from src.services.attachment_downloader import prepare_post
                    post = prepare_post(filtered_data)
                    session.add(post)
                    session.commit()

                    success_count += 1
                    logger.info(f"成功同步答卷 {response_id or '（无编号）'}: {filtered_data['title']}")

                except ValueError as e:
                    logger.warning(f"跳过无效答卷 {record.get('responseId')}: {e}")
                    skip_count += 1

                except Exception as e:
                    logger.error(f"同步答卷 {record.get('responseId')} 失败: {e}")
                    error_count += 1

            return jsonify({
                "status": "completed",
                "total": len(records),
                "success": success_count,
                "skipped": skip_count,
                "error": error_count
            }), 200

        except Exception as e:
            logger.error(f"同步 Tally 数据时发生错误: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/tduck/fields", methods=["GET"])
    def get_tduck_fields():
        """
        获取 tduck 表单字段定义

        用于查看表单字段ID，方便配置 questionnaire_parser.py
        """
        try:
            fields = tduck_client.get_form_fields()
            return jsonify({
                "status": "success",
                "fields": [
                    {
                        "value": f.get("value"),
                        "label": f.get("label"),
                        "type": f.get("type")
                    }
                    for f in fields
                ]
            }), 200

        except Exception as e:
            logger.error(f"获取字段定义失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/wjx/fields", methods=["GET"])
    def get_wjx_fields():
        """
        获取问卷星问卷题目定义

        用于查看问卷的题目列表（q1, q2, ...），
        方便配置 config.json 中的 wjx.field_ids。
        """
        try:
            info = wjx_client.get_form_info()
            return jsonify({
                "status": "success",
                "info": info
            }), 200

        except Exception as e:
            logger.error(f"获取问卷题目失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/tally/fields", methods=["GET"])
    def get_tally_fields():
        """
        获取 Tally 表单字段定义

        用于查看表单的题目 ID（随机短 ID，如 EKOE2N），
        方便配置 config.json 中的 tally.field_ids。
        """
        try:
            fields = tally_client.get_form_fields()
            return jsonify({
                "status": "success",
                "fields": fields
            }), 200

        except Exception as e:
            logger.error(f"获取表单字段失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/test/halo", methods=["GET"])
    def test_halo_connection():
        """测试 Halo 博客连接"""
        if not halo_client:
            return jsonify({
                "status": "disabled",
                "message": "Halo 同步已禁用",
                "hint": "请将 config.json 中的 halo.enabled 设为 true"
            }), 200
        try:
            result = halo_client.test_connection()
            return jsonify(result)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/test/halo/categories", methods=["GET"])
    def get_halo_categories():
        """
        获取 Halo 分类列表

        返回分类的 metadata.name，配置时需要使用这个 name 而不是显示名称
        """
        if not halo_client:
            return jsonify({
                "status": "disabled",
                "message": "Halo 同步已禁用"
            }), 200
        try:
            categories = halo_client.list_categories()
            return jsonify({
                "status": "success",
                "categories": categories,
                "hint": "配置 config.json 中的 default_category 时，请使用 name 字段的值"
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/test/halo/tags", methods=["GET"])
    def get_halo_tags():
        """
        获取 Halo 标签列表

        返回标签的 metadata.name，配置时需要使用这个 name 而不是显示名称
        """
        if not halo_client:
            return jsonify({
                "status": "disabled",
                "message": "Halo 同步已禁用"
            }), 200
        try:
            tags = halo_client.list_tags()
            return jsonify({
                "status": "success",
                "tags": tags,
                "hint": "配置 config.json 中的 default_tags 时，请使用 name 字段的值"
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/test/tduck", methods=["GET"])
    def test_tduck_connection():
        """测试 tduck API 连接"""
        try:
            fields = tduck_client.get_form_fields()
            return jsonify({
                "status": "ok",
                "message": f"成功连接到 tduck API，表单包含 {len(fields)} 个字段"
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/test/wjx", methods=["GET"])
    def test_wjx_connection():
        """测试问卷星开放平台 API 连接"""
        try:
            info = wjx_client.get_form_info()
            return jsonify({
                "status": "ok",
                "message": "成功连接到问卷星开放平台 API",
                "activity": wjx_client.activity
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/test/tally", methods=["GET"])
    def test_tally_connection():
        """测试 Tally API 连接"""
        try:
            fields = tally_client.get_form_fields()
            return jsonify({
                "status": "ok",
                "message": f"成功连接到 Tally API，表单包含 {len(fields)} 个字段",
                "form_id": tally_client.form_id
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/api/scheduler/status", methods=["GET"])
    def get_scheduler_status():
        """
        获取定时任务状态

        返回定时任务是否运行、下次执行时间等信息
        """
        try:
            from src.scheduler import get_scheduler_status
            status = get_scheduler_status()
            return jsonify({
                "status": "success",
                "scheduler": status
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/api/scheduler/run", methods=["POST"])
    def run_sync_manually():
        """
        手动触发一次同步

        立即执行所有启用了定时同步的表单平台（tduck / 问卷星 / Tally），
        各平台函数内部会检查自身 enabled，未启用的平台直接跳过。
        """
        try:
            from src.scheduler import sync_tduck_data, sync_wjx_data, sync_tally_data
            sync_tduck_data()
            sync_wjx_data()
            sync_tally_data()
            return jsonify({
                "status": "success",
                "message": "同步任务已执行"
            })
        except Exception as e:
            logger.error(f"手动同步失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/config/reload", methods=["POST"])
    def reload_config():
        """
        热更新配置

        重新加载 config.json 文件，无需重启服务即可更新：
        - tduck API Key
        - Halo API Token
        - 其他配置项

        使用方法：
        1. 修改 config.json 文件
        2. 调用 POST /api/config/reload
        3. 新配置立即生效

        注意：
        - 数据库路径更改需要重启服务
        - app.host 和 app.port 更改需要重启服务
        """
        try:
            success = config.reload()
            if success:
                logger.info("配置热更新成功")
                return jsonify({
                    "status": "success",
                    "message": "配置已重新加载",
                    "config_path": config.get_config_path(),
                    "hint": "以下配置已更新：tduck.api_key, wjx.api_key, tally.api_key, halo.api_token 等"
                })
            else:
                return jsonify({
                    "status": "error",
                    "message": "配置重新加载失败"
                }), 500
        except Exception as e:
            logger.error(f"配置热更新失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/config/platform", methods=["POST"])
    def switch_platform():
        """
        切换表单平台（tduck / 问卷星 / Tally 严格互斥）

        将所选平台的 enabled 标记写入 config.json 并热更新：
        - 所选平台启用，其他平台自动禁用
        - 被禁用平台的 Webhook 将返回 403
        - 只修改 enabled 标记，不触碰 api_key 等敏感配置

        使用方法：
        POST /api/config/platform
        Body: {"platform": "tduck" | "wjx" | "tally"}
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.config import config as current_config

        try:
            body = request.get_json(silent=True) or {}
            platform = body.get("platform")

            if platform not in ("tduck", "wjx", "tally"):
                return jsonify({"error": "无效的平台，仅支持 tduck、wjx 或 tally"}), 400

            config_path = current_config.get_config_path()
            if not config_path:
                return jsonify({"error": "未找到配置文件路径"}), 500

            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)

            # 互斥启用：所选平台启用，其他禁用（setdefault 兼容配置段缺失的情况）
            raw.setdefault("tduck", {})["enabled"] = (platform == "tduck")
            raw.setdefault("wjx", {})["enabled"] = (platform == "wjx")
            raw.setdefault("tally", {})["enabled"] = (platform == "tally")

            # 先写临时文件再原子替换，防止中途崩溃损坏配置文件
            tmp_path = config_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=4)
            os.replace(tmp_path, config_path)

            if not current_config.reload():
                return jsonify({"error": "配置热更新失败"}), 500

            logger.info(f"表单平台已切换为: {platform}")
            return jsonify({
                "status": "success",
                "platform": platform,
                "tduck_enabled": current_config.tduck.get("enabled", True),
                "wjx_enabled": current_config.wjx.get("enabled", False),
                "tally_enabled": current_config.tally.get("enabled", False),
                "config_path": config_path
            })
        except Exception as e:
            logger.error(f"切换表单平台失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/config/wjx", methods=["POST"])
    def save_wjx_config():
        """
        保存问卷星配置（api_key / activity）到 config.json 并热更新

        供管理页前端填写问卷信息使用，无需手动编辑 config.json。

        使用方法：
        POST /api/config/wjx
        Body: {"api_key": "xxx", "activity": "5657754"}
        - 字段可选，未传的字段保持原值
        - api_key 留空字符串可清除已配置的 key

        注意：本接口不校验 api_key 是否有效（需要调用 /api/wjx/sync 或测试接口验证）。
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.config import config as current_config

        try:
            body = request.get_json(silent=True) or {}
            allowed = ("api_key", "activity")
            updates = {k: v for k, v in body.items() if k in allowed}
            if not updates:
                return jsonify({"error": "没有可保存的字段，支持: api_key, activity"}), 400

            config_path = current_config.get_config_path()
            if not config_path:
                return jsonify({"error": "未找到配置文件路径"}), 500

            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)

            wjx = raw.setdefault("wjx", {})
            for key, value in updates.items():
                wjx[key] = value

            # 先写临时文件再原子替换，防止中途崩溃损坏配置文件
            tmp_path = config_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=4)
            os.replace(tmp_path, config_path)

            if not current_config.reload():
                return jsonify({"error": "配置热更新失败"}), 500

            logger.info(f"问卷星配置已保存: {list(updates.keys())}")
            return jsonify({
                "status": "success",
                "message": "问卷星配置已保存并生效",
                "activity": current_config.wjx.get("activity", ""),
                "has_api_key": bool(current_config.wjx.get("api_key")),
                "config_path": config_path
            })
        except Exception as e:
            logger.error(f"保存问卷星配置失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/config/update", methods=["POST"])
    def update_config():
        """
        通用配置更新接口（前端配置页使用）

        将配置项写入 config.json 并热更新，无需手动编辑配置文件。
        前端的所有配置（tduck/问卷星/Halo/审核/内容过滤/字段映射）都通过本接口保存。

        使用方法：
        POST /api/config/update
        Body: {"tduck.api_key": "xxx", "halo.api_url": "https://...", ...}

        规则：
        - 键为点号嵌套路径，仅允许白名单（CONFIG_UPDATE_WHITELIST）内的配置项
        - 布尔键传 JSON 布尔值；interval_minutes/timeout 传整数
        - api_key/api_token 传空字符串表示清除已配置的密钥
        - 修改定时同步（*.sync.*）后自动重排调度任务，无需重启
        - 字段映射（field_ids）保存后解析器动态读取，立即生效
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.config import config as current_config

        try:
            body = request.get_json(silent=True) or {}
            if not isinstance(body, dict) or not body:
                return jsonify({
                    "error": "请求体必须是非空 JSON 对象，如 {\"halo.api_url\": \"...\"}"
                }), 400

            updates = {}
            for key, value in body.items():
                if key not in CONFIG_UPDATE_WHITELIST:
                    return jsonify({"error": f"不允许的配置项: {key}"}), 400
                try:
                    updates[key] = _coerce_config_value(key, value)
                except ValueError as e:
                    return jsonify({"error": str(e)}), 400

            config_path = current_config.get_config_path()
            if not config_path:
                return jsonify({"error": "未找到配置文件路径"}), 500

            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)

            for key, value in updates.items():
                parts = key.split(".")
                node = raw
                for part in parts[:-1]:
                    child = node.setdefault(part, {})
                    if not isinstance(child, dict):
                        child = {}
                        node[part] = child
                    node = child
                leaf = parts[-1]
                # 敏感字段空字符串 = 清除（has_* 状态回到未配置）
                if value == "" and key in SECRET_KEYS:
                    node.pop(leaf, None)
                else:
                    node[leaf] = value

            # 先写临时文件再原子替换，防止中途崩溃损坏配置文件
            tmp_path = config_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=4)
            os.replace(tmp_path, config_path)

            if not current_config.reload():
                return jsonify({"error": "配置热更新失败"}), 500

            # 定时同步配置变化时重排调度任务，无需重启
            if any(k.startswith(("tduck.sync.", "wjx.sync.", "tally.sync.")) for k in updates):
                from src.scheduler import reschedule_jobs
                reschedule_jobs()

            logger.info(f"配置已更新: {list(updates.keys())}")
            return jsonify({
                "status": "success",
                "message": "配置已保存并生效",
                "updated": list(updates.keys()),
                "config_path": config_path,
            })
        except Exception as e:
            logger.error(f"更新配置失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/config/info", methods=["GET"])
    def get_config_info():
        """
        获取当前配置信息

        返回配置文件路径和主要配置项（不返回敏感信息）
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.config import config as current_config

        try:
            return jsonify({
                "status": "success",
                "config_path": current_config.get_config_path(),
                "tduck": {
                    "enabled": current_config.tduck.get("enabled", False),
                    "base_url": current_config.tduck.get("base_url"),
                    "has_api_key": bool(current_config.tduck.get("api_key")),
                    "field_ids": current_config.tduck.get("field_ids", {}),
                    "sync_enabled": current_config.tduck.get("sync", {}).get("enabled", False),
                    "sync_interval": current_config.tduck.get("sync", {}).get("interval_minutes", 5)
                },
                "wjx": {
                    "enabled": current_config.wjx.get("enabled", False),
                    "base_url": current_config.wjx.get("base_url"),
                    "activity": current_config.wjx.get("activity"),
                    "has_api_key": bool(current_config.wjx.get("api_key")),
                    "field_ids": current_config.wjx.get("field_ids", {}),
                    "sync_enabled": current_config.wjx.get("sync", {}).get("enabled", False),
                    "sync_interval": current_config.wjx.get("sync", {}).get("interval_minutes", 5)
                },
                "tally": {
                    "enabled": current_config.tally.get("enabled", False),
                    "base_url": current_config.tally.get("base_url"),
                    "form_id": current_config.tally.get("form_id"),
                    "has_api_key": bool(current_config.tally.get("api_key")),
                    "field_ids": current_config.tally.get("field_ids", {}),
                    "sync_enabled": current_config.tally.get("sync", {}).get("enabled", False),
                    "sync_interval": current_config.tally.get("sync", {}).get("interval_minutes", 5)
                },
                "halo": {
                    "enabled": current_config.halo.get("enabled", False),
                    "api_url": current_config.halo.get("api_url"),
                    "has_api_token": bool(current_config.halo.get("api_token")),
                    "site_name": current_config.halo.get("site_name"),
                    "timeout": current_config.halo.get("timeout"),
                    "default_category": current_config.halo.get("default_category"),
                    "default_tags": current_config.halo.get("default_tags", [])
                },
                "review": {
                    "enable_ai_review": current_config.review.get("enable_ai_review", False),
                    "ai_review_type": current_config.review.get("ai_review_type"),
                    "has_openai_api_key": bool(current_config.review.get("openai_api_key"))
                },
                "content_filter": {
                    "replace_mode": current_config.content_filter.get("replace_mode", True)
                },
                "attachment": {
                    "enabled": current_config.attachment.get("enabled", False),
                    "save_dir": current_config.attachment.get("save_dir"),
                    "max_size_mb": current_config.attachment.get("max_size_mb"),
                    "timeout": current_config.attachment.get("timeout")
                },
                "hyapress": {
                    "enabled": current_config.hyapress.get("enabled", True),
                    "base_dir": current_config.hyapress.get("base_dir") or "",
                    "categories": current_config.hyapress.get("categories", {})
                }
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/api/config/fields", methods=["GET"])
    def get_config_fields():
        """
        获取表单平台字段定义与映射建议（字段同步功能）

        Query Parameters:
        - platform: tduck / wjx / tally，缺省自动取当前启用的平台
          （多启用/全禁用时默认 tduck，与前端 getCurrentPlatform() 一致）

        返回:
        {
            "platform": "tduck",
            "fields": [{"value", "label", "type"}],    # 平台字段定义
            "mapping": {"class", "name", "content", "category", "attachment"},   # 当前 config 中的映射（可为 null）
            "suggested": {"class", "name", "content", "category", "attachment"}  # 按 label 关键词的自动建议
        }

        字段拉取失败时返回 200 + {"status": "error", "message"}，
        前端可提示原因而不阻断页面。
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.config import config as current_config

        platform = request.args.get("platform") or get_current_platform_name(current_config)

        try:
            if platform not in ("tduck", "wjx", "tally"):
                return jsonify({"error": "无效的平台，仅支持 tduck、wjx 或 tally"}), 400

            from src.services.field_sync import (
                build_wjx_field_list,
                build_category_letters,
                build_category_letters_from_values,
                extract_field_options,
                suggest_field_mapping,
            )

            if platform == "tduck":
                fields = tduck_client.get_form_fields()
            elif platform == "wjx":
                fields = build_wjx_field_list(wjx_client.get_form_info())
            else:
                fields = tally_client.get_form_fields()

            field_ids = current_config.get(platform, {}).get("field_ids", {}) or {}
            suggested = suggest_field_mapping(fields)

            # 栏目字段的选项与「字母→栏目名」建议（栏目使用 ABCD 区分）；
            # 表单接口不提供选项时，回退为按已入库投稿的栏目值推断
            category_field = field_ids.get("category") or suggested.get("category")
            category_letters = build_category_letters(fields, category_field)
            if not category_letters and category_field:
                session_fb = get_session()
                cat_values = [
                    row[0] for row in session_fb.query(Post.category)
                    .filter(Post.category.isnot(None), Post.category != "")
                    .order_by(Post.submit_time.asc(), Post.id.asc())
                    .all()
                ]
                category_letters = build_category_letters_from_values(cat_values)

            return jsonify({
                "status": "success",
                "platform": platform,
                "fields": fields,
                "mapping": {
                    "class": field_ids.get("class") or None,
                    "name": field_ids.get("name") or None,
                    "content": field_ids.get("content") or None,
                    "category": field_ids.get("category") or None,
                    "attachment": field_ids.get("attachment") or None,
                },
                "suggested": suggested,
                "categories": {
                    "field": category_field,
                    "letters": category_letters
                    or (current_config.hyapress.get("categories", {}) or {}),
                },
            }), 200

        except Exception as e:
            logger.warning(f"获取 {platform} 字段失败: {e}")
            return jsonify({"status": "error", "message": str(e)}), 200

    @app.route("/api/config/fields/sync", methods=["POST"])
    def sync_fields_dynamic():
        """
        动态字段更新：拉取平台最新字段并自动更新字段映射

        表单平台增删/修改题目后，调用本接口即可让字段映射与最新表单保持一致，
        无需手动逐项修改。流程：
        1. 从当前启用平台（或请求指定的平台）拉取最新字段定义
        2. 按字段标题关键词重新生成角色映射建议（班级/姓名/内容/栏目/附件）
        3. 将建议写入 config.json 的 field_ids 并热更新，立即生效
           （某角色无建议时保留原值，避免误清空手动配置）

        使用方法：
        POST /api/config/fields/sync
        Body: {"platform": "tduck | wjx | tally"}（可选，缺省取当前启用平台）
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.config import config as current_config

        platform = (request.get_json(silent=True) or {}).get("platform") \
            or get_current_platform_name(current_config)

        try:
            if platform not in ("tduck", "wjx", "tally"):
                return jsonify({"error": "无效的平台，仅支持 tduck、wjx 或 tally"}), 400

            from src.services.field_sync import build_wjx_field_list, suggest_field_mapping

            # 1. 拉取平台最新字段定义（失败时返回 200 + error 状态，前端可提示原因）
            if platform == "tduck":
                fields = tduck_client.get_form_fields()
            elif platform == "wjx":
                fields = build_wjx_field_list(wjx_client.get_form_info())
            else:
                fields = tally_client.get_form_fields()

            # 2. 生成新的角色映射建议
            suggested = suggest_field_mapping(fields)
            field_ids = current_config.get(platform, {}).get("field_ids", {}) or {}
            before = {
                "class": field_ids.get("class") or None,
                "name": field_ids.get("name") or None,
                "content": field_ids.get("content") or None,
                "category": field_ids.get("category") or None,
                "attachment": field_ids.get("attachment") or None,
            }

            # 3. 栏目字段的 ABCD 对应：按栏目题选项顺序生成「字母→栏目名」映射，
            #    写入 hyapress.categories（导出与附件归档使用同一映射）。
            #    表单接口不提供选项时，回退为按已入库投稿的栏目值推断
            from src.services.field_sync import (
                build_category_letters,
                build_category_letters_from_values,
            )

            category_field = suggested.get("category") or before.get("category")
            new_letters = build_category_letters(fields, category_field)
            if not new_letters and category_field:
                session_fb = get_session()
                cat_values = [
                    row[0] for row in session_fb.query(Post.category)
                    .filter(Post.category.isnot(None), Post.category != "")
                    .order_by(Post.submit_time.asc(), Post.id.asc())
                    .all()
                ]
                new_letters = build_category_letters_from_values(cat_values)

            # 4. 写入 config.json（原子替换）：无建议的角色保留原值
            config_path = current_config.get_config_path()
            if not config_path:
                return jsonify({"error": "未找到配置文件路径"}), 500

            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)

            platform_cfg = raw.setdefault(platform, {})
            ids_node = platform_cfg.setdefault("field_ids", {})
            updated = []
            for role, value in suggested.items():
                if value and value != before.get(role):
                    ids_node[role] = value
                    updated.append(f"{platform}.field_ids.{role}")
                elif value and value == before.get(role):
                    ids_node[role] = value

            categories_node = {}
            if new_letters:
                hyapress_node = raw.setdefault("hyapress", {})
                categories_node = dict(hyapress_node.get("categories", {}) or {})
                categories_node.update(new_letters)
                hyapress_node["categories"] = categories_node
                updated.append("hyapress.categories")

            tmp_path = config_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=4)
            os.replace(tmp_path, config_path)

            if not current_config.reload():
                return jsonify({"error": "配置热更新失败"}), 500

            logger.info(f"动态字段更新完成: {platform}，字段 {len(fields)} 个，更新 {updated}")
            return jsonify({
                "status": "success",
                "platform": platform,
                "fields_count": len(fields),
                "mapping": {
                    "before": before,
                    "after": {
                        "class": suggested.get("class") or before.get("class"),
                        "name": suggested.get("name") or before.get("name"),
                        "content": suggested.get("content") or before.get("content"),
                        "category": suggested.get("category") or before.get("category"),
                        "attachment": suggested.get("attachment") or before.get("attachment"),
                    },
                },
                "categories": categories_node,
                "updated": updated,
                "message": f"已同步 {platform} 最新字段（{len(fields)} 个）并更新字段映射"
                + (
                    f"，栏目对应：{'，'.join(f'{k}={v}' for k, v in sorted(categories_node.items()))}"
                    if categories_node else ""
                ),
            }), 200

        except Exception as e:
            logger.warning(f"动态字段更新失败: {platform}: {e}")
            return jsonify({"status": "error", "message": str(e)}), 200

    @app.route("/api/hyapress/info", methods=["GET"])
    def get_hyapress_info():
        """
        获取 HyaPress 目录信息

        返回根目录路径、OutPut/Saved 目录与当前周文件夹，
        以及栏目字母映射（A/B/C/D）。
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.config import config as current_config
        from src.services import hyapress

        try:
            base_dir = hyapress.get_base_dir()
            week = hyapress.week_folder_name(datetime.now())
            output_dir = base_dir / "OutPut" / week
            saved_dir = base_dir / "Saved" / week

            return jsonify({
                "status": "success",
                "enabled": hyapress.is_enabled(),
                "base_dir": str(base_dir),
                "week_folder": week,
                "output_dir": str(output_dir),
                "saved_dir": str(saved_dir),
                "output_files": len(list(output_dir.glob("*.md"))) if output_dir.is_dir() else 0,
                "saved_files": len(list(saved_dir.iterdir())) if saved_dir.is_dir() else 0,
                "categories": dict(hyapress.DEFAULT_CATEGORY_LETTERS)
                | (current_config.hyapress.get("categories", {}) or {}),
            }), 200

        except Exception as e:
            logger.error(f"获取 HyaPress 信息失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/hyapress/export", methods=["POST"])
    def export_hyapress_posts():
        """
        导出投稿为 .md 到 HyaPress/OutPut/<周>/

        导出格式（每条投稿一个区块，区块之间以分隔符与换行区分）：
        ***班级*** *姓名* **栏目**
         正文
        ---
        栏目使用 A/B/C/D 区分；投稿按归属周分组，每周一个 .md 文件。

        Request Body (可选):
        {
            "post_ids": [1, 2, 3],   // 指定投稿 ID，不传则导出全部
            "status": "pending"      // 按状态筛选（pending/synced/rejected）
        }
        """
        # 函数内局部导入，避免模块级 config 绑定在测试替换时失效
        from src.config import config as current_config
        from src.services import hyapress

        try:
            if not hyapress.is_enabled():
                return jsonify({
                    "status": "skipped",
                    "message": "HyaPress 功能已禁用（config.json 中 hyapress.enabled = false）"
                }), 200

            body = request.get_json(silent=True) or {}
            post_ids = body.get("post_ids")
            status = body.get("status")

            session = get_session()
            query = session.query(Post)
            if post_ids:
                query = query.filter(Post.id.in_(post_ids))
            if status:
                query = query.filter(Post.status == status)

            posts = query.order_by(Post.created_at.asc()).all()
            if not posts:
                return jsonify({
                    "status": "success",
                    "message": "没有可导出的投稿",
                    "total": 0,
                    "files": []
                }), 200

            result = hyapress.export_posts(posts)

            logger.info(f"HyaPress 导出完成: {result['total']} 条投稿，{len(result['files'])} 个文件")
            return jsonify({
                "status": "success",
                "message": f"已导出 {result['total']} 条投稿到 HyaPress/OutPut",
                **result
            }), 200

        except Exception as e:
            logger.error(f"HyaPress 导出失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/api/posts/create", methods=["POST"])
    def create_post_manually():
        """
        手动创建投稿（用于测试）

        Request Body:
        {
            "title": "投稿标题",
            "content": "投稿内容",
            "class_name": "班级（可选）",
            "user_name": "姓名（可选）",
            "wx_nickname": "微信昵称（可选）"
        }
        """
        try:
            data = request.get_json()
            if not data:
                return jsonify({"error": "请求体为空"}), 400

            title = data.get("title")
            content = data.get("content")

            if not title or not content:
                return jsonify({"error": "标题和内容不能为空"}), 400

            from src.hooks.content_filter import filter_content

            post_data = {
                "title": title,
                "content": content,
                "class_name": data.get("class_name"),
                "user_name": data.get("user_name"),
                "wx_nickname": data.get("wx_nickname"),
                "wx_openid": data.get("wx_openid"),
                "tags": data.get("tags", []),
            }

            filtered_result = filter_content(post_data)
            if not filtered_result["passed"]:
                return jsonify({
                    "status": "filtered",
                    "reason": filtered_result["reason"]
                }), 200

            filtered_data = filtered_result["data"]

            session = get_session()
            post = Post(
                title=filtered_data["title"],
                content=filtered_data["content"],
                class_name=filtered_data.get("class_name"),
                user_name=filtered_data.get("user_name"),
                wx_nickname=filtered_data.get("wx_nickname"),
                wx_openid=filtered_data.get("wx_openid"),
                tags=filtered_data.get("tags", []),
                status="pending",
            )
            session.add(post)
            session.commit()

            logger.info(f"手动创建投稿成功，ID: {post.id}")
            return jsonify({
                "status": "success",
                "message": "投稿创建成功",
                "post": post.to_dict()
            }), 200

        except Exception as e:
            logger.error(f"创建投稿失败: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500

    @app.route("/webhook/questionnaire", methods=["POST"])
    def handle_questionnaire_webhook_legacy():
        """兼容旧版问卷星 Webhook 接口（已弃用）"""
        logger.warning("收到旧版问卷星 Webhook 请求，请迁移到 /webhook/wjx")
        return jsonify({
            "error": "已弃用",
            "message": "请使用新的 Webhook 端点: /webhook/wjx"
        }), 410

    @app.teardown_appcontext
    def shutdown_session(exception=None):
        """请求结束后自动关闭数据库会话"""
        from src.database import _session_factory
        if _session_factory is not None:
            _session_factory.remove()

    return app


def main():
    """主函数，启动 Flask 应用"""
    app = create_app()
    app_config = config.app

    host = app_config.get("host", "0.0.0.0")
    port = app_config.get("port", 5000)
    debug = app_config.get("debug", False)

    from src.scheduler import start_scheduler
    start_scheduler()

    from src import __version__
    print(f"[启动] 校园墙同步服务 v{__version__} 正在启动...")
    print(f"[启动] 监听地址: http://{host}:{port}")
    print(f"[启动] 管理后台: http://{host}:{port}/admin/")
    print(f"[启动] tduck Webhook: http://{host}:{port}/webhook/tduck")
    print(f"[启动] wjx Webhook: http://{host}:{port}/webhook/wjx")
    print(f"[启动] Tally Webhook: http://{host}:{port}/webhook/tally")
    print(f"[启动] 健康检查: http://{host}:{port}/health")
    print(f"[启动] 投稿列表: http://{host}:{port}/api/posts")

    try:
        app.run(host=host, port=port, debug=debug, use_reloader=False)
    finally:
        from src.scheduler import stop_scheduler
        stop_scheduler()


if __name__ == "__main__":
    main()
