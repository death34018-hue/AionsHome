"""Source-backed recent-life updates; stable identity belongs in personas."""
import json
import time
from datetime import datetime

from user_profile_policy import active_entries, live_current_state


def profile_material(document, now=None):
    return [{'ref': f'P{n}', **{k: e.get(k) for k in (
        'subcategory', 'topic', 'content', 'next_step', 'kind', 'status',
        'available_at', 'due_at', 'expires_at')},
        'last_confirmed': datetime.fromtimestamp(e['source_ts']).astimezone().isoformat(timespec='minutes')
                          if e.get('source_ts') else None}
        for n, e in enumerate(active_entries(document, now), 1)]


def maintenance_rules(user_name, actor_name=''):
    return (
        f'你负责维护{user_name}近期正在专注/跟进、近几天值得持续参与和自然关心的内容，方便未召回记忆时接续关心。'
        f'本人姓名为“{user_name}”。用简短事实表达，不写客服建议或人物分析。条数随内容走，允许为空，硬上限10条。\n'
        '核心判断：当前本人说的内容，在接下来几天里是否还有后续进展、待观察/待确认结果，或值得顺手参与关心——有就收录，没有就跳过。\n'
        'category固定为recent，按三类收录：\n'
        '- 正在推进或持续观察的事（subcategory=projects, kind=project）：进行中的折腾与项目、多日疗程或隔天服药周期、刚买待收货/待开用/实测中的物件、宠物持续闭关或恢复观察；\n'
        '- 本人定下的近期安排或调整（subcategory=plans, kind=task）：约好的出门/体检/重要日子、明确决定开始执行的作息或生活习惯调整；\n'
        '- 近几天持续中的状态（subcategory=state, kind=context, sustained=true；写state必须带sustained=true）：身体不适/恢复中、情绪或节奏变化、连日忙碌等。\n'
        '以下内容跳过，不进清单：\n'
        '- 单次健康流水账（单次体重/步数/心率/某晚睡眠时长/例假记录，健康数据已有）；但改善睡眠的新举措、服药周期可记；\n'
        '- 单顿饮食与日常买菜零食（某顿吃什么/菜单/封窗打卡，小厨房和聊天已有）；\n'
        '- 每日例行打卡、随口一提未敲定的念头、已完成且无后续的事、长期固定人设背景。\n'
        'AI提议或本人随口附和不算确定安排；做项目时聊到吃喝不追加进项目。\n'
        '自动清理周期：短期状态5天未重提清理（可填更短duration_days/expires_at）；无截止日项目14天未提清理；有截止/期限的到期宽限3天后清理。\n'
        '一旦本人提到某事项已完成、取消、放弃或明显翻篇，立刻对原ref输出status="done"/"cancelled"或op="remove"立即清理。接近10条上限时优先清理或合并旧项。\n'
        '一件事一条：topic用稳定短主题，content只写当前进展，next_step只写本人明确确认的下一步（无则留空）。\n'
        '优先用ref=P标签更新原条；拿药已完成且本人确认了服药安排时，同条改为疗程（continues=true）；无法依据原文编造剂量或下一步。\n'
        '合并用merge_from:[P标签]。新增条目必须写reason说明近几天仍值得跟进的价值。只依据本人消息，AI台词只帮理解指代，引用的文档或故事不算本人生活。\n'
        '已知时间按消息日期换算；sources只列直接支持本次变动的本人消息；无新事实不刷新时间；不能凭本批没提到就删未完待办。无变化返回空数组。\n'
        f'当前时间：{datetime.fromtimestamp(time.time()).astimezone().isoformat(timespec="minutes")}。\n'
    )


def sentinel_prompt(document, messages, sources, current_id, user_name, *, now=None):
    return maintenance_rules(user_name) + (
        '本次只处理当前触发的这一条本人消息明确带来的变化，最多10项。旧上下文用于理解指代，不重复提取旧事实。'
        'sources引用U标签，每项updates和state必须包含当前触发消息的U标签。'
        'state（此刻活动）与清单严格分工：当天一两小时内的短行动（如出门买菜、洗漱、洗澡、遛狗、吃饭、准备睡觉）只放state，绝不进清单；'
        '结束、买完或回来时立刻输出phase="finished"清空state。'
        'state格式：{"text":"准备出门买菜","phase":"planned","ttl_minutes":45,"sources":["U1"]}（phase=planned/ongoing/finished/unknown，ttl_minutes一般15到90，睡眠最多600；无变化时state=null）。'
        '只返回JSON：{"updates":['
        '{"ref":"P1","category":"recent","subcategory":"projects","topic":"本次就医","kind":"project",'
        '"content":"药已拿到，开始已确认的疗程。","reason":"疗程仍有后续","next_step":"按本人确认的时间服用。","continues":true,"sources":["U1"]},'
        '{"category":"recent","subcategory":"state","topic":"睡眠恢复","kind":"context","sustained":true,"duration_days":4,'
        '"content":"换了新枕头开始实测，留意这几天睡得怎么样。","reason":"近几天需持续观察体验","sources":["U1"]}'
        '],"state":null}。'
        '无变化返回{"updates":[],"state":null}。\n'
        f'本次触发：{next((r for r,s in sources.items() if s == current_id), "")}\n'
        f'现有清单：{json.dumps(profile_material(document, now), ensure_ascii=False)}\n'
        f'此刻活动：{json.dumps(live_current_state(document, now), ensure_ascii=False)}\n'
        f'近期对话：{json.dumps(messages, ensure_ascii=False)}'
    )


def joint_sentinel_prompt(life, kitchen):
    return (
        '同时分析同一条本人消息的近期生活变化和厨房库存变化。下面两个模块的规则分别适用于各自结果，'
        '模块内的输出格式只约束该模块。普通吃喝的活动放life.state，具体食材变化放kitchen.changes。'
        '最终只返回一个JSON，顶层固定为life和kitchen，两个字段都必须提供。'
        '无变化时返回{"life":{"updates":[],"state":null},"kitchen":{"changes":[]}}。\n'
        '<life模块>\n' + life + '\n</life模块>\n'
        '<kitchen模块>\n' + kitchen + '\n</kitchen模块>'
    )


def digest_prompt(document, actor_name, user_name):
    return '\n【同时校对近期生活清单】\n' + maintenance_rules(user_name, actor_name) + (
        '用本组新增完整聊天校对当前清单：补漏、纠错、合并同一事项，结束已确认完成的步骤。'
        '原记忆总结正常输出，另在同一JSON顶层加入profile_updates数组，最多24项。'
        'sources使用本组本人消息完整id，如private:...或chatroom:...；仅整理既有内容可省略sources。'
        '即使本组聊天年代久远，也不新建当时已经过时的近况；确有未完后续且仍有效才保留。'
        '不要用历史消息更新此刻活动。无变化也返回profile_updates:[]。\n'
        f'当前清单：{json.dumps(profile_material(document), ensure_ascii=False)}'
    )
