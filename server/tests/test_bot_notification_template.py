"""通知模板保留来源事实，图片是受数量限制的消息组件。"""

import copy
import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture
def template_module(monkeypatch):
    path = Path(__file__).parents[2] / 'integrations/astrbot_plugin_anisignal/notification_template.py'
    spec = importlib.util.spec_from_file_location('notification_template_test', path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def notice():
    return {'umo':'qq:GroupMessage:g','body':'旧版完整正文','kind':'daily','max_images':2,
            'images':['https://example.test/1.jpg','https://example.test/2.jpg'],
            'brief':{'mode':'daily','items':[
                {'title':'第一条标题','summary':'编辑摘要','image':'https://example.test/1.jpg',
                 'sources':[{'text':'真实原文 {images}','source':'官方甲','url':'https://example.test/a',
                             'published_at':'2026-10-25T04:30:00Z','image':'https://example.test/1.jpg'}]},
                {'title':'第二条标题','summary':'第二条摘要','image':'https://example.test/2.jpg',
                 'sources':[{'text':'第二条原文','source':'官方乙','url':'https://example.test/b',
                             'published_at':'2026-10-24T23:00:00','image':'https://example.test/2.jpg'}]},
            ]}}


def test_fields_use_original_snapshot_and_beijing_publication_time(template_module):
    row=notice();row['brief']['items']=row['brief']['items'][:1]
    before=copy.deepcopy(row)
    result=template_module.render_notification(row,{'notification_template':'{title}\n{content}\n{summary}\n{time}\n{source}\n{url}'})
    assert result.text=='第一条标题\n真实原文 {images}\n编辑摘要\n2026-10-25 12:30\n官方甲\nhttps://example.test/a'
    assert all(isinstance(part,str) for part in result.parts)
    assert '旧版完整正文' not in result.text and row==before


def test_items_keep_each_sources_text_time_and_image_together(template_module):
    result=template_module.render_notification(notice(),{'notification_template':'{intro}\n{items}',
        'notification_item_template':'{index}. {title}\n{original}\n{time}\n{source}\n{url}\n{images}'},'引导语')
    assert result.customized
    assert [(type(p).__name__,p.url) for p in result.parts if not isinstance(p,str)]==[
        ('NotificationImage','https://example.test/1.jpg'),('NotificationImage','https://example.test/2.jpg')]
    first,second=[p for p in result.parts if isinstance(p,str)]
    assert '1. 第一条标题' in first and '2026-10-25 12:30' in first and '官方甲' in first
    assert '2. 第二条标题' in second and '2026-10-25 07:00' in second and '官方乙' in second
    assert '旧版完整正文' not in result.text


def test_repeated_image_placeholders_share_one_budget(template_module):
    row=notice();row['max_images']=1
    result=template_module.render_notification(row,{'notification_template':'{images}\n{items}\n{images}'})
    assert [p.url for p in result.parts if not isinstance(p,str)]==['https://example.test/1.jpg']


def test_missing_publication_and_original_are_not_replaced_with_summary(template_module):
    row=notice();row['brief']['items']=[{'title':'标题','summary':'只有摘要','sources':[{'text':''}]}]
    result=template_module.render_notification(row,{'notification_template':'标题：{title}\n原文：{content}\n时间：{time}'})
    assert result.text=='标题：标题\n原文：\n时间：'
    assert '只有摘要' not in result.text


def test_image_links_do_not_implicitly_attach_images(template_module):
    result=template_module.render_notification(notice(),{'notification_template':'{image_urls}'})
    assert result.text=='https://example.test/1.jpg\nhttps://example.test/2.jpg'
    assert all(isinstance(p,str) for p in result.parts)


def test_legacy_template_keeps_body_and_does_not_consume_original_braces(template_module):
    row=notice();row['body']='原文中的 {intro} 和 {images} 都是文字'
    result=template_module.render_notification(row,{},'引导语 {body}')
    assert not result.customized and result.text=='引导语 {body}\n\n'+row['body']
    result = template_module.render_notification(row,{'notification_template':'{intro}'},'引导语')
    assert result.customized and result.text=='引导语'


def test_calendar_schedule_separates_deadlines_from_source_publication(template_module):
    row={'body':'短日程摘要','kind':'calendar','brief':{'mode':'calendar','items':[
        {'title':'活动提醒','calendar_entries':[
            {'title':'天工寻物','kind':'activity','stage_at':'2026-10-25T19:59:00','url':'https://example.test/activity'},
            {'title':'更新维护','kind':'maintenance','stage_at':'2026-10-26T02:00:00Z','url':'https://example.test/maintenance'},
        ]}]}}
    result=template_module.render_notification(row,{'notification_template':'{intro}\n{schedule}\n发布时间：{time}'},'提醒你一下。')
    assert '天工寻物\n截止：2026-10-26 03:59\nhttps://example.test/activity' in result.text
    assert '更新维护\n维护开始：2026-10-26 10:00' in result.text
    assert result.text.endswith('发布时间：') and '/展开' not in result.text


def test_expansion_hint_is_opt_in_and_complete_calendar_does_not_get_one(template_module):
    row=notice()
    options={'notification_format':'text'}
    assert '/展开' not in template_module.render_notification(row,options).text
    options['show_details_hint']=True
    assert '/展开 2' in template_module.render_notification(row,options).text
    row['brief']['mode']='calendar'
    row['brief']['truncated']=False
    assert '/展开' not in template_module.render_notification(row,options).text
    row['brief']['truncated']=True
    options['notification_template']='{body}\n{details_hint}'
    assert template_module.render_notification(row,options).text.count('/展开')==1


def test_image_only_template_without_images_still_has_a_fallback(template_module):
    row={'umo':'qq:GroupMessage:g','body':'定时提醒正文','images':[]}
    result=template_module.render_notification(row,{'notification_template':'{images}'})
    assert result.text=='定时提醒正文'
    result=template_module.render_notification(row,{'notification_template':'{content}'})
    assert result.text=='定时提醒正文'


def test_calendar_items_template_without_schedule_falls_back_to_full_calendar_body(template_module):
    body = '接下来 24 小时，有 2 项活动或卡池截止：\n· 碧蓝航线 今天 23:59 截止：满赠活动\n· 鸣潮 明天 03:59 截止：呜呜企划'
    row = {
        'kind': 'calendar',
        'body': body,
        'images': [],
        'brief': {
            'mode': 'calendar',
            'title': '日程提醒',
            'items': [{
                'title': '日程提醒',
                'summary': '2 项活动或卡池截止',
                'calendar_entries': [
                    {'title': '满赠活动', 'kind': 'activity', 'stage_at': '2026-12-16T15:59:00', 'url': 'https://example.test/1'},
                ],
                'sources': [
                    {'title': '满赠活动', 'kind': 'activity', 'stage_at': '2026-12-16T15:59:00', 'url': 'https://example.test/1'},
                ],
            }],
        },
    }
    # 未包含 {schedule} 的 {items} 模板应回退输出完整日程正文，不再发送空壳和空白时间/来源行。
    result = template_module.render_notification(
        row,
        {
            'notification_template': '{intro}\n\n{items}',
            'notification_item_template': '{index}. {title}\n{summary}\n发布时间：{time}\n来源：{source}\n{images}',
        },
        '顺手看眼到期项。',
    )
    assert result.text == '顺手看眼到期项。\n\n' + body
    assert '发布时间：' not in result.text and '来源：' not in result.text

    # 显式写了 {schedule} 的每条模板保持原有展开行为。
    with_schedule = template_module.render_notification(
        row,
        {
            'notification_template': '{intro}\n\n{items}',
            'notification_item_template': '{title}\n{schedule}',
        },
        '提醒。',
    )
    assert '满赠活动\n截止：2026-12-16 23:59' in with_schedule.text


def test_items_template_without_images_does_not_emit_triple_newlines(template_module):
    row = notice()
    row['images'] = []
    result = template_module.render_notification(
        row,
        {
            'notification_template': '{intro}\n\n{items}',
            'notification_item_template': '{index}. {title}\n{summary}\n来源：{source}\n{images}',
        },
        '开场。',
    )
    assert '\n\n\n' not in result.text
    assert '来源：官方甲\n\n2. 第二条标题' in result.text


def test_is_card_brief_covers_daily_and_multi_item_compact_ai_news(template_module):
    assert template_module.is_card_brief({'mode': 'daily', 'items': [{'title': '早报'}]}) is True
    compact_two = {
        'mode': 'updates',
        'compact_news': True,
        'items': [
            {'title': '新闻1', 'news': {'kind': 'report'}},
            {'title': '新闻2', 'news': {'kind': 'rumor'}},
        ],
    }
    assert template_module.is_card_brief(compact_two) is True
    assert template_module.is_card_brief({**compact_two, 'items': compact_two['items'][:1]}) is False
    assert template_module.is_card_brief({'mode': 'updates', 'items': [{'title': '游戏动态'}]}) is False


def test_strip_links_handles_revisions_bare_domains_and_preserves_non_links(template_module):
    raw = (
        '【官方公告修订】崩坏星穹铁道 · B站动态\n'
        '新：3.8版本周边专题页：https://b23.tv/ZWBQeTo\n'
        '旧：3.8版本周边预告 [查看详情](https://anisignal.xyz/contents/58743)\n'
        '另见 b23.tv/AbCd123 与 www.mihoyo.com/news 和 78ai.me\n'
        '保留版本 v4.0 / 1.19.0、文件 settings.json / plugin.py 与邮箱 ops@example.com\n'
        '查看完整对比：https://anisignal.xyz/contents/58743#revisions\n'
        '原文链接：\n'
        'https://t.bilibili.com/123456'
    )
    cleaned = template_module.strip_links(raw)
    assert 'http' not in cleaned
    assert 'b23.tv' not in cleaned
    assert 'anisignal.xyz' not in cleaned
    assert 'mihoyo.com' not in cleaned
    assert '78ai.me' not in cleaned
    assert '查看完整对比' not in cleaned
    assert '原文链接' not in cleaned
    assert '新：3.8版本周边专题页' in cleaned
    assert '旧：3.8版本周边预告 查看详情' in cleaned
    assert 'v4.0 / 1.19.0' in cleaned
    assert 'settings.json / plugin.py' in cleaned
    assert 'ops@example.com' in cleaned


def test_render_notification_no_links_mode_strips_all_text_urls_and_keeps_image_parts(template_module):
    revision_row = {
        'umo': 'qq:GroupMessage:g',
        'kind': 'revisions',
        'body': (
            '【官方公告修订】星穹铁道\n'
            '新：周边专题页：https://b23.tv/ZWBQeTo\n'
            '查看完整对比：https://anisignal.xyz/contents/58743#revisions'
        ),
        'images': ['https://example.test/rev.jpg'],
        'max_images': 1,
        'brief': {
            'mode': 'revisions',
            'items': [{
                'title': '3.8版本周边专题 https://b23.tv/title',
                'summary': '摘要见 https://example.test/sum',
                'image': 'https://example.test/rev.jpg',
                'sources': [{
                    'text': '正文附链接 https://example.test/full',
                    'source': 'B站官号',
                    'url': 'https://t.bilibili.com/999',
                    'published_at': '2026-12-21T04:00:00Z',
                    'image': 'https://example.test/rev.jpg',
                }],
            }],
        },
    }
    default_msg = template_module.render_notification(revision_row, {'link_mode': 'default'})
    assert 'https://anisignal.xyz/contents/58743#revisions' in default_msg.text
    assert 'https://b23.tv/ZWBQeTo' in default_msg.text

    no_links_default_tpl = template_module.render_notification(
        revision_row,
        {'link_mode': 'no_links'},
        intro='抓到一处暗改，详见 https://b23.tv/intro',
    )
    assert 'http' not in no_links_default_tpl.text
    assert 'b23.tv' not in no_links_default_tpl.text
    assert 'anisignal.xyz' not in no_links_default_tpl.text
    assert '抓到一处暗改' in no_links_default_tpl.text
    assert '新：周边专题页' in no_links_default_tpl.text

    custom_msg = template_module.render_notification(
        revision_row,
        {
            'link_mode': 'no_links',
            'notification_template': '{intro}\n\n{items}\n{image_urls}',
            'notification_item_template': '{index}. {title}\n{summary}\n{content}\n原文链接：{url}\n{images}',
        },
        intro='开场',
    )
    assert custom_msg.customized is True
    assert [p.url for p in custom_msg.parts if not isinstance(p, str)] == ['https://example.test/rev.jpg']
    assert 'http' not in custom_msg.text
    assert 'b23.tv' not in custom_msg.text
    assert 'example.test' not in custom_msg.text
    assert '[图片]' in custom_msg.text

    sanitized = template_module.sanitize_data_links(revision_row['brief'])
    dumped = str(sanitized)
    assert 'http' not in dumped and 'b23.tv' not in dumped and 'example.test' not in dumped
