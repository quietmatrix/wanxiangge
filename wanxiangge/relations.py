# -*- coding: utf-8 -*-
"""从本地聊天上下文里整理一张关系网（不联网）。

数据来源
--------
`实例/<号>/data/上下文/ctx_<bot>_<群号>_original.json`

每条形如：
    {"t": 1795008244, "mid": "...", "uid": "<QQ号>",
     "name": "入镜", "text": "/rule"}

结构
----
中心人物 = 配置里第一个 owner_qq（没填就取发言最多的真人）。
其他人 = 消息数最多的前 N 个真人。
连线：
  - 中心到每个人：同群互动次数
  - 人与人：120 秒内先后发言的“接话”次数（取前几条）

标签默认是本地统计出的短句；调用 `describe_edges()` 可以让模型改写成
更具体的一句话（控制台的“生成关系描述”按钮）。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

MAX_NODES = 10
MAX_PEER_EDGES = 6
REPLY_WINDOW = 120          # 秒：两条消息间隔小于这个值算“接话”
MAX_CACHE_AGE = 7 * 86400   # 缓存超过 7 天提示重新生成


def _context_dir(base_dir: Path) -> Path:
    return Path(base_dir) / 'data' / '上下文'


def _group_of(path: Path) -> str:
    """ctx_<账号>_<群号>_original.json → <群号>"""
    parts = path.stem.split('_')
    return parts[2] if len(parts) >= 3 else ''


def load_messages(base_dir: Path, group: str = '') -> list[dict]:
    """读本地原始上下文，按时间排序；去重、跳过没有 uid/name 的系统行。

    group 非空时只读这个群的文件。
    """
    root = _context_dir(base_dir)
    rows: list[dict] = []
    seen: set[tuple] = set()
    try:
        files = sorted(root.glob('ctx_*_original.json'))
    except OSError:
        return rows
    for path in files:
        gid = _group_of(path)
        if group and gid != group:
            continue
        try:
            data = json.loads(path.read_text('utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(data, list):
            continue
        for m in data:
            if not isinstance(m, dict):
                continue
            uid = str(m.get('uid') or '').strip()
            name = str(m.get('name') or '').strip()
            if not uid.isdigit() or not name:
                continue
            text = str(m.get('text') or '').strip()
            if not text:
                continue
            key = (uid, m.get('mid'), m.get('t'))
            if key in seen:
                continue
            seen.add(key)
            rows.append({'uid': uid, 'name': name, 'text': text,
                         't': int(m.get('t') or 0), 'group': gid,
                         'self': bool(m.get('self'))})
    rows.sort(key=lambda r: r['t'])
    return rows


def _short(text: str, limit: int = 80) -> str:
    text = re.sub(r'\s+', ' ', text or '').strip()
    return text[:limit] + ('…' if len(text) > limit else '')


def detail_text(weight: int, count: int, shared: int,
                samples: list[str] | None = None) -> str:
    parts = [f'互动 {max(weight, 0)} 次', f'同群 {count} 条']
    if shared:
        parts.append(f'共同群 {shared} 个')
    text = ' · '.join(parts)
    if samples:
        text += f" · 最近：{samples[0]}"
    return text


def build_graph(base_dir: Path | str, owner_qq: str = '',
                center_account: str = '', center_name: str = '',
                group: str = '', admins: list[str] | None = None,
                max_nodes: int = MAX_NODES) -> dict:
    """只靠本地上下文画关系图；不调用模型。

    group 非空时只统计这个群；为空时是跨群汇总图。
    admins 里的 QQ 会标成 admin=True，前端放大图标。
    """
    base = Path(base_dir)
    rows = load_messages(base, group=group)
    admin_set = {str(x).strip() for x in (admins or []) if str(x).strip()}
    account = (center_account or '').strip()
    cname = (center_name or account or '账号').strip()

    if not rows and not account:
        return {'center': None, 'nodes': [], 'edges': [],
                'source': 'local', 'message_count': 0}

    people: dict[str, dict] = {}
    center_stats = {'id': account, 'name': cname, 'count': 0,
                    'last': 0, 'groups': set(), 'samples': []}
    for r in rows:
        if r.get('self'):
            # 账号自己的消息只给中心计数，不当成别人
            if account and r['uid'] == account:
                center_stats['count'] += 1
                center_stats['last'] = max(center_stats['last'], r['t'])
                if r['group']:
                    center_stats['groups'].add(r['group'])
            continue
        if account and r['uid'] == account:
            center_stats['count'] += 1
            center_stats['last'] = max(center_stats['last'], r['t'])
            if r['group']:
                center_stats['groups'].add(r['group'])
            continue
        p = people.setdefault(r['uid'], {
            'id': r['uid'], 'name': r['name'], 'count': 0,
            'last': 0, 'groups': set(), 'samples': []})
        p['count'] += 1
        p['last'] = max(p['last'], r['t'])
        if r['group']:
            p['groups'].add(r['group'])
        if len(p['samples']) < 6 and len(r['text']) >= 2:
            p['samples'].append(_short(r['text']))

    if account:
        center = center_stats
    else:
        owner = (owner_qq or '').strip()
        if owner in people:
            center = people[owner]
        elif people:
            center = max(people.values(), key=lambda x: x['count'])
        else:
            return {'center': None, 'nodes': [], 'edges': [],
                    'source': 'local', 'message_count': len(rows)}

    others = sorted((x for x in people.values() if x['id'] != center['id']),
                    key=lambda x: x['count'], reverse=True)[:max_nodes]

    nodes = [{'id': center['id'], 'name': center['name'],
              'count': center['count'], 'groups': sorted(center['groups']),
              'last': center['last'], 'center': True,
              'admin': center['id'] in admin_set,
              'account': account or center['id']}]
    for x in others:
        nodes.append({'id': x['id'], 'name': x['name'], 'count': x['count'],
                      'groups': sorted(x['groups']), 'last': x['last'],
                      'center': False, 'admin': x['id'] in admin_set})

    # 账号与每个人的“一来一回”次数：同群里 120 秒内接话
    interaction: dict[str, int] = {}
    last_speaker: dict[str, dict] = {}
    for r in rows:
        gid = r['group']
        prev = last_speaker.get(gid)
        if prev and r['t'] - prev['t'] <= REPLY_WINDOW:
            a, b = r['uid'], prev['uid']
            if a == center['id'] and b in people:
                interaction[b] = interaction.get(b, 0) + 1
            elif b == center['id'] and a in people:
                interaction[a] = interaction.get(a, 0) + 1
        last_speaker[gid] = r

    edges = []
    for x in others:
        shared = len(center['groups'] & x['groups'])
        weight = interaction.get(x['id'], 0)
        if weight:
            label = f"和{cname}互动 {weight} 次"
        else:
            label = f"同群 {x['count']} 条发言"
        if shared > 1:
            label += f" · {shared} 个共同群"
        edges.append({'a': center['id'], 'b': x['id'], 'label': label,
                      'detail': detail_text(weight, x['count'], shared,
                                            x['samples']),
                      'kind': 'center', 'weight': weight or x['count']})

    # 人与人：120 秒内先后发言，算一次接话
    pair_counts: dict[tuple[str, str], int] = {}
    last_by_group: dict[str, list[dict]] = {}
    for r in rows:
        if r.get('self') or r['uid'] == center['id']:
            continue
        gid = r['group']
        recent = [x for x in last_by_group.get(gid, [])
                  if r['t'] - x['t'] <= REPLY_WINDOW]
        for prev in recent:
            if prev['uid'] == r['uid'] or r['uid'] not in people:
                continue
            if prev['uid'] not in people:
                continue
            a, b = sorted((prev['uid'], r['uid']))
            if center['id'] in (a, b):
                continue
            pair_counts[(a, b)] = pair_counts.get((a, b), 0) + 1
        last_by_group.setdefault(gid, []).append(r)
        last_by_group[gid] = [x for x in last_by_group[gid]
                              if r['t'] - x['t'] <= REPLY_WINDOW][-6:]

    for (a, b), n in sorted(pair_counts.items(), key=lambda kv: kv[1],
                            reverse=True)[:MAX_PEER_EDGES]:
        if n < 3:
            continue
        samples = ((people.get(a) or {}).get('samples') or [])[:2]
        edges.append({'a': a, 'b': b, 'label': f'常一起接话（{n} 次）',
                      'detail': f'一起接话 {n} 次 · 同群互动的两个人'
                                + (f" · 最近：{samples[0]}" if samples else ''),
                      'kind': 'peer', 'weight': n})

    # 跨群汇总图：把“同在多个群”的人连起来
    if not group:
        by_groups = {n['id']: set(n.get('groups') or []) for n in nodes}
        have = {edge_key(e['a'], e['b']) for e in edges}
        extra = []
        for i, a in enumerate(nodes):
            if a.get('center'):
                continue
            for b in nodes[i + 1:]:
                if b.get('center'):
                    continue
                shared = by_groups.get(a['id'], set()) & by_groups.get(b['id'], set())
                key = edge_key(a['id'], b['id'])
                if len(shared) >= 2 and key not in have:
                    extra.append({
                        'a': a['id'], 'b': b['id'],
                        'label': f'同在 {len(shared)} 个群',
                        'detail': f'跨群关系：共同出现在 {len(shared)} 个群',
                        'kind': 'cross', 'weight': len(shared),
                    })
        edges.extend(extra[:MAX_PEER_EDGES])

    return {
        'center': {'id': center['id'], 'name': center['name'],
                   'count': center['count'], 'account': account or center['id']},
        'nodes': nodes,
        'edges': edges,
        'source': 'local',
        'message_count': len(rows),
        'groups': len({r['group'] for r in rows if r['group']}),
        'group_members': sorted({g for x in nodes for g in (x.get('groups') or [])}),
        'scope_group': group,
        'generated_at': 0,
    }


def edge_key(a: str, b: str) -> str:
    x, y = sorted((str(a), str(b)))
    return f'{x}|{y}'


def prompt_payload(graph: dict, messages: list[dict], samples: int = 4) -> str:
    """给模型的材料：每人最近几句，不塞全量上下文。"""
    by_uid: dict[str, list[str]] = {}
    for m in messages:
        if m.get('self'):
            continue
        bag = by_uid.setdefault(m['uid'], [])
        if len(bag) < samples and len(m['text']) >= 2:
            bag.append(_short(m['text'], 60))
    lines = []
    for node in graph.get('nodes', [])[:8]:
        if node.get('center'):
            continue
        bag = by_uid.get(node['id'], [])
        lines.append(f"- {node['id']}（{node['name']}，{node['count']} 条，"
                     f"群 {','.join(node.get('groups') or []) or '-'}）："
                     + ' / '.join(bag))
    center = (graph.get('center') or {})
    return (f"中心人物：{center.get('name')}（{center.get('id')}）\n"
            "联系人和最近发言：\n" + '\n'.join(lines))


def describe_prompt(payload: str) -> str:
    return (
        '你在整理 QQ 群的人物关系图。根据下面的聊天样本，给中心人物与每个联系人'
        '写一句具体、不超过 20 个字的中文关系描述；不要空泛，尽量体现他们在群里'
        '的角色/互动方式（例如“群主，常安排打城”“爱接梗的活跃群友”）。'
        '可以额外给出少量联系人之间的关系（最多 4 条）。\n\n'
        '只输出 JSON，不要解释，格式：\n'
        '{"edges":[{"a":"uid1","b":"uid2","label":"一句话"}]}\n'
        '其中 a/b 用下面给出的 uid；中心人物与联系人的关系必须每个联系人一条。\n\n'
        + payload
    )


def apply_labels(graph: dict, parsed) -> dict:
    """把模型返回的 edges 标签合进图里；对不上的人忽略。"""
    if not isinstance(parsed, dict):
        return graph
    items = parsed.get('edges') or parsed.get('relations') or []
    if not isinstance(items, list):
        return graph
    by_pair = {edge_key(e['a'], e['b']): e for e in graph.get('edges', [])}
    for item in items:
        if not isinstance(item, dict):
            continue
        a = str(item.get('a') or '').strip()
        b = str(item.get('b') or '').strip()
        label = str(item.get('label') or item.get('relation') or '').strip()
        if not (a and b and label):
            continue
        key = edge_key(a, b)
        if key in by_pair:
            by_pair[key]['label'] = label[:40]
            detail = str(item.get('detail') or '').strip()
            if detail:
                by_pair[key]['detail'] = detail[:200]
        elif any(n['id'] in (a, b) for n in graph.get('nodes', [])):
            graph.setdefault('edges', []).append({
                'a': a, 'b': b, 'label': label[:40],
                'kind': 'peer', 'weight': 0})
    return graph


def load_cache(base_dir: Path | str) -> dict | None:
    path = Path(base_dir) / 'data' / '关系网.json'
    try:
        data = json.loads(path.read_text('utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get('nodes') else None


def save_cache(base_dir: Path | str, graph: dict) -> Path:
    path = Path(base_dir) / 'data' / '关系网.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    graph = dict(graph)
    graph['generated_at'] = int(time.time())
    tmp = path.with_name('关系网.json.tmp')
    tmp.write_text(json.dumps(graph, ensure_ascii=False, indent=2), 'utf-8')
    tmp.replace(path)
    return path
