"""来源时间晚于首次抓取时，按首次可见时间排序，原始发布时间仍留在内容记录中。"""

from sqlalchemy import case, func

from app.models.content import RawContent


def publication_column(*, fallback=False):
    published = RawContent.published_at
    collected = RawContent.collected_at
    return case((published > collected, collected),
                else_=func.coalesce(published, collected) if fallback else published)


def publication_at(raw: RawContent):
    if raw.published_at and raw.collected_at and raw.published_at > raw.collected_at:
        return raw.collected_at
    return raw.published_at
