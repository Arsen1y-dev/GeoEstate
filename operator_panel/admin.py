"""Read-only browser admin: separate loopback listener behind an HTTPS-only proxy."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import json
import re
import secrets
import sys
from http.cookies import SimpleCookie, CookieError
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from .server import Handler, OperatorServer, STATIC
from .state import Inputs, demo_snapshot, get_snapshot

COOKIE = '__Host-geoestate-operator'
IDLE = 1800
ABSOLUTE = 28800
FORM = '''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Вход в GeoEstate</title><link rel="icon" type="image/svg+xml" href="/geoestate.svg?v=3"><link rel="stylesheet" href="/admin/login.css"></head><body><main class="wrap"><h1>Панель оператора</h1><p>Закрытый доступ. Только чтение.</p><form method="post" action="/admin/login"><label for="password">Пароль администратора</label><input id="password" name="password" type="password" autocomplete="current-password" required maxlength="512"><button type="submit">Войти</button></form></main></body></html>'''.encode('utf-8')
LOGIN_CSS = b'body{font:17px system-ui,sans-serif;background:#f4f4f7;color:#121217;margin:0}main{max-width:360px;margin:12vh auto;padding:24px}form{display:grid;gap:12px}input,button{box-sizing:border-box;font:inherit;min-height:44px;border-radius:10px;padding:8px 12px;border:1px solid #777}button{background:#005fd7;color:white;border:0}input:focus-visible,button:focus-visible{outline:3px solid #0373e8;outline-offset:3px}@media(prefers-color-scheme:dark){body{background:#18181c;color:#eee}input{background:#28282d;color:#eee}}'


def digest(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 600_000)


def make_credential(password):
    if not 16 <= len(password) <= 512:
        raise ValueError('16–512 characters required')
    salt = secrets.token_bytes(32)
    return {'salt':salt.hex(), 'hash':digest(password,salt).hex()}


class Sessions:
    def __init__(self, credential, clock=monotonic):
        self.salt = bytes.fromhex(credential['salt']); self.expected = bytes.fromhex(credential['hash'])
        if len(self.salt)!=32 or len(self.expected)!=32: raise ValueError('invalid credential')
        self.clock=clock; self.lock=Lock(); self.sessions={}; self.attempts=[]

    def _expire(self, now):
        self.sessions={k:v for k,v in self.sessions.items() if now-v[0]<ABSOLUTE and now-v[1]<IDLE}

    def login(self, password):
        now=self.clock()
        with self.lock:
            self.attempts=[t for t in self.attempts if now-t<60]
            if len(self.attempts)>=5: return None,429
            self.attempts.append(now)
        if not hmac.compare_digest(digest(password,self.salt),self.expected):return None,401
        token=secrets.token_urlsafe(32); key=hashlib.sha256(token.encode()).digest()
        with self.lock:
            self._expire(now)
            if len(self.sessions)>=16: return None,429
            self.sessions[key]=(now,now)
        return token,303

    def authorized(self, token):
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}',token or ''):return False
        key=hashlib.sha256(token.encode()).digest();now=self.clock()
        with self.lock:
            self._expire(now)
            if key not in self.sessions:return False
            self.sessions[key]=(self.sessions[key][0],now)
        return True

    def logout(self, token):
        with self.lock:self.sessions.pop(hashlib.sha256((token or '').encode()).digest(),None)


class AdminServer(OperatorServer):
    def __init__(self, port, source, origin, credential):
        parsed=urlsplit(origin)
        if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            raise ValueError('HTTPS origin only')
        self.origin=origin; self.host=parsed.netloc; self.sessions=Sessions(credential)
        super().__init__(port,source)
        self.RequestHandlerClass=AdminHandler
        html=self.assets['/'][1].replace(b'href="/operator.svg"',b'href="/geoestate.svg?v=3"').replace(b'href="/panel.css"',b'href="/admin/panel.css"').replace(b'src="/panel.js"',b'src="/admin/panel.js"').replace(b'src="/operator.svg"',b'src="/admin/operator.svg"').replace(b'<span class="private">',b'<form method="post" action="/admin/logout"><button type="submit">\xd0\x92\xd1\x8b\xd0\xb9\xd1\x82\xd0\xb8</button></form><span class="private">')
        self.assets['/']=(self.assets['/'][0],html)


class AdminHandler(Handler):
    def _allowed(self, post=False):
        if self.headers.get_all('Host') != [self.server.host] or self.headers.get_all('X-GeoEstate-Scheme') != ['https']:
            return False
        # All forwarded headers are stripped by the documented proxy location.
        if any(self.headers.get_all(k) for k in ('Forwarded','X-Forwarded-Host','X-Forwarded-For','X-Forwarded-Proto','X-Real-IP')):return False
        origins=self.headers.get_all('Origin') or []
        if post and origins != [self.server.origin]:return False
        if not post and origins not in ([],[self.server.origin]):return False
        site=self.headers.get('Sec-Fetch-Site')
        return site in (None,'none','same-origin') or (not post and self.path in ('/admin','/admin/','/admin/login') and self.headers.get('Sec-Fetch-Mode') == 'navigate' and self.headers.get('Sec-Fetch-Dest') == 'document')

    def _token(self):
        try:
            c=SimpleCookie(); c.load(self.headers.get('Cookie','')); return c[COOKIE].value if COOKIE in c else ''
        except CookieError:return ''

    def _respond(self, code, content_type, body, allow=None, *, location=None, cookie=None):
        self.close_connection=True;self.send_response(code)
        headers={'Content-Type':content_type,'Content-Length':str(len(body)),'Cache-Control':'no-store','Content-Security-Policy':"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",'X-Frame-Options':'DENY','X-Content-Type-Options':'nosniff','Referrer-Policy':'same-origin','Cross-Origin-Resource-Policy':'same-origin','Connection':'close','Permissions-Policy':'camera=(), microphone=(), geolocation=()'}
        for k,v in headers.items():self.send_header(k,v)
        if allow:self.send_header('Allow',allow)
        if location:self.send_header('Location',location)
        if cookie is not None:self.send_header('Set-Cookie',cookie)
        self.end_headers();self.wfile.write(body)

    def _redirect(self, path, cookie=None):self._respond(303,'text/plain',b'',location=path,cookie=cookie)

    def do_GET(self):
        if not self._allowed():return self._error(403)
        if self.path=='/admin/login':return self._respond(200,'text/html; charset=utf-8',FORM)
        if self.path=='/admin/login.css':return self._respond(200,'text/css',LOGIN_CSS)
        if self.path=='/admin':return self._redirect('/admin/')
        if not self.server.sessions.authorized(self._token()):
            if self.path=='/admin/':return self._redirect('/admin/login')
            return self._error(401)
        if self.path=='/admin/api/status':
            try:return self._respond(200,'application/json; charset=utf-8',self.server.cache.get())
            except (OSError,ValueError,OverflowError):return self._error(503)
        route=self.path.removeprefix('/admin') if self.path.startswith('/admin/') else ''
        if route in self.server.assets:
            kind,body=self.server.assets[route];return self._respond(200,kind,body)
        return self._error(404)

    def do_POST(self):
        if not self._allowed(post=True):return self._error(403)
        if self.path=='/admin/logout':
            self.server.sessions.logout(self._token()); print('admin logout',file=sys.stderr,flush=True)
            return self._redirect('/admin/login',f'{COOKIE}=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0')
        if self.path!='/admin/login':return self._error(405,'GET')
        try:
            sizes=self.headers.get_all('Content-Length') or []
            if len(sizes)!=1 or not sizes[0].isdigit() or not 1<=int(sizes[0])<=8192 or self.headers.get('Transfer-Encoding') or self.headers.get_content_type()!='application/x-www-form-urlencoded':raise ValueError()
            payload=parse_qs(self.rfile.read(int(sizes[0])).decode('utf-8'),max_num_fields=1,strict_parsing=True)
            if set(payload)!={'password'} or len(payload['password'])!=1 or len(payload['password'][0])>512:raise ValueError()
        except (ValueError,UnicodeError,OSError):return self._error(400)
        token,code=self.server.sessions.login(payload['password'][0]);print('admin login '+str(code),file=sys.stderr,flush=True)
        if not token:return self._respond(code,'text/html; charset=utf-8',FORM.replace(b'<form ',b'<p>Login failed or rate limited. Try again.</p><form '))
        self.server.sessions.logout(self._token())
        return self._redirect('/admin/',f'{COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={ABSOLUTE}')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--make-credential',action='store_true');p.add_argument('--credential',type=Path);p.add_argument('--origin');p.add_argument('--port',type=int,default=18732);p.add_argument('--fixture',action='store_true');a=p.parse_args()
    if a.make_credential:
        x=getpass.getpass('New admin password: ');y=getpass.getpass('Repeat: ')
        if x!=y:p.error('Passwords differ')
        print(json.dumps(make_credential(x)));return
    if not a.credential or not a.origin:p.error('--credential and --origin required')
    credential=json.loads(a.credential.read_text());root=Path('/var/lib/geoestate-operator')
    inputs=Inputs(root/'input/runs.jsonl',root/'input/access-confirmed-at',root,Path('/'))
    with AdminServer(a.port,demo_snapshot if a.fixture else lambda:get_snapshot(inputs),a.origin,credential) as srv:srv.serve_forever()


if __name__=='__main__':main()
