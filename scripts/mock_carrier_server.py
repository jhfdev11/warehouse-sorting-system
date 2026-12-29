# -*- coding: utf-8 -*-
"""模拟网点/电子面单 HTTP 接口（本地演示用，只用标准库，无第三方依赖）。

启动：
  python scripts/mock_carrier_server.py --data backend/carrier_mock.json --port 9001 --token demo-token

接口：
  GET /carrier/waybill?biz_no=...&carrier=...
  鉴权：Authorization: Bearer <token>（--token 为空则不校验）
  200：{"code":0,"msg":"ok","data":{"biz_no":...,"carrier":...,"receiver":...,"phone":...,"address":...}}
  401/404：{"code":401/404,"msg":"..."}
  GET /health 返回 {"code":0,"msg":"ok"}
"""
import argparse
import json
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def make_handler(data, token, delay, verbose):
    class Handler(BaseHTTPRequestHandler):
        def _json(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == '/health':
                self._json(200, {'code': 0, 'msg': 'ok'})
                return
            if parsed.path != '/carrier/waybill':
                self._json(404, {'code': 404, 'msg': 'not found'})
                return
            if token:
                auth = self.headers.get('Authorization') or ''
                if auth != 'Bearer ' + token:
                    self._json(401, {'code': 401, 'msg': 'unauthorized'})
                    return
            query = urllib.parse.parse_qs(parsed.query)
            biz = ((query.get('biz_no') or [''])[0] or '').strip().upper()
            if delay > 0:
                time.sleep(delay)
            row = data.get(biz)
            if not row:
                self._json(404, {'code': 404, 'msg': 'waybill not found', 'data': None})
                return
            payload = dict(row)
            payload['biz_no'] = biz
            self._json(200, {'code': 0, 'msg': 'ok', 'data': payload})
            if verbose:
                print('[mock-carrier]', biz, '->', payload.get('receiver'), payload.get('phone'), flush=True)

        def log_message(self, *args):
            return

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=9001)
    ap.add_argument('--data', default=str(ROOT / 'backend' / 'carrier_mock.json'))
    ap.add_argument('--token', default='demo-token')
    ap.add_argument('--delay', type=float, default=0.05, help='模拟接口耗时（秒）')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()
    path = Path(args.data)
    if not path.exists():
        raise SystemExit(f'数据文件不存在：{path}（先运行 scripts/build_mock_carrier_data.py 生成，或复制 carrier_mock.example.json）')
    raw = json.loads(path.read_text(encoding='utf-8'))
    data = {str(k).upper(): v for k, v in raw.items() if isinstance(v, dict)}
    server = ThreadingHTTPServer((args.host, args.port),
                                 make_handler(data, args.token, args.delay, not args.quiet))
    print(f'[mock-carrier] http://{args.host}:{args.port}/carrier/waybill?biz_no=... '
          f'token={args.token or "无"} 数据 {len(data)} 条', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()