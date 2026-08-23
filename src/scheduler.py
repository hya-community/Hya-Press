"""
定时同步模块

定期从表单平台 API（tduck / 问卷星 / Tally）获取数据并同步到数据库。
用于替代 Webhook 推送方式。

每个启用了定时同步的表单平台会注册一个独立任务：
- tduck: 读 config.tduck.sync
- 问卷星 (wjx): 读 config.wjx.sync
- Tally: 读 config.tally.sync
"""

import logging
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

scheduler = BackgroundScheduler()


def sync_tduck_data():
    """
    从 tduck API 同步数据到数据库

    这个函数会被定时调用，获取最新的表单数据并存入数据库。
    """
    from src.config import config
    from src.database import get_session
    from src.models import Post
    from src.services.tduck_client import TduckClient
    from src.hooks.questionnaire_parser import parse_questionnaire
    from src.hooks.content_filter import filter_content

    tduck_config = config.tduck
    if not tduck_config.get("enabled", True):
        logger.debug("tduck 同步已禁用，跳过")
        return

    logger.info("开始定时同步 tduck 数据...")

    try:
        tduck_client = TduckClient()
        records = tduck_client.get_all_form_data()

        if not records:
            logger.info("没有获取到新数据")
            return

        session = get_session()
        success_count = 0
        skip_count = 0
        error_count = 0

        for record in records:
            try:
                tduck_id = record.get("id")

                existing = session.query(Post).filter(Post.tduck_id == tduck_id).first()
                if existing:
                    skip_count += 1
                    continue

                parsed_data = parse_questionnaire(record)

                filtered_result = filter_content(parsed_data)
                if not filtered_result["passed"]:
                    logger.warning(f"记录 {tduck_id} 未通过敏感词过滤，跳过")
                    skip_count += 1
                    continue

                filtered_data = filtered_result["data"]

                from src.services.attachment_downloader import prepare_post
                post = prepare_post(filtered_data)
                session.add(post)
                session.commit()

                success_count += 1
                logger.debug(f"同步记录 {tduck_id}: {filtered_data['title']}")

            except ValueError as e:
                logger.warning(f"跳过无效记录 {record.get('id')}: {e}")
                skip_count += 1

            except Exception as e:
                logger.error(f"同步记录 {record.get('id')} 失败: {e}")
                error_count += 1

        logger.info(f"定时同步完成 - 成功: {success_count}, 跳过: {skip_count}, 失败: {error_count}")

    except Exception as e:
        logger.error(f"定时同步失败: {e}", exc_info=True)


def sync_wjx_data():
    """
    从问卷星开放平台 API 同步数据到数据库

    这个函数会被定时调用，获取最新的答卷数据并存入数据库。

    去重规则：按答卷编号（wjx_joinid）去重；
    答卷编号缺失时按（问卷ID + 提交时间 + 内容）组合去重。
    """
    from src.config import config
    from src.database import get_session
    from src.models import Post
    from src.services.wjx_client import WjxClient
    from src.hooks.wjx_parser import parse_wjx_push
    from src.hooks.content_filter import filter_content

    wjx_config = config.wjx
    if not wjx_config.get("enabled", False):
        logger.debug("问卷星同步已禁用，跳过")
        return

    logger.info("开始定时同步问卷星数据...")

    try:
        wjx_client = WjxClient()
        records = wjx_client.get_responses()

        if not records:
            logger.info("没有获取到新数据")
            return

        session = get_session()
        success_count = 0
        skip_count = 0
        error_count = 0

        for record in records:
            try:
                parsed_data = parse_wjx_push(record)
                joinid = parsed_data.get("wjx_joinid")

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
                    skip_count += 1
                    continue

                filtered_result = filter_content(parsed_data)
                if not filtered_result["passed"]:
                    logger.warning(f"答卷 {joinid or '（无编号）'} 未通过敏感词过滤，跳过")
                    skip_count += 1
                    continue

                filtered_data = filtered_result["data"]

                from src.services.attachment_downloader import prepare_post
                post = prepare_post(filtered_data)
                session.add(post)
                session.commit()

                success_count += 1
                logger.debug(f"同步答卷 {joinid or '（无编号）'}: {filtered_data['title']}")

            except ValueError as e:
                logger.warning(f"跳过无效答卷 {record.get('joinid')}: {e}")
                skip_count += 1

            except Exception as e:
                logger.error(f"同步答卷 {record.get('joinid')} 失败: {e}")
                error_count += 1

        logger.info(f"定时同步完成 - 成功: {success_count}, 跳过: {skip_count}, 失败: {error_count}")

    except Exception as e:
        logger.error(f"定时同步失败: {e}", exc_info=True)


def sync_tally_data():
    """
    从 Tally API 同步数据到数据库

    这个函数会被定时调用，获取最新的答卷数据并存入数据库。

    去重规则：按答卷编号（tally_response_id）去重。
    """
    from src.config import config
    from src.database import get_session
    from src.models import Post
    from src.services.tally_client import TallyClient
    from src.hooks.tally_parser import parse_tally_push
    from src.hooks.content_filter import filter_content

    tally_config = config.tally
    if not tally_config.get("enabled", False):
        logger.debug("Tally 同步已禁用，跳过")
        return

    logger.info("开始定时同步 Tally 数据...")

    try:
        tally_client = TallyClient()
        records = tally_client.get_responses()

        if not records:
            logger.info("没有获取到新数据")
            return

        session = get_session()
        success_count = 0
        skip_count = 0
        error_count = 0

        for record in records:
            try:
                parsed_data = parse_tally_push(record)
                response_id = parsed_data.get("tally_response_id")

                if response_id:
                    existing = session.query(Post).filter(
                        Post.tally_response_id == response_id
                    ).first()
                else:
                    # 答卷编号缺失时按（表单ID + 提交时间 + 内容）组合去重
                    existing = session.query(Post).filter(
                        Post.tally_form_id == parsed_data.get("tally_form_id"),
                        Post.submit_time == parsed_data.get("submit_time"),
                        Post.content == parsed_data.get("content"),
                    ).first()

                if existing:
                    skip_count += 1
                    continue

                filtered_result = filter_content(parsed_data)
                if not filtered_result["passed"]:
                    logger.warning(f"答卷 {response_id or '（无编号）'} 未通过敏感词过滤，跳过")
                    skip_count += 1
                    continue

                filtered_data = filtered_result["data"]

                from src.services.attachment_downloader import prepare_post
                post = prepare_post(filtered_data)
                session.add(post)
                session.commit()

                success_count += 1
                logger.debug(f"同步答卷 {response_id or '（无编号）'}: {filtered_data['title']}")

            except ValueError as e:
                logger.warning(f"跳过无效答卷 {record.get('responseId')}: {e}")
                skip_count += 1

            except Exception as e:
                logger.error(f"同步答卷 {record.get('responseId')} 失败: {e}")
                error_count += 1

        logger.info(f"定时同步完成 - 成功: {success_count}, 跳过: {skip_count}, 失败: {error_count}")

    except Exception as e:
        logger.error(f"定时同步失败: {e}", exc_info=True)


# 注意: tduck 默认启用（向后兼容），问卷星/Tally 默认禁用（需要显式开启 enabled）
SOURCES = [
    ("tduck", sync_tduck_data, True),
    ("wjx", sync_wjx_data, False),
    ("tally", sync_tally_data, False),
]


def _apply_job_config(source_name: str, job_func, default_enabled: bool) -> bool:
    """
    按当前配置注册/更新单个平台的定时任务

    任务已存在时按新间隔重排，配置禁用时移除任务。

    Args:
        source_name: 平台名（tduck/wjx），决定读取的配置段
        job_func: 同步函数
        default_enabled: 平台未配置 sync.enabled 时的默认值

    Returns:
        是否注册了任务
    """
    from src.config import config

    sync_config = config.get(source_name, {}).get("sync", {})
    job_id = f"sync_{source_name}_data"

    if not sync_config.get("enabled", default_enabled):
        existing = scheduler.get_job(job_id)
        if existing:
            scheduler.remove_job(job_id)
            logger.info(f"{source_name} 定时同步已禁用，移除任务")
        else:
            logger.debug(f"{source_name} 定时同步已禁用")
        return False

    interval = int(sync_config.get("interval_minutes", 5) or 5)
    trigger = IntervalTrigger(minutes=interval)

    if scheduler.get_job(job_id):
        scheduler.reschedule_job(job_id, trigger=trigger)
        logger.info(f"{source_name} 定时同步已更新，间隔: {interval} 分钟")
    else:
        scheduler.add_job(
            job_func,
            trigger=trigger,
            id=job_id,
            name=f"同步 {source_name} 数据",
            replace_existing=True,
            max_instances=1,
        )
        logger.info(f"{source_name} 定时同步已启动，间隔: {interval} 分钟")
    return True


def start_scheduler():
    """
    启动定时任务调度器

    为每个启用了定时同步的表单平台注册独立任务：
    - tduck: 读 config.tduck.sync（interval_minutes 为同步间隔）
    - 问卷星: 读 config.wjx.sync
    - Tally: 读 config.tally.sync
    """
    jobs_added = False

    for source_name, job_func, default_enabled in SOURCES:
        if _apply_job_config(source_name, job_func, default_enabled):
            jobs_added = True

    if not jobs_added:
        logger.info("没有启用的定时同步任务")
        return

    scheduler.start()


def reschedule_jobs():
    """
    按当前配置重排定时任务（配置热更新后调用）

    前端修改定时同步的 enabled / interval_minutes 并保存后，
    无需重启服务即可让新配置生效；调度器未运行时为 no-op
    （下次 start_scheduler() 自然读取最新配置）。
    """
    if not scheduler.running:
        logger.debug("调度器未运行，跳过任务重排")
        return

    for source_name, job_func, default_enabled in SOURCES:
        _apply_job_config(source_name, job_func, default_enabled)


def stop_scheduler():
    """停止定时任务调度器"""
    if scheduler.running:
        scheduler.shutdown()
        logger.info("定时同步已停止")


def get_scheduler_status() -> dict:
    """
    获取调度器状态

    Returns:
        调度器状态信息
    """
    jobs = scheduler.get_jobs()

    return {
        "running": scheduler.running,
        "jobs": [
            {
                "id": job.id,
                "name": job.name,
                "next_run": str(job.next_run_time) if job.next_run_time else None,
                "trigger": str(job.trigger)
            }
            for job in jobs
        ]
    }
