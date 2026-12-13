# -*- coding: utf-8 -*-
"""语音插件：业务逻辑在 voice_service.py。"""

import voice_service as voice


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        ctx.provide_service('voice', voice)
        ctx.register_action('status', self.status, permission='read')
        ctx.register_tool('plugin_voice_status', self.status,
                          description='查看语音引擎状态')
        ctx.register_tool('plugin_voice_synthesize', self.synthesize,
                          description='合成语音并返回字节数',
                          parameters={'type': 'object', 'properties': {
                              'text': {'type': 'string'}},
                              'required': ['text']})

    def status(self):
        ok, message = voice.available()
        return {'ok': bool(ok), 'message': str(message),
                'plugin': 'voice'}

    def synthesize(self, text=''):
        self.ctx.require_permission('send')
        if not str(text).strip():
            return '文本不能为空'
        try:
            data = voice.synthesize(str(text))
            return f'语音已生成：{len(data)} 字节'
        except Exception as exc:
            return f'语音生成失败：{exc}'
