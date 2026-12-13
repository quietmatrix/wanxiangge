# -*- coding: utf-8 -*-
"""图片理解：图片收集、MIME 判断、OneBot 兜底取图。"""

from wanxiangge.mcp_client import MCPError


class VisionService:
    def __init__(self, runner):
        self.runner = runner

    @staticmethod
    def image_mime(raw: bytes) -> str:
        try:
            import io
            from PIL import Image
            with Image.open(io.BytesIO(raw)) as im:
                fmt = (im.format or 'JPEG').upper()
            return {'JPEG': 'image/jpeg', 'PNG': 'image/png',
                    'GIF': 'image/gif', 'WEBP': 'image/webp',
                    'BMP': 'image/bmp'}.get(fmt, 'image/jpeg')
        except Exception:
            return 'image/jpeg'

    def onebot_image(self, message: dict, index: int) -> dict | None:
        """Tulpa 读不到图时，直接找 OneBot 要。

        为什么能兜底：Tulpa 走的是它自己的 OneBot 客户端，那条链路
        断了（token 漂移、SnowLuma 重启、缓存被清）就读不到；
        而 runner 这边手里也有 [onebot] token，消息里还带着
        onebot_message_id，直接用 get_msg 拿最新 url 就行。

        Tulpa 的媒体 ref 不暴露给 agent，所以这里按「第 index 个图片段」
        对齐，不猜文件名。
        """
        import urllib.request
        mid = (message.get('onebot_message_id')
               or message.get('message_id'))
        if not mid:
            return None
        try:
            data = self.runner._onebot_call('get_msg', {'message_id': int(mid)}) or {}
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            self.runner.log(f'  OneBot 兜底取图失败：事件 {message.get("id")}：{exc}')
            return None
        segs = [s for s in (data.get('message') or [])
                if isinstance(s, dict) and s.get('type') in ('image', 'mface')]
        if index >= len(segs):
            return None
        info = segs[index].get('data') or {}
        url = str(info.get('url') or '')
        file = str(info.get('file') or '')
        if not url and file.startswith('base64://'):
            url = file
        if not url and file:
            try:
                got = self.runner._onebot_call('get_image', {'file': file}) or {}
                url = str(got.get('url') or got.get('file') or '')
            except (OSError, RuntimeError):
                url = ''
        if url.startswith('base64://'):
            import base64
            raw = base64.b64decode(url[9:])
        elif url.startswith(('http://', 'https://')):
            try:
                req = urllib.request.Request(url, headers={
                    'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    raw = resp.read(8 * 1024 * 1024 + 1)
                if len(raw) > 8 * 1024 * 1024:
                    return None
            except OSError:
                return None
        else:
            return None
        if not raw:
            return None
        return {'mime': self.image_mime(raw),
                'data': __import__('base64').b64encode(raw).decode('ascii')}

    def collect(self, messages: list[dict], limit: int = 2) -> list[dict]:
        """从本批消息里取图片像素，最多 limit 张。

        为什么只取本批：每张图几千 token，历史里的图每轮都带会爆成本。
        当前这轮别人发的图，才是这次要回应的对象。

        前提：模型支持读图（[llm] vision = true）且连接有 chat_images 权限；
        否则 read_chat_image 不在工具表里，这里会失败并退回纯文本。
        """
        if not self.runner.cfg.vision:
            self.runner._last_img_miss = 0
            return []
        misses = getattr(self.runner, '_img_miss', None)
        if not isinstance(misses, set):
            misses = self.runner._img_miss = set()
        out: list[dict] = []
        missed = 0
        new_miss = 0
        attempts = 0
        fallback = 0
        first_key: tuple[int, int] | None = None
        first_brief = ''
        for m in messages:
            if m.get('is_self'):
                continue
            eid = m.get('id')
            if not eid:
                continue
            for seg in (m.get('segments') or []):
                if not isinstance(seg, dict) or seg.get('type') != 'image':
                    continue
                if seg.get('state') or seg.get('readable') is False:
                    continue
                idx = seg.get('image_index')
                if idx is None:
                    continue
                try:
                    key = (int(eid), int(idx))
                except (TypeError, ValueError):
                    continue
                if key in misses:
                    missed += 1
                    continue
                if len(out) >= limit:
                    self.runner._last_img_miss = missed
                    return out
                # 拿不到就不值得反复等：一批最多试 limit + 2 次
                if attempts >= limit + 2:
                    break
                attempts += 1
                try:
                    inner = self.runner.client.call_raw(
                        'read_chat_image',
                        {'session_id': self.runner.session_id,
                         'event_id': key[0], 'index': key[1]},
                        timeout=40)
                except (MCPError, ValueError, TypeError) as exc:
                    brief = str(exc)
                    if 'chat_media_rejected' in brief:
                        brief = 'SnowLuma 没给图片地址（多半没缓存）'
                    # Tulpa 这条路断了就自己找 OneBot 要；拿到了当正常图用。
                    # 权限类错误不绕：那是授权边界，不是链路故障。
                    blocked = ('权限' in brief or 'permission' in brief.lower()
                               or '不属于当前会话' in brief)
                    img = None if blocked else self.runner._onebot_image(m, key[1])
                    if img is not None:
                        out.append(img)
                        fallback += 1
                        if len(out) >= limit:
                            self.runner._last_img_miss = missed
                            return out
                        continue
                    misses.add(key)
                    missed += 1
                    new_miss += 1
                    first_key = first_key or key
                    first_brief = first_brief or brief
                    continue
                except Exception as exc:      # 超时/网络之类，别把整轮带崩
                    misses.add(key)
                    missed += 1
                    new_miss += 1
                    first_key = first_key or key
                    first_brief = first_brief or type(exc).__name__
                    continue
                for c in (inner.get('content') or []):
                    if (isinstance(c, dict) and c.get('type') == 'image'
                            and c.get('data')):
                        out.append({'mime': c.get('mimeType') or 'image/jpeg',
                                    'data': c['data']})
                        break
                if len(out) >= limit:
                    self.runner._last_img_miss = missed
                    return out
        if fallback:
            self.runner.log(f'  {fallback} 张图走 OneBot 兜底取回')
        if new_miss and len(misses) <= 20:
            # 一轮只打一行，别一屏都是同一句错误
            self.runner.log(f'  图片跳过：{new_miss} 张拿不到像素（本批）'
                     f'，首张事件 {first_key[0]} — {str(first_brief)[:70]}')
        self.runner._last_img_miss = missed
        return out

