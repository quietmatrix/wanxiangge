# -*- coding: utf-8 -*-
"""群管理工具实现：从 runner 迁出的业务逻辑。"""


class AdminService:
    def __init__(self, runner):
        self.runner = runner

    def console_tool(self, name: str, args: dict) -> str:
        try:
            if name == 'write_group_requirement':
                group = str(args.get('group') or '').strip()
                text = str(args.get('text') or '').strip()
                if not group or not text:
                    return 'group 和 text 都不能为空'
                groups, all_groups = self.runner._find_groups(group)
                if not groups:
                    return f'没找到群「{group}」'
                if len(groups) > 1:
                    return '群名有歧义：' + '、'.join(
                        f"{g.get('group_name')}（{g.get('group_id')}）"
                        for g in groups[:8])
                gid = str(groups[0].get('group_id'))
                mode = str(args.get('mode') or 'persist')
                if mode == 'once':
                    from wanxiangge.once_requirements import OnceRequirements
                    OnceRequirements(self.runner.cfg.base_dir()).set(gid, text[:4000])
                    return (f'已写入「{groups[0].get("group_name")}」的'
                            '一次性要求，下一条回复生效')
                if self.runner.reqs is None:
                    return '群要求插件未加载，无法写入长期要求'
                self.runner.reqs.save(gid, text[:4000])
                return f'已写入「{groups[0].get("group_name")}」的长期群要求'
            if name == 'send_group_message':
                group = str(args.get('group') or '').strip()
                text = str(args.get('text') or '').strip()
                if not group or not text:
                    return 'group 和 text 都不能为空'
                groups, all_groups = self.runner._find_groups(group)
                if not groups:
                    return f'没找到群「{group}」'
                if len(groups) > 1:
                    return '群名有歧义：' + '、'.join(
                        f"{g.get('group_name')}（{g.get('group_id')}）"
                        for g in groups[:8])
                segments = []
                raw_mentions = args.get('mention_user_ids') or []
                if not isinstance(raw_mentions, list):
                    raw_mentions = []
                for uid in raw_mentions[:5]:
                    uid = str(uid or '').strip()
                    if not uid.isdigit():
                        return f'@ 的 QQ 号无效：{uid}'
                    segments.append({'type': 'at',
                                     'data': {'qq': uid}})
                if segments:
                    segments.append({'type': 'text', 'data': {'text': ' '}})
                segments.append({'type': 'text',
                                 'data': {'text': text[:4000]}})
                gid = int(groups[0].get('group_id'))
                sent = self.runner._onebot_http('send_group_msg', {
                    'group_id': gid, 'message': segments})
                mid = sent.get('message_id') if isinstance(sent, dict) else ''
                self.runner.log(f'  控制台发群消息：{groups[0].get("group_name")} '
                         f'{text[:50]}')
                return (f'已在「{groups[0].get("group_name")}」发送普通消息'
                        + (f'，message_id={mid}' if mid else ''))
            if name == 'search_group_members':
                query = str(args.get('query') or '').strip()
                group = str(args.get('group') or '').strip()
                if not query:
                    return '搜索词不能为空'
                groups, all_groups = self.runner._find_groups(group) if group else ([], [])
                if group and not groups:
                    names = '、'.join(str(g.get('group_name') or g.get('group_id'))
                                      for g in all_groups[:12])
                    return f'没找到群「{group}」。现有群：{names}'
                if len(groups) > 1:
                    return '群名有歧义：' + '、'.join(
                        f"{g.get('group_name')}（{g.get('group_id')}）"
                        for g in groups[:8])
                targets = groups or all_groups
                q = self.runner._norm_name(query)
                out = []
                for g in targets:
                    gid = int(g.get('group_id'))
                    members = self.runner._onebot_http(
                        'get_group_member_list',
                        {'group_id': gid, 'no_cache': True}) or []
                    for m in members if isinstance(members, list) else []:
                        if not isinstance(m, dict):
                            continue
                        uid = str(m.get('user_id') or '')
                        names = [str(m.get('card') or ''), str(m.get('nickname') or ''),
                                 str(m.get('remark') or '')]
                        hay = self.runner._norm_name(' '.join(names))
                        if q not in hay and q not in uid:
                            continue
                        out.append(
                            f"{g.get('group_name')}（{gid}）  "
                            f"{names[0] or names[1] or uid}（{uid}）  "
                            f"role={m.get('role', 'member')}")
                    if len(out) >= 20:
                        break
                return ('找到：\n' + '\n'.join(out[:20])) if out else '没有匹配的群成员'

            group = str(args.get('group') or '').strip()
            if not group:
                return 'group 不能为空，请填群名或群号'
            groups, all_groups = self.runner._find_groups(group)
            if not groups:
                return f'没找到群「{group}」'
            if len(groups) > 1:
                return '群名有歧义：' + '、'.join(
                    f"{g.get('group_name')}（{g.get('group_id')}）"
                    for g in groups[:8])
            gid = int(groups[0].get('group_id'))
            if name == 'qq_admin_notice':
                content = str(args.get('content') or '').strip()
                if not content:
                    return '公告正文不能为空'
                self.runner._onebot_http('_send_group_notice',
                                  {'group_id': gid, 'content': content[:1000]})
                return f'已在「{groups[0].get("group_name")}」发布群公告'
            uid = str(args.get('user_id') or '').strip()
            if not uid.isdigit():
                return 'user_id 必须是数字 QQ 号'
            if name in ('qq_admin_mute', 'qq_admin_unmute', 'qq_admin_kick'):
                if name == 'qq_admin_kick':
                    self.runner._onebot_http('set_group_kick', {
                        'group_id': gid, 'user_id': int(uid),
                        'reject_add_request': False})
                    return f'已把 {uid} 移出「{groups[0].get("group_name")}」'
                if name == 'qq_admin_unmute':
                    duration = 0
                else:
                    try:
                        duration = int(args.get('duration_seconds'))
                    except (TypeError, ValueError):
                        return 'duration_seconds 必须是整数秒'
                    if not 1 <= duration <= 2592000:
                        return '禁言时长必须是 1 秒到 30 天'
                self.runner._onebot_http('set_group_ban', {
                    'group_id': gid, 'user_id': int(uid),
                    'duration': duration})
                if name == 'qq_admin_unmute':
                    return f'已解除 {uid} 在「{groups[0].get("group_name")}」的禁言'
                return (f'已禁言 {uid} {duration} 秒'
                        f'（「{groups[0].get("group_name")}」）')
        except Exception as exc:
            self.runner.log(f'  控制台管理工具失败：{type(exc).__name__}: {exc}')
            return f'管理操作失败：{exc}'
        return f'未知控制台工具：{name}'


    def admin_tool(self, name: str, args: dict) -> str:
        if not getattr(self.runner, '_admin_tools_active', False):
            return '管理员工具未授权：必须由管理员在群里 @ 实例并明确提出要求'
        if self.runner.kind != 'group' or not self.runner.group:
            return '管理员工具只能在群里使用'
        group_id = int(self.runner.group)
        try:
            if name == 'qq_admin_kick':
                uid = str(args.get('user_id') or '').strip()
                if not uid.isdigit() or uid == str(self.runner.cfg.account or ''):
                    return 'user_id 无效，不能踢自己或非数字账号'
                self.runner._onebot_call('set_group_kick', {
                    'group_id': group_id,
                    'user_id': int(uid),
                    'reject_add_request': False,
                })
                why = str(args.get('reason') or '').strip()[:100]
                self.runner.log(f'  管理员工具：踢出 {uid}' + (f'（{why}）' if why else ''))
                return f'已把 {uid} 移出当前群' + (f'：{why}' if why else '')
            if name == 'qq_admin_invite':
                uid = str(args.get('user_id') or '').strip()
                if not uid.isdigit():
                    return 'user_id 必须是数字 QQ 号'
                rows = self.runner._admin_requests()
                found = [r for r in rows
                         if str(r.get('invitor_uin') or r.get('invitee_uin')
                                or r.get('user_id') or '') == uid]
                if not found:
                    return f'没有找到 {uid} 的待处理入群申请/邀请'
                row = found[0]
                flag = row.get('request_id') or row.get('flag')
                sub_type = 'invite' if row.get('_sub_type') == 'invite' else 'add'
                if flag is None:
                    return '这条入群申请缺少 request_id，无法处理'
                self.runner._onebot_call('set_group_add_request', {
                    'flag': str(flag),
                    'sub_type': sub_type,
                    'approve': True,
                })
                self.runner.log(f'  管理员工具：同意入群 {uid}')
                return f'已同意 {uid} 的入群申请/邀请'
            if name == 'qq_admin_notice':
                content = str(args.get('content') or '').strip()[:1000]
                if not content or any(ord(c) < 32 and c not in '\n\t'
                                      for c in content):
                    return '公告正文为空或包含控制字符'
                self.runner._onebot_call('_send_group_notice', {
                    'group_id': group_id,
                    'content': content,
                })
                self.runner.log(f'  管理员工具：发送群公告（{len(content)} 字）')
                return '群公告已发送'
        except Exception as exc:
            self.runner.log(f'  管理员工具失败：{type(exc).__name__}: {exc}')
            return f'管理员工具执行失败：{exc}'
        return f'未知管理工具：{name}'

