"""Internal accounts, invite-only enrollment and application-wide authorization."""
import hmac
import re
import secrets
import sqlite3
from collections import OrderedDict
from contextlib import closing
from datetime import timedelta
from threading import Lock
from time import monotonic

from flask import jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash


def bind_accounts(app, library):
    admin = app.config['ADMIN_USERNAME'].strip().casefold()
    password = app.config['ADMIN_PASSWORD']
    invite = app.config['REGISTRATION_CODE']
    ready = bool(admin and len(password) >= 12)
    app.config.update(SESSION_COOKIE_NAME='nas_workspace', SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Strict', PERMANENT_SESSION_LIFETIME=timedelta(hours=12))
    with closing(library.connect()) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS auth_secret (id INTEGER PRIMARY KEY, value BLOB NOT NULL)')
        db.execute('INSERT OR IGNORE INTO auth_secret VALUES (1,?)', (secrets.token_bytes(32),))
        seed = db.execute('SELECT value FROM auth_secret WHERE id=1').fetchone()[0]
        app.secret_key = hmac.digest(seed, (admin + '\0' + password).encode(), 'sha256')
        db.execute('CREATE TABLE IF NOT EXISTS members (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL)')
        db.execute("""CREATE TABLE IF NOT EXISTS ai_library (
            username TEXT NOT NULL, asset TEXT REFERENCES assets(id) ON DELETE CASCADE,
            added INTEGER NOT NULL, PRIMARY KEY(username,asset))""")
    failures = OrderedDict()
    lock = Lock()

    @app.before_request
    def authorize():
        if request.path == '/':
            if not session.get('role'):
                return app.send_static_file('login.html')
            return None
        if not request.path.startswith('/api/') or request.endpoint in ('account_login', 'account_register', 'account_info'):
            return None
        role = session.get('role')
        if not role or not ready:
            return jsonify(error='请先登录内部工作台'), 401
        changing = request.method not in ('GET', 'HEAD', 'OPTIONS')
        admin_only = (request.path.startswith('/api/admin/') or request.path == '/api/scan'
                      or (changing and request.path.startswith('/api/catalog/')))
        if admin_only and role != 'admin':
            return jsonify(error='此操作需要管理员权限'), 403
        # Search requests and multipart image queries only read the catalog.
        if changing and request.path not in ('/api/search', '/api/search/text'):
            token = request.headers.get('X-NAS-CSRF', '')
            if not hmac.compare_digest(token.encode(), session['nas_csrf'].encode()):
                return jsonify(error='会话校验失败，请刷新页面'), 403
        return None

    @app.get('/api/account')
    def account_info():
        return jsonify(user=session.get('user'), role=session.get('role'), csrf=session.get('nas_csrf'),
                       configured=ready, registration=ready and len(invite) >= 12)

    def credentials():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return None
        name, entered = data.get('username'), data.get('password')
        if not isinstance(name, str) or not isinstance(entered, str) or len(entered) > 256:
            return None
        name = name.strip().casefold()
        if not 1 <= len(name) <= 64:
            return None
        return name, entered, data

    def attempt():
        key, now = request.remote_addr, monotonic()
        with lock:
            since, count = failures.get(key, (now, 0))
            if now - since >= 60:
                since, count = now, 0
            failures[key] = (since, count + 1)
            failures.move_to_end(key)
            if len(failures) > 2048:
                failures.popitem(last=False)
            return count < 15

    def sign_in(name, role):
        session.clear()
        session.permanent = True
        session.update(user=name, role=role, nas_csrf=secrets.token_urlsafe(32))
        return account_info()

    @app.post('/api/account/login')
    def account_login():
        if not ready:
            return jsonify(error='请先在 Docker 项目配置管理员账号和密码'), 503
        if not attempt():
            return jsonify(error='请稍后再试'), 429
        values = credentials()
        if values:
            name, entered, _ = values
            if name == admin:
                if hmac.compare_digest(password.encode(), entered.encode()):
                    return sign_in(name, 'admin')
            else:
                with closing(library.connect()) as db:
                    row = db.execute('SELECT password_hash FROM members WHERE username=?', (name,)).fetchone()
                if row and check_password_hash(row[0], entered):
                    return sign_in(name, 'member')
        return jsonify(error='账号或密码错误'), 401

    @app.post('/api/account/register')
    def account_register():
        if not ready or len(invite) < 12:
            return jsonify(error='管理员尚未开放内部注册'), 403
        if not attempt():
            return jsonify(error='请稍后再试'), 429
        values = credentials()
        if not values:
            return jsonify(error='请填写账号、密码和内部邀请码'), 400
        name, entered, data = values
        code = data.get('invite')
        if not isinstance(code, str) or not hmac.compare_digest(code.encode(), invite.encode()):
            return jsonify(error='邀请码无效'), 403
        if not re.fullmatch(r'[\w.-]{2,48}', name) or len(entered) < 12:
            return jsonify(error='账号需 2 至 48 个字母、汉字、数字或 ._-，密码至少 12 字符'), 400
        if name == admin:
            return jsonify(error='该账号不可用'), 409
        try:
            with closing(library.connect()) as db, db:
                db.execute('INSERT INTO members VALUES (?,?)', (name, generate_password_hash(entered)))
        except sqlite3.IntegrityError:
            return jsonify(error='该账号不可用'), 409
        return sign_in(name, 'member'), 201

    @app.post('/api/account/logout')
    def account_logout():
        session.clear()
        return jsonify(ok=True)


    @app.route('/api/ai/library', methods=['GET', 'POST', 'DELETE'])
    def ai_library():
        user = session['user']
        with closing(library.connect()) as db, db:
            if request.method == 'GET':
                rows = db.execute('''SELECT assets.id, assets.path, ai_library.added FROM ai_library
                    JOIN assets ON assets.id=ai_library.asset WHERE username=? ORDER BY added DESC, assets.path''', (user,))
                return jsonify(items=[dict(row) for row in rows])
            data = request.get_json(silent=True)
            identity = data.get('id') if isinstance(data, dict) else None
            if not isinstance(identity, str) or not re.fullmatch(r'[0-9a-f]{64}', identity):
                return jsonify(error='素材编号无效'), 400
            if request.method == 'DELETE':
                db.execute('DELETE FROM ai_library WHERE username=? AND asset=?', (user, identity))
            else:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM assets WHERE id=? AND error IS NULL', (identity,)).fetchone():
                    return jsonify(error='素材不存在'), 404
                db.execute("INSERT OR IGNORE INTO ai_library VALUES (?,?,unixepoch())", (user, identity))
        return jsonify(ok=True)
