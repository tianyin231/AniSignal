"""AI 异步任务队列常量与去重入队原语（无队列实现依赖，避免 collect <-> queue 循环导入）。"""

from __future__ import annotations

FAST_QUEUE_NAME = "arq:queue"
AI_QUEUE_NAME = "arq:queue:ai"
AI_JOB_NAMES = frozenset({
    "summarize_event",
    "translate_content",
    "brief_content",
    "brief_pending_contents",
    "repair_ai_item",
    "review_contents",
    "review_pending_news",
    "news_editorial_sweep",
    "review_pending_fulfillment",
    "extract_entities_sweep",
    "product_monitor_sweep",
    "send_periodic_reports",
})


async def enqueue_brief_jobs(redis, content_ids: list[int]) -> int:
    """将待解读内容逐条投入慢 AI 队列，按内容 ID 去重。"""
    queued = 0
    for content_id in dict.fromkeys(int(cid) for cid in content_ids if cid):
        job = await redis.enqueue_job(
            "brief_content",
            content_id,
            _job_id=f"brief-content:{content_id}",
            _queue_name=AI_QUEUE_NAME,
        )
        if job is not None:
            queued += 1
    return queued


async def enqueue_review_jobs(redis, content_ids: list[int]) -> str | None:
    """同一内容排队/执行期间只保留一份审核，完成后允许新版本入队（入慢 AI 队列）。"""
    job_id, _ = await schedule_reviews(redis, content_ids)
    return job_id


async def schedule_reviews(redis, content_ids: list[int], *, force: bool = False) -> tuple[str | None, int]:
    """分别返回首个任务 ID 和实际新增数，已在执行的单条任务不重复计数。"""
    first_job_id = None
    queued = 0
    for content_id in dict.fromkeys(content_ids):
        job = await redis.enqueue_job(
            "review_contents",
            [content_id],
            _job_id=f"review-content:{content_id}",
            _queue_name=AI_QUEUE_NAME,
            **({"force": True} if force else {}),
        )
        if job is not None:
            queued += 1
            first_job_id = first_job_id or getattr(job, "job_id", None)
    return first_job_id, queued
